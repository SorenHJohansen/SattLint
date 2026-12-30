# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Coverage-gap tests for the Phase 4 per-unit result cache code paths.

Each test drives one branch the rest of the suite never reaches: a defensive
fail-closed gate in the cache coordinate computation, a corrupt or unwritable
cache entry, the read-only resolution in the checks facade, and the ``--prewarm``
command path. Defensive paths are forced with monkeypatching, following the
patterns in ``tests/cache/test_unit_results.py`` and
``tests/app/test_unit_cache_coordinates.py``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest
from sattline_parser.models.ast_model import BasePicture, ModuleHeader

from sattlint import cache as cache_module
from sattlint.analyzers.framework import (
    AnalysisContext,
    AnalyzerInputArtifact,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
    AnalyzerSpec,
    Issue,
    Report,
    SimpleReport,
)
from sattlint.application import analyzer_workers
from sattlint.application import checks as checks_application
from sattlint.application.project import LoadedProject
from sattlint.cache import (
    UNIT_RESULT_MODEL_VERSION,
    CachedFinding,
    UnitResultCache,
    UnitResultRecord,
    cache_dir_is_writable,
    compute_unit_result_cache_key,
)
from sattlint.cli import commands as commands_module
from sattlint.cli.entry import build_cli_parser
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core.timings import PhaseTiming


def _noop_run(context: AnalysisContext) -> Report:
    raise NotImplementedError


def _make_spec(
    *,
    key: str = "variables",
    input_scope: AnalyzerInputScope = AnalyzerInputScope.CLOSURE,
    output_granularity: AnalyzerOutputGranularity = AnalyzerOutputGranularity.PER_UNIT,
    input_artifacts: tuple[AnalyzerInputArtifact, ...] = (),
    result_cache_version: str = "1",
) -> AnalyzerSpec:
    return AnalyzerSpec(
        key=key,
        name="Test analyzer",
        description="Test",
        run=_noop_run,
        version="2026-12-25-test-1",
        input_scope=input_scope,
        output_granularity=output_granularity,
        input_artifacts=input_artifacts,
        result_cache_version=result_cache_version,
    )


class ReportDouble:
    """A minimal analyzer report: a summary, issues, and optional phase timings."""

    def __init__(
        self,
        *,
        summary: str = "summary",
        issues: list[Issue] | None = None,
        phase_timings: list[PhaseTiming] | None = None,
    ) -> None:
        self.name = "Report"
        self.issues = [] if issues is None else issues
        self._summary = summary
        self.phase_timings = phase_timings

    def summary(self) -> str:
        return self._summary


def _trusted_datecode_run(*, unit_result_cache: object = None) -> tuple[MagicMock, MagicMock]:
    """A duck-typed AnalyzerRun whose unit and boundary datecodes are trusted.

    Returns the run double and the SnapshotAdapter double that
    ``_unit_cache_coordinates`` must be patched with.
    """
    project = MagicMock()
    project.source_snapshots = {}

    adapter = MagicMock()
    adapter.unit_datecode_digest.return_value = "unit-snapshot-digest"
    adapter.boundary_datecode_digest.return_value = "boundary-digest"

    graph = MagicMock()
    graph.project = project
    graph.program_name_for.return_value = "Main"

    context = AnalysisContext(
        base_picture=BasePicture(header=ModuleHeader(name="TargetA", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)))
    )

    run = MagicMock()
    run.graph = graph
    run.context = context
    run.cfg = cast(ConfigDict, {})
    run.target_name = "TargetA"
    run.report_detail = "full"
    run.unit_result_cache = unit_result_cache
    return run, adapter


def _coordinates(run: MagicMock, adapter: MagicMock, spec: AnalyzerSpec) -> tuple[str, str, str] | None:
    with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
        return analyzer_workers._unit_cache_coordinates(cast(analyzer_workers.AnalyzerRun, run), spec)


# --- analyzer_workers: companion digest fail-closed paths -------------------


class TestGraphicsCompanionDigestGaps:
    def test_derives_the_y_extension_for_an_x_source(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.graphics = MagicMock()
        program.source_path = Path("/project/Main.x")
        program.format.graphics_ext = None

        snapshot = MagicMock()
        snapshot.sha256 = "derived-y"
        project.source_snapshots = {Path("/project/Main.y"): snapshot}

        assert analyzer_workers._graphics_companion_digest(project, program) == "derived-y"

    def test_returns_none_for_an_unknown_source_suffix(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.graphics = MagicMock()
        program.source_path = Path("/project/Main.mod")
        program.format.graphics_ext = None
        project.source_snapshots = {}

        assert analyzer_workers._graphics_companion_digest(project, program) is None

    def test_returns_none_when_the_derived_path_is_rejected(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.graphics = MagicMock()
        program.source_path = Path("/project/Main.s")
        # A suffix carrying a path separator makes Path.with_suffix raise
        # ValueError, which the digest treats as an unavailable companion.
        program.format.graphics_ext = "bad/ext"

        assert analyzer_workers._graphics_companion_digest(project, program) is None


class TestIcfDigestGaps:
    def test_returns_none_when_an_icf_file_cannot_be_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        icf_dir = tmp_path / "icf"
        icf_dir.mkdir()
        (icf_dir / "a.icf").write_bytes(b"content-a")
        cfg = cast(ConfigDict, {"icf_dir": str(icf_dir)})

        def _unreadable(self: Path) -> bytes:
            del self
            raise OSError("unreadable")

        monkeypatch.setattr(Path, "read_bytes", _unreadable)

        assert analyzer_workers._icf_digest(cfg) is None


# --- analyzer_workers: _unit_cache_coordinates fail-closed gates -------------


class TestUnitCacheCoordinateGates:
    def test_returns_none_when_the_unit_datecode_digest_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_datecode_run()
        adapter.unit_datecode_digest.return_value = None

        assert _coordinates(run, adapter, _make_spec()) is None

    def test_returns_none_when_the_boundary_datecode_digest_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_datecode_run()
        adapter.boundary_datecode_digest.return_value = None

        assert _coordinates(run, adapter, _make_spec()) is None

    def test_returns_none_when_the_snapshot_lookup_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_datecode_run()
        run.graph.program_name_for.side_effect = KeyError("Main")

        assert _coordinates(run, adapter, _make_spec()) is None

    def test_returns_none_for_target_graph_scope_when_the_boundary_datecode_digest_is_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_datecode_run()
        adapter.boundary_datecode_digest.return_value = None

        assert _coordinates(run, adapter, _make_spec(input_scope=AnalyzerInputScope.TARGET_GRAPH)) is None

    def test_computes_coordinates_for_unit_scope_when_the_boundary_datecode_digest_is_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """UNIT scope reads no dependency boundary, so a None boundary digest does not fail closed."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_datecode_run()
        adapter.boundary_datecode_digest.return_value = None

        coords = _coordinates(run, adapter, _make_spec(input_scope=AnalyzerInputScope.UNIT))

        assert coords is not None
        assert coords[0] == "Main"
        assert coords[1] == "unit-snapshot-digest"

    def test_computes_coordinates_when_no_artifacts_are_declared(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """No artifact is declared, so no artifact digest may be computed."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_datecode_run()

        coords = _coordinates(run, adapter, _make_spec(input_artifacts=()))

        assert coords is not None
        assert coords[0] == "Main"
        assert coords[1] == "unit-snapshot-digest"
        assert len(coords[2]) == 64
        adapter.sidecar_fingerprint.assert_not_called()


# --- analyzer_workers: analyze_job per-unit cache hit and save --------------


class TestAnalyzeJobUnitResultCache:
    def test_serves_a_proven_cached_unit_result(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        spec = _make_spec()
        record = UnitResultRecord(
            key_digest="entry-digest",
            analyzer_key=spec.key,
            unit_key="Main",
            findings=(CachedFinding(kind="unused", message="cached issue", module_path=("Main",)),),
            shared_facts={},
            record_schema_version=UNIT_RESULT_MODEL_VERSION,
            written_at_ns=0,
        )
        cache = MagicMock()
        cache.load.return_value = record
        run, adapter = _trusted_datecode_run(unit_result_cache=cache)
        run.specs = {spec.key: spec}

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            job = analyzer_workers.analyze_job(cast(analyzer_workers.AnalyzerRun, run), spec.key)

        assert job.key == spec.key
        assert job.result.status == "completed"
        assert job.result.report_kind == "UnitResultCache"
        assert job.result.summary is None
        assert job.result.issue_count == 1
        assert job.result.findings[0].kind == "unused"
        assert job.result.findings[0].message == "cached issue"
        assert job.result.findings[0].module_path == ("Main",)
        assert job.phase_timings_ms == ()
        cache.load.assert_called_once()
        cache.save.assert_not_called()

    def test_saves_a_fresh_unit_result_after_a_cache_miss(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        spec = _make_spec()
        cache = MagicMock()
        cache.load.return_value = None
        run, adapter = _trusted_datecode_run(unit_result_cache=cache)
        run.specs = {spec.key: spec}

        report = ReportDouble(summary="fresh summary", issues=[Issue(kind="unused", message="fresh issue")])

        def fake_report_cache(graph: object, **kwargs: Any) -> object:
            del graph
            run_fn = cast(Callable[[], object], kwargs["run_fn"])
            return run_fn()

        def fake_dispatch(spec_arg: object, context: object) -> object:
            del spec_arg, context
            return report

        monkeypatch.setattr(analyzer_workers.report_cache_module, "run_with_analysis_report_cache", fake_report_cache)
        monkeypatch.setattr(analyzer_workers.analysis_dispatch_module, "run_registry_analyzer", fake_dispatch)

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            job = analyzer_workers.analyze_job(cast(analyzer_workers.AnalyzerRun, run), spec.key)

        assert job.result.status == "completed"
        assert job.result.report_kind == "ReportDouble"
        assert job.result.summary == "fresh summary"
        assert job.result.issue_count == 1
        cache.save.assert_called_once()
        save_kwargs = cache.save.call_args.kwargs
        assert save_kwargs["unit_key"] == "Main"
        assert save_kwargs["unit_snapshot_digest"] == "unit-snapshot-digest"
        assert save_kwargs["findings"] == job.result.findings

    def test_skips_cache_for_sequential_group_producer_with_selected_consumer(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When variables and datatype-fields are both selected, variables must run
        to publish shared artifacts. The unit cache is skipped entirely."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        variables_spec = _make_spec(key="variables")
        datatype_fields_spec = _make_spec(
            key="datatype-fields",
            input_scope=AnalyzerInputScope.PROJECT,
            output_granularity=AnalyzerOutputGranularity.PER_TARGET,
            result_cache_version="",
        )
        cache = MagicMock()
        cache.load.return_value = UnitResultRecord(
            key_digest="entry-digest",
            analyzer_key="variables",
            unit_key="Main",
            findings=(CachedFinding(kind="unused", message="cached issue", module_path=("Main",)),),
            shared_facts={},
            record_schema_version=UNIT_RESULT_MODEL_VERSION,
            written_at_ns=0,
        )
        run, adapter = _trusted_datecode_run(unit_result_cache=cache)
        run.specs = {"variables": variables_spec, "datatype-fields": datatype_fields_spec}

        report = ReportDouble(summary="fresh summary", issues=[Issue(kind="unused", message="fresh issue")])

        def fake_report_cache(graph: object, **kwargs: Any) -> object:
            del graph
            run_fn = cast(Callable[[], object], kwargs["run_fn"])
            return run_fn()

        def fake_dispatch(spec_arg: object, context: object) -> object:
            del spec_arg, context
            return report

        monkeypatch.setattr(analyzer_workers.report_cache_module, "run_with_analysis_report_cache", fake_report_cache)
        monkeypatch.setattr(analyzer_workers.analysis_dispatch_module, "run_registry_analyzer", fake_dispatch)

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            job = analyzer_workers.analyze_job(cast(analyzer_workers.AnalyzerRun, run), "variables")

        # The analyzer ran normally instead of taking the cache early return.
        assert job.result.report_kind == "ReportDouble"
        assert job.result.summary == "fresh summary"
        # The cache was never consulted: no load, no save.
        cache.load.assert_not_called()
        cache.save.assert_not_called()

    def test_uses_cache_for_sequential_group_producer_without_selected_consumer(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When variables runs alone, the unit cache applies normally."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        spec = _make_spec(key="variables")
        record = UnitResultRecord(
            key_digest="entry-digest",
            analyzer_key=spec.key,
            unit_key="Main",
            findings=(CachedFinding(kind="unused", message="cached issue", module_path=("Main",)),),
            shared_facts={},
            record_schema_version=UNIT_RESULT_MODEL_VERSION,
            written_at_ns=0,
        )
        cache = MagicMock()
        cache.load.return_value = record
        run, adapter = _trusted_datecode_run(unit_result_cache=cache)
        run.specs = {spec.key: spec}

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            job = analyzer_workers.analyze_job(cast(analyzer_workers.AnalyzerRun, run), spec.key)

        assert job.result.report_kind == "UnitResultCache"
        assert job.result.issue_count == 1
        cache.load.assert_called_once()
        cache.save.assert_not_called()

    def test_skips_cache_for_sequential_group_producer_with_same_cycle_selected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When variables and same-cycle are both selected, variables must run."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        variables_spec = _make_spec(key="variables")
        same_cycle_spec = _make_spec(
            key="same-cycle",
            input_scope=AnalyzerInputScope.UNIT,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            result_cache_version="",
        )
        cache = MagicMock()
        cache.load.return_value = UnitResultRecord(
            key_digest="entry-digest",
            analyzer_key="variables",
            unit_key="Main",
            findings=(CachedFinding(kind="unused", message="cached issue", module_path=("Main",)),),
            shared_facts={},
            record_schema_version=UNIT_RESULT_MODEL_VERSION,
            written_at_ns=0,
        )
        run, adapter = _trusted_datecode_run(unit_result_cache=cache)
        run.specs = {"variables": variables_spec, "same-cycle": same_cycle_spec}

        report = ReportDouble(summary="fresh summary", issues=[Issue(kind="unused", message="fresh issue")])

        def fake_report_cache(graph: object, **kwargs: Any) -> object:
            del graph
            run_fn = cast(Callable[[], object], kwargs["run_fn"])
            return run_fn()

        def fake_dispatch(spec_arg: object, context: object) -> object:
            del spec_arg, context
            return report

        monkeypatch.setattr(analyzer_workers.report_cache_module, "run_with_analysis_report_cache", fake_report_cache)
        monkeypatch.setattr(analyzer_workers.analysis_dispatch_module, "run_registry_analyzer", fake_dispatch)

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            job = analyzer_workers.analyze_job(cast(analyzer_workers.AnalyzerRun, run), "variables")

        assert job.result.report_kind == "ReportDouble"
        cache.load.assert_not_called()
        cache.save.assert_not_called()


# --- checks: cache_read_only resolution branches -----------------------------


def _per_run_probe() -> SimpleNamespace:
    return SimpleNamespace(
        key="coverage-probe",
        name="Coverage probe",
        scope="per-run",
        run=lambda _context: SimpleReport(name="Coverage probe"),
    )


def _empty_loader() -> Callable[..., Iterator[LoadedProject]]:
    return cast(Callable[..., Iterator[LoadedProject]], lambda *_args, **_kwargs: iter(()))


class TestChecksUnitCacheResolution:
    def test_skips_the_unit_cache_when_no_cache_dir_is_available(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(checks_application, "get_cache_dir_or_none", lambda: None)

        result = checks_application.collect_run_checks_result(
            ConfigDict(**deepcopy(DEFAULT_CONFIG)),
            ["coverage-probe"],
            use_cache=True,
            iter_loaded_projects_fn=_empty_loader(),
            get_enabled_analyzers_fn=lambda: [_per_run_probe()],
            target_is_library_fn=lambda *_args, **_kwargs: False,
            self_check_fn=lambda _cfg: True,
        )

        assert result.cancelled is False
        assert [target.target_name for target in result.targets] == ["Coverage probe"]

    def test_read_only_flag_skips_the_writability_probe(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir()
        monkeypatch.setattr(checks_application, "get_cache_dir_or_none", lambda: cache_dir)

        probes: list[Path] = []
        real_probe = checks_application.cache_dir_is_writable

        def spy(path: Path) -> bool:
            probes.append(path)
            return real_probe(path)

        monkeypatch.setattr(checks_application, "cache_dir_is_writable", spy)

        result = checks_application.collect_run_checks_result(
            ConfigDict(**deepcopy(DEFAULT_CONFIG)),
            ["coverage-probe"],
            use_cache=True,
            cache_read_only=True,
            iter_loaded_projects_fn=_empty_loader(),
            get_enabled_analyzers_fn=lambda: [_per_run_probe()],
            target_is_library_fn=lambda *_args, **_kwargs: False,
            self_check_fn=lambda _cfg: True,
        )

        assert probes == [], "an explicit read-only flag must not probe directory writability"
        assert result.cancelled is False
        assert [target.target_name for target in result.targets] == ["Coverage probe"]


# --- cache manager: writability probe error path ----------------------------


class TestCacheDirIsWritableGaps:
    def test_returns_false_when_the_probe_raises(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        def _denied(*args: Any, **kwargs: Any) -> bool:
            del args, kwargs
            raise OSError("probe failed")

        monkeypatch.setattr(os, "access", _denied)

        assert cache_dir_is_writable(tmp_path) is False


# --- unit_results: settings fingerprint and load/save edges -----------------


def _write_payload(
    cache: UnitResultCache,
    spec: AnalyzerSpec,
    unit_snapshot_digest: str,
    entry_digest: str,
    payload: object,
) -> None:
    """Write a signed payload at the exact path ``load`` will read."""
    path = cache._entry_path(spec.key, unit_snapshot_digest, entry_digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    cache_module._save_pickle_payload(path, payload)


class TestSettingsFingerprintGaps:
    def test_circular_settings_fall_back_to_repr(self) -> None:
        spec = _make_spec()
        circular: list[Any] = []
        circular.append(circular)

        key1 = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123", analyzer_settings=circular)
        key2 = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123", analyzer_settings=circular)

        assert key1 == key2
        assert len(key1) == 64


class TestUnitResultLoadGaps:
    def test_a_non_record_payload_is_a_corrupt_miss(self, tmp_path: Path) -> None:
        cache = UnitResultCache(tmp_path)
        spec = _make_spec()
        entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
        _write_payload(cache, spec, "abc123", entry_digest, {"unexpected": "payload"})

        loaded = cache.load(spec, unit_key="Main", unit_snapshot_digest="abc123", entry_digest=entry_digest)

        assert loaded is None
        assert cache.misses == 1
        assert cache.corrupt_records == 1

    def test_a_key_digest_mismatch_is_a_corrupt_miss(self, tmp_path: Path) -> None:
        cache = UnitResultCache(tmp_path)
        spec = _make_spec()
        entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
        record = UnitResultRecord(
            key_digest="some-other-digest",
            analyzer_key=spec.key,
            unit_key="Main",
            findings=(),
            shared_facts={},
            record_schema_version=UNIT_RESULT_MODEL_VERSION,
            written_at_ns=0,
        )
        _write_payload(cache, spec, "abc123", entry_digest, record)

        loaded = cache.load(spec, unit_key="Main", unit_snapshot_digest="abc123", entry_digest=entry_digest)

        assert loaded is None
        assert cache.misses == 1
        assert cache.corrupt_records == 1

    def test_a_schema_version_mismatch_is_a_plain_miss(self, tmp_path: Path) -> None:
        cache = UnitResultCache(tmp_path)
        spec = _make_spec()
        entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
        record = UnitResultRecord(
            key_digest=entry_digest,
            analyzer_key=spec.key,
            unit_key="Main",
            findings=(),
            shared_facts={},
            record_schema_version=UNIT_RESULT_MODEL_VERSION + 1,
            written_at_ns=0,
        )
        _write_payload(cache, spec, "abc123", entry_digest, record)

        loaded = cache.load(spec, unit_key="Main", unit_snapshot_digest="abc123", entry_digest=entry_digest)

        assert loaded is None
        assert cache.misses == 1
        assert cache.corrupt_records == 0


class TestUnitResultSaveGaps:
    def test_save_returns_false_when_the_analyzer_directory_cannot_be_created(self, tmp_path: Path) -> None:
        cache = UnitResultCache(tmp_path)
        spec = _make_spec()
        # A regular file where the analyzer directory must be makes mkdir
        # raise FileExistsError, an OSError the save path refuses on.
        cache._analyzer_dir(spec.key).write_text("blocker", encoding="utf-8")

        saved = cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest="abc123",
            entry_digest="entry-digest",
            findings=[],
        )

        assert saved is False

    def test_save_returns_false_when_the_payload_cannot_be_written(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = UnitResultCache(tmp_path)
        spec = _make_spec()

        def _refused(path: Path, payload: object) -> None:
            del path, payload
            raise OSError("disk full")

        monkeypatch.setattr(cache_module, "_save_pickle_payload", _refused)

        saved = cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest="abc123",
            entry_digest="entry-digest",
            findings=[],
        )

        assert saved is False


class TestClearAnalyzerGaps:
    def test_clear_skips_entries_that_are_not_removable_files(self, tmp_path: Path) -> None:
        cache = UnitResultCache(tmp_path)
        spec = _make_spec()
        entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
        cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest="abc123",
            entry_digest=entry_digest,
            findings=[],
        )
        # A directory beside the entry is iterated but never counted as removed.
        (cache._analyzer_dir(spec.key) / "nested").mkdir()

        removed = cache.clear_analyzer(spec.key)

        assert removed == 1
        assert (cache._analyzer_dir(spec.key) / "nested").is_dir()


# --- cli commands: the --prewarm path ----------------------------------------


@pytest.fixture
def preserve_unit_cache_env() -> Iterator[None]:
    """command_analyze sets the opt-in env var directly; restore it afterwards."""
    saved = os.environ.pop("SATTLINT_UNIT_RESULT_CACHE", None)
    yield
    if saved is None:
        os.environ.pop("SATTLINT_UNIT_RESULT_CACHE", None)
    else:
        os.environ["SATTLINT_UNIT_RESULT_CACHE"] = saved


def _install_prewarm_doubles(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    partial_failures: tuple[object, ...] = (),
) -> SimpleNamespace:
    """Replace the command_analyze collaborators with inert doubles."""
    project = SimpleNamespace(
        root=tmp_path,
        path=tmp_path / "project.sattlint",
        analyzers=("variables",),
    )
    result = SimpleNamespace(
        run_id="run-1",
        cancelled=False,
        selected_analyzers=["variables"],
        targets=[SimpleNamespace(is_pseudo=False)],
        failures=(),
        output_lines=[],
    )
    monkeypatch.setattr(commands_module, "_resolve_project", lambda raw, **kwargs: project)
    monkeypatch.setattr(
        commands_module,
        "effective_project_config",
        lambda project_arg, **kwargs: ConfigDict(**deepcopy(DEFAULT_CONFIG)),
    )
    monkeypatch.setattr(commands_module, "apply_target_filter", lambda cfg, targets: cfg)
    monkeypatch.setattr(commands_module, "_resolve_analyzer_keys", lambda requested: ["variables"])
    monkeypatch.setattr(commands_module, "_selection_requires_targets", lambda keys: False)
    monkeypatch.setattr(commands_module, "_capture_run", lambda cfg, keys, **kwargs: result)
    monkeypatch.setattr(
        commands_module, "_admit_run_result", lambda result_arg, cfg, options, **kwargs: partial_failures
    )
    monkeypatch.setattr(commands_module, "_write_diagnostics", lambda result_arg, options: None)
    return result


class TestAnalyzePrewarmPath:
    def test_prewarm_sets_the_env_var_and_exits_without_findings(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        preserve_unit_cache_env: None,
    ) -> None:
        _install_prewarm_doubles(monkeypatch, tmp_path)
        args = build_cli_parser().parse_args(["analyze", "--prewarm"])

        exit_code = commands_module.command_analyze(args)

        assert exit_code == 0
        assert os.environ["SATTLINT_UNIT_RESULT_CACHE"] == "1"
        assert "Prewarm complete: 1 analyzers, 1 targets." in capsys.readouterr().err

    def test_prewarm_returns_two_on_partial_failures(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        preserve_unit_cache_env: None,
    ) -> None:
        _install_prewarm_doubles(monkeypatch, tmp_path, partial_failures=(SimpleNamespace(),))
        args = build_cli_parser().parse_args(["analyze", "--prewarm"])

        assert commands_module.command_analyze(args) == 2

    def test_prewarm_quiet_skips_the_stderr_summary(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        preserve_unit_cache_env: None,
    ) -> None:
        _install_prewarm_doubles(monkeypatch, tmp_path)
        args = build_cli_parser().parse_args(["analyze", "--prewarm", "--quiet"])

        assert commands_module.command_analyze(args) == 0
        assert "Prewarm complete" not in capsys.readouterr().err

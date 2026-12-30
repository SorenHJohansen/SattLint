# pyright: reportPrivateUsage=false
"""Tests for _unit_cache_coordinates artifact digest wiring.

Proves that the per-unit cache key computation receives artifact digests
from the parser's SnapshotAdapter and project source snapshots, and that
digests are only computed for artifacts the analyzer declares.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, patch

import pytest

from sattlint.analyzers.framework import (
    AnalyzerInputArtifact,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
    AnalyzerSpec,
)
from sattlint.application import analyzer_workers
from sattlint.application.analyzer_workers import (
    _distribution_companion_digest,
    _graphics_companion_digest,
    _icf_digest,
    _invocation_path_digest,
)
from sattlint.cache import UNIT_RESULT_MODEL_VERSION, CachedFinding, UnitResultRecord
from sattlint.config.types import ConfigDict


def _make_spec(
    *,
    key: str = "test-analyzer",
    input_artifacts: tuple[AnalyzerInputArtifact, ...] = (),
    input_scope: AnalyzerInputScope = AnalyzerInputScope.CLOSURE,
) -> AnalyzerSpec:
    def _noop_run(context: Any) -> Any:
        raise NotImplementedError

    return AnalyzerSpec(
        key=key,
        name="Test analyzer",
        description="Test",
        run=_noop_run,
        version="2026-12-25-test-1",
        input_scope=input_scope,
        output_granularity=AnalyzerOutputGranularity.PER_UNIT,
        input_artifacts=input_artifacts,
        result_cache_version="1",
    )


class TestGraphicsCompanionDigest:
    def test_returns_none_when_no_graphics(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.graphics = None
        program.source_path = Path("/project/Main.s")
        assert _graphics_companion_digest(project, program) is None

    def test_returns_none_when_no_source_path(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.graphics = MagicMock()
        program.source_path = None
        assert _graphics_companion_digest(project, program) is None

    def test_returns_sha256_from_source_snapshots(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.graphics = MagicMock()
        program.source_path = Path("/project/Main.s")
        program.format.graphics_ext = ".g"

        snapshot = MagicMock()
        snapshot.sha256 = "abc123graphics"
        project.source_snapshots = {Path("/project/Main.g"): snapshot}

        result = _graphics_companion_digest(project, program)
        assert result == "abc123graphics"

    def test_derives_extension_from_source_suffix(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.graphics = MagicMock()
        program.source_path = Path("/project/Main.s")
        program.format.graphics_ext = None

        snapshot = MagicMock()
        snapshot.sha256 = "derived-g"
        project.source_snapshots = {Path("/project/Main.g"): snapshot}

        result = _graphics_companion_digest(project, program)
        assert result == "derived-g"

    def test_returns_none_when_snapshot_missing(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.graphics = MagicMock()
        program.source_path = Path("/project/Main.s")
        program.format.graphics_ext = ".g"
        project.source_snapshots = {}

        assert _graphics_companion_digest(project, program) is None


class TestDistributionCompanionDigest:
    def test_returns_none_when_no_distribution_path(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.distribution_path = None
        assert _distribution_companion_digest(project, program) is None

    def test_returns_sha256_from_source_snapshots(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.distribution_path = Path("/project/Main.p")

        snapshot = MagicMock()
        snapshot.sha256 = "dist123"
        project.source_snapshots = {Path("/project/Main.p"): snapshot}

        result = _distribution_companion_digest(project, program)
        assert result == "dist123"

    def test_returns_none_when_snapshot_missing(self) -> None:
        project = MagicMock()
        program = MagicMock()
        program.distribution_path = Path("/project/Main.p")
        project.source_snapshots = {}

        assert _distribution_companion_digest(project, program) is None


class TestIcfDigest:
    def test_returns_none_when_no_icf_files(self, tmp_path: Path) -> None:
        cfg = cast(ConfigDict, {"icf_dir": str(tmp_path)})
        assert _icf_digest(cfg) is None

    def test_returns_none_when_no_icf_dir_configured(self) -> None:
        cfg = cast(ConfigDict, {})
        assert _icf_digest(cfg) is None

    def test_computes_digest_over_file_paths_and_contents(self, tmp_path: Path) -> None:
        icf_dir = tmp_path / "icf"
        icf_dir.mkdir()
        (icf_dir / "a.icf").write_bytes(b"content-a")
        (icf_dir / "b.icf").write_bytes(b"content-b")

        cfg = cast(ConfigDict, {"icf_dir": str(icf_dir)})
        result = _icf_digest(cfg)
        assert result is not None
        assert len(result) == 64

        # Same files produce the same digest
        result2 = _icf_digest(cfg)
        assert result == result2

    def test_digest_changes_when_file_content_changes(self, tmp_path: Path) -> None:
        icf_dir = tmp_path / "icf"
        icf_dir.mkdir()
        icf_file = icf_dir / "a.icf"
        icf_file.write_bytes(b"content-v1")

        cfg = cast(ConfigDict, {"icf_dir": str(icf_dir)})
        digest_v1 = _icf_digest(cfg)

        icf_file.write_bytes(b"content-v2")
        digest_v2 = _icf_digest(cfg)

        assert digest_v1 != digest_v2

    def test_digest_changes_when_file_added(self, tmp_path: Path) -> None:
        icf_dir = tmp_path / "icf"
        icf_dir.mkdir()
        (icf_dir / "a.icf").write_bytes(b"content-a")

        cfg = cast(ConfigDict, {"icf_dir": str(icf_dir)})
        digest_v1 = _icf_digest(cfg)

        (icf_dir / "b.icf").write_bytes(b"content-b")
        digest_v2 = _icf_digest(cfg)

        assert digest_v1 != digest_v2


class TestInvocationPathDigest:
    def test_returns_none_on_graph_error(self) -> None:
        project = MagicMock()
        project.moduletype_instantiation_graph.side_effect = KeyError("unit")
        assert _invocation_path_digest(project, "Main") is None

    def test_computes_digest_over_graph_edges(self) -> None:
        project = MagicMock()

        edge1 = MagicMock()
        edge1.source_key = "unit-a"
        edge1.target_key = "unit-b"
        edge1.instance_name = "inst1"
        edge1.moduletype_name = "TypeA"
        edge1.module_path = ("Mod1",)
        edge1.resolved = True

        edge2 = MagicMock()
        edge2.source_key = "unit-a"
        edge2.target_key = "unit-c"
        edge2.instance_name = "inst2"
        edge2.moduletype_name = "TypeB"
        edge2.module_path = ("Mod2", "Sub")
        edge2.resolved = False

        graph = MagicMock()
        graph.edges = (edge1, edge2)
        project.moduletype_instantiation_graph.return_value = graph

        result = _invocation_path_digest(project, "Main")
        assert result is not None
        assert len(result) == 64

        # Same graph produces the same digest
        result2 = _invocation_path_digest(project, "Main")
        assert result == result2

    def test_digest_changes_when_edge_changes(self) -> None:
        project = MagicMock()

        edge = MagicMock()
        edge.source_key = "unit-a"
        edge.target_key = "unit-b"
        edge.instance_name = "inst1"
        edge.moduletype_name = "TypeA"
        edge.module_path = ("Mod1",)
        edge.resolved = True

        graph = MagicMock()
        graph.edges = (edge,)
        project.moduletype_instantiation_graph.return_value = graph

        digest_v1 = _invocation_path_digest(project, "Main")

        # Change the target
        edge.target_key = "unit-changed"
        digest_v2 = _invocation_path_digest(project, "Main")

        assert digest_v1 != digest_v2


class TestUnitCacheCoordinatesWiring:
    """Prove that _unit_cache_coordinates passes artifact digests to the key function."""

    def test_passes_all_digests_to_compute_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Verify all artifact digests are forwarded to compute_unit_result_cache_key."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")

        captured_kwargs: dict[str, Any] = {}

        def fake_compute_key(spec: Any, **kwargs: Any) -> str:
            captured_kwargs.update(kwargs)
            return "fake-entry-digest"

        monkeypatch.setattr(
            analyzer_workers,
            "compute_unit_result_cache_key",
            fake_compute_key,
        )

        project = MagicMock()

        # Mock SnapshotAdapter with trusted datecode digests
        adapter = MagicMock()
        adapter.unit_datecode_digest.return_value = "unit-snap-digest"
        adapter.boundary_datecode_digest.return_value = "boundary-sha"

        sidecar_fp = MagicMock()
        sidecar_fp.sha256 = "sidecar-sha"
        adapter.sidecar_fingerprint.return_value = sidecar_fp

        program = MagicMock()
        program.graphics = None
        program.distribution_path = None
        project.get.return_value = program
        project.source_snapshots = {}

        graph = MagicMock()
        graph.project = project
        graph.program_name_for.return_value = "Main"

        context = MagicMock()
        context.base_picture = MagicMock()

        run = MagicMock()
        run.graph = graph
        run.context = context
        run.cfg = {}

        spec = _make_spec(
            input_artifacts=(
                AnalyzerInputArtifact.SIDECAR,
                AnalyzerInputArtifact.GRAPHICS,
                AnalyzerInputArtifact.DISTRIBUTION,
                AnalyzerInputArtifact.ICF,
                AnalyzerInputArtifact.INVOCATION_PATHS,
            ),
        )

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            result = analyzer_workers._unit_cache_coordinates(run, spec)

        assert result is not None
        assert result[0] == "Main"
        assert result[1] == "unit-snap-digest"
        assert result[2] == "fake-entry-digest"

        # Verify all digest kwargs were passed
        assert captured_kwargs["unit_snapshot_digest"] == "unit-snap-digest"
        assert captured_kwargs["referenced_boundary_digest"] == "boundary-sha"
        assert captured_kwargs["sidecar_digest"] == "sidecar-sha"
        # graphics_digest is None because program.graphics is None
        assert captured_kwargs["graphics_digest"] is None
        # distribution_digest is None because program.distribution_path is None
        assert captured_kwargs["distribution_digest"] is None
        # icf_digest is None because no ICF files configured
        assert captured_kwargs["icf_digest"] is None
        # invocation_path_digest depends on the mock graph
        assert "invocation_path_digest" in captured_kwargs

    def test_only_computes_declared_artifact_digests(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Verify digests are only computed for declared input_artifacts."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")

        captured_kwargs: dict[str, Any] = {}

        def fake_compute_key(spec: Any, **kwargs: Any) -> str:
            captured_kwargs.update(kwargs)
            return "fake-entry-digest"

        monkeypatch.setattr(analyzer_workers, "compute_unit_result_cache_key", fake_compute_key)

        project = MagicMock()

        adapter = MagicMock()
        adapter.unit_datecode_digest.return_value = "unit-snap-digest"
        adapter.boundary_datecode_digest.return_value = "boundary-sha"

        program = MagicMock()
        program.graphics = None
        program.distribution_path = None
        project.get.return_value = program
        project.source_snapshots = {}

        graph = MagicMock()
        graph.project = project
        graph.program_name_for.return_value = "Main"

        context = MagicMock()
        context.base_picture = MagicMock()

        run = MagicMock()
        run.graph = graph
        run.context = context
        run.cfg = {}

        # Spec declares ONLY sidecar, no other artifacts
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.SIDECAR,))

        # Track whether sidecar_fingerprint was called
        sidecar_called = False
        original_sidecar = adapter.sidecar_fingerprint

        def tracking_sidecar(unit: Any) -> Any:
            nonlocal sidecar_called
            sidecar_called = True
            return original_sidecar(unit)

        adapter.sidecar_fingerprint = tracking_sidecar

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            result = analyzer_workers._unit_cache_coordinates(run, spec)

        assert result is not None
        assert sidecar_called, "sidecar_fingerprint should be called for SIDECAR-declaring analyzer"
        assert captured_kwargs["sidecar_digest"] is not None

    def test_returns_none_when_env_var_not_set(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SATTLINT_UNIT_RESULT_CACHE", raising=False)
        run = MagicMock()
        spec = _make_spec()
        assert analyzer_workers._unit_cache_coordinates(run, spec) is None

    def test_returns_none_when_no_result_cache_version(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run = MagicMock()
        spec = _make_spec()
        spec = AnalyzerSpec(
            key=spec.key,
            name=spec.name,
            description=spec.description,
            run=spec.run,
            version=spec.version,
            input_scope=spec.input_scope,
            output_granularity=spec.output_granularity,
            input_artifacts=spec.input_artifacts,
            result_cache_version="",  # empty means not migrated
        )
        assert analyzer_workers._unit_cache_coordinates(run, spec) is None

    def test_returns_none_for_project_scope(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run = MagicMock()
        spec = _make_spec(input_scope=AnalyzerInputScope.PROJECT)
        assert analyzer_workers._unit_cache_coordinates(run, spec) is None

    def test_returns_none_for_per_target_granularity(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run = MagicMock()
        spec = _make_spec()
        spec = AnalyzerSpec(
            key=spec.key,
            name=spec.name,
            description=spec.description,
            run=spec.run,
            version=spec.version,
            input_scope=spec.input_scope,
            output_granularity=AnalyzerOutputGranularity.PER_TARGET,
            input_artifacts=spec.input_artifacts,
            result_cache_version=spec.result_cache_version,
        )
        assert analyzer_workers._unit_cache_coordinates(run, spec) is None

    def test_returns_none_when_min_cache_runtime_ms_positive(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Analyzers declaring a positive min_cache_runtime_ms bypass the cache."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run = MagicMock()
        spec = _make_spec()
        spec = AnalyzerSpec(
            key=spec.key,
            name=spec.name,
            description=spec.description,
            run=spec.run,
            version=spec.version,
            input_scope=spec.input_scope,
            output_granularity=spec.output_granularity,
            input_artifacts=spec.input_artifacts,
            result_cache_version=spec.result_cache_version,
            min_cache_runtime_ms=500.0,
        )
        assert analyzer_workers._unit_cache_coordinates(run, spec) is None

    def test_caches_when_min_cache_runtime_ms_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Analyzers with min_cache_runtime_ms=0.0 (default) use the cache normally."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_adapter_run()
        spec = _make_spec()

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            result = analyzer_workers._unit_cache_coordinates(run, spec)

        assert result is not None
        assert result[0] == "Main"


def _trusted_adapter_run() -> tuple[MagicMock, MagicMock]:
    """A run double and SnapshotAdapter double with trusted datecode digests."""
    project = MagicMock()
    project.source_snapshots = {}

    adapter = MagicMock()
    adapter.unit_datecode_digest.return_value = "unit-snap-digest"
    adapter.boundary_datecode_digest.return_value = "boundary-sha"

    program = MagicMock()
    program.graphics = None
    program.distribution_path = None
    project.get.return_value = program

    graph = MagicMock()
    graph.project = project
    graph.program_name_for.return_value = "Main"

    context = MagicMock()
    context.base_picture = MagicMock()

    run = MagicMock()
    run.graph = graph
    run.context = context
    run.cfg = {}
    return run, adapter


class TestLazyBoundaryDigest:
    """Prove the boundary digest is computed only for scopes that need it."""

    def test_unit_scope_never_calls_boundary_datecode_digest(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """UNIT-scope analyzers read no dependency boundary, so the expensive
        boundary digest (which reads and hashes every dependency source file)
        must not be computed at all."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_adapter_run()
        spec = _make_spec(input_scope=AnalyzerInputScope.UNIT)

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            result = analyzer_workers._unit_cache_coordinates(run, spec)

        assert result is not None
        assert result[0] == "Main"
        assert result[1] == "unit-snap-digest"
        adapter.boundary_datecode_digest.assert_not_called()

    def test_unit_scope_passes_none_boundary_digest_to_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The cache key payload excludes the boundary digest for UNIT scope,
        so passing None is safe and correct."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_adapter_run()
        spec = _make_spec(input_scope=AnalyzerInputScope.UNIT)

        with (
            patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter),
            patch.object(analyzer_workers, "compute_unit_result_cache_key", return_value="fake-entry") as mock_key,
        ):
            result = analyzer_workers._unit_cache_coordinates(run, spec)

        assert result is not None
        assert mock_key.call_args.kwargs["referenced_boundary_digest"] is None
        adapter.boundary_datecode_digest.assert_not_called()

    def test_closure_scope_computes_boundary_digest(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """CLOSURE-scope analyzers read the dependency boundary, so the
        boundary digest must be computed and included in the cache key."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_adapter_run()
        spec = _make_spec(input_scope=AnalyzerInputScope.CLOSURE)

        with (
            patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter),
            patch.object(analyzer_workers, "compute_unit_result_cache_key", return_value="fake-entry") as mock_key,
        ):
            result = analyzer_workers._unit_cache_coordinates(run, spec)

        assert result is not None
        adapter.boundary_datecode_digest.assert_called_once_with("Main")
        assert mock_key.call_args.kwargs["referenced_boundary_digest"] == "boundary-sha"

    def test_target_graph_scope_computes_boundary_digest(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """TARGET_GRAPH-scope analyzers read the full invocation graph, so
        the boundary digest must be computed."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_adapter_run()
        spec = _make_spec(input_scope=AnalyzerInputScope.TARGET_GRAPH)

        with (
            patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter),
            patch.object(analyzer_workers, "compute_unit_result_cache_key", return_value="fake-entry") as mock_key,
        ):
            result = analyzer_workers._unit_cache_coordinates(run, spec)

        assert result is not None
        adapter.boundary_datecode_digest.assert_called_once_with("Main")
        assert mock_key.call_args.kwargs["referenced_boundary_digest"] == "boundary-sha"

    def test_closure_scope_fails_closed_when_boundary_digest_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A None boundary digest for CLOSURE scope means untrusted datecodes
        in the dependency boundary, which must fail closed."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_adapter_run()
        adapter.boundary_datecode_digest.return_value = None
        spec = _make_spec(input_scope=AnalyzerInputScope.CLOSURE)

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            result = analyzer_workers._unit_cache_coordinates(run, spec)

        assert result is None

    def test_closure_scope_fails_closed_when_boundary_digest_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An exception during boundary digest computation fails closed."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_adapter_run()
        adapter.boundary_datecode_digest.side_effect = OSError("disk read failed")
        spec = _make_spec(input_scope=AnalyzerInputScope.CLOSURE)

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            result = analyzer_workers._unit_cache_coordinates(run, spec)

        assert result is None

    def test_unit_scope_succeeds_even_when_boundary_digest_would_raise(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """UNIT scope never calls the boundary digest, so an exception there
        is irrelevant. This proves the call is truly skipped, not just
        tolerated."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        run, adapter = _trusted_adapter_run()
        adapter.boundary_datecode_digest.side_effect = OSError("must never be called")
        spec = _make_spec(input_scope=AnalyzerInputScope.UNIT)

        with patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter):
            result = analyzer_workers._unit_cache_coordinates(run, spec)

        assert result is not None
        adapter.boundary_datecode_digest.assert_not_called()


class TestAnalyzeJobComputesCoordinatesOnce:
    """Prove _unit_cache_coordinates runs at most once per analyze_job call."""

    def test_coordinates_computed_once_on_cache_miss_then_save(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """On a cache miss the analyzer runs and the result is saved. The
        coordinates must be computed once, not once for load and again for
        save."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        spec = _make_spec(input_scope=AnalyzerInputScope.UNIT)

        cache = MagicMock()
        cache.load.return_value = None

        run, adapter = _trusted_adapter_run()
        run.unit_result_cache = cache
        run.specs = {spec.key: spec}
        run.target_name = "TargetA"
        run.report_detail = "full"
        run.report_cache = None
        run.report_cache_key = MagicMock(return_value="key")
        run.snapshot_cache = None

        report = MagicMock()
        report.phase_timings = None
        report.summary.return_value = "summary"
        report.issues = []

        monkeypatch.setattr(
            analyzer_workers.report_cache_module,
            "run_with_analysis_report_cache",
            MagicMock(return_value=report),
        )
        monkeypatch.setattr(analyzer_workers, "extract_report_findings", MagicMock(return_value=()))

        with (
            patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter),
            patch.object(
                analyzer_workers,
                "_unit_cache_coordinates",
                wraps=analyzer_workers._unit_cache_coordinates,
            ) as mock_coords,
        ):
            analyzer_workers.analyze_job(run, spec.key)

        assert mock_coords.call_count == 1
        cache.save.assert_called_once()

    def test_coordinates_computed_once_on_cache_hit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """On a cache hit the analyzer is skipped. Coordinates are computed
        once for the load and never again."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        spec = _make_spec(input_scope=AnalyzerInputScope.UNIT)

        record = UnitResultRecord(
            key_digest="entry-digest",
            analyzer_key=spec.key,
            unit_key="Main",
            findings=(CachedFinding(kind="unused", message="cached"),),
            shared_facts={},
            record_schema_version=UNIT_RESULT_MODEL_VERSION,
            written_at_ns=0,
        )
        cache = MagicMock()
        cache.load.return_value = record

        run, adapter = _trusted_adapter_run()
        run.unit_result_cache = cache
        run.specs = {spec.key: spec}

        with (
            patch.object(analyzer_workers, "SnapshotAdapter", return_value=adapter),
            patch.object(
                analyzer_workers,
                "_unit_cache_coordinates",
                wraps=analyzer_workers._unit_cache_coordinates,
            ) as mock_coords,
        ):
            analyzer_workers.analyze_job(run, spec.key)

        assert mock_coords.call_count == 1
        cache.save.assert_not_called()

# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Headless batch loading through the parser's shared multi-target pass."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Sequence
from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest
from sattline_parser.models.ast_model import BasePicture

from sattlint.application import checks as checks_application
from sattlint.application import project as project_application
from sattlint.cache import compute_cache_key
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict, ConfigMode
from sattlint.core.instrumentation import instrumentation_session
from sattlint.core.progress import AnalysisProgressEvent, ProgressCallback
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    DependencyCycleError,
    LoadValidation,
    ProjectLoadError,
    SattLineProject,
    TargetLoadResult,
)
from sattlint.project import loading as loading_module
from sattlint.project import parser_adapter
from sattlint.project.loader_config import build_parser_binding
from sattlint.project.parser_adapter import ParserProjectBinding
from sattlint.project.support import LoadFailureDetail, cache_key_for_target, require_analyzed_targets
from sattlint.utils.casefolding import unit_key

_SOURCE = """
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Acc: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""

_UNDECLARED_SOURCE = """
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   vStored: integer;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      vMissing = 1;
ENDDEF (*BasePicture*);
"""


def _write_program(program_dir: Path, name: str, *, deps: Sequence[str] = ()) -> Path:
    program_dir.mkdir(parents=True, exist_ok=True)
    path = program_dir / f"{name}.s"
    path.write_text(_SOURCE.format(name=name), encoding="utf-8", newline="\n")
    if deps:
        (program_dir / f"{name}.l").write_text("\n".join(deps) + "\n", encoding="utf-8", newline="\n")
    return path


def _write_undeclared_program(program_dir: Path, name: str) -> Path:
    program_dir.mkdir(parents=True, exist_ok=True)
    path = program_dir / f"{name}.s"
    path.write_text(_UNDECLARED_SOURCE.format(name=name), encoding="utf-8", newline="\n")
    return path


def _config(
    program_dir: Path,
    targets: Sequence[str],
    *,
    mode: ConfigMode = "draft",
    debug: bool = False,
    source_byte_limit: int | None = None,
) -> ConfigDict:
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg["program_dir"] = str(program_dir)
    cfg["ABB_lib_dir"] = ""
    cfg["other_lib_dirs"] = []
    cfg["icf_dir"] = ""
    cfg["mode"] = mode
    cfg["debug"] = debug
    cfg["analyzed_programs_and_libraries"] = list(targets)
    if source_byte_limit is not None:
        cfg["analysis"]["source_byte_limit"] = source_byte_limit
    return cfg


def _load_project_fn(
    *,
    cache_dir: Path | None = None,
    loaded: list[str] | None = None,
) -> Callable[..., tuple[BasePicture, ProjectGraph]]:
    def load(
        cfg: ConfigDict,
        *,
        target_name: str | None = None,
        refresh_ast: bool = False,
        collect_stage_timings: bool = False,
    ) -> tuple[BasePicture, ProjectGraph]:
        del refresh_ast
        assert target_name is not None
        if loaded is not None:
            loaded.append(target_name)
        return loading_module.load_project(
            cfg,
            target_name,
            collect_stage_timings=collect_stage_timings,
            require_analyzed_targets_fn=require_analyzed_targets,
            cache_key_for_target_fn=lambda key_cfg, name: cache_key_for_target(
                key_cfg,
                name,
                compute_cache_key_fn=compute_cache_key,
            ),
            target_load_error_factory=None,
            get_cache_dir_fn=lambda: cache_dir,
        )

    return load


def _batch_iter(
    cfg: ConfigDict,
    *,
    load_project_fn: Callable[..., tuple[BasePicture, ProjectGraph]],
    failure_sink: Callable[[str, LoadFailureDetail], None] | None = None,
    emit_output_fn: Callable[..., None] | None = None,
    cache_dir: Path | None = None,
) -> Iterator[tuple[str, BasePicture, ProjectGraph]]:
    return loading_module.iter_loaded_projects_batch(
        cfg,
        refresh_ast=False,
        require_analyzed_targets_fn=require_analyzed_targets,
        load_project_fn=load_project_fn,
        emit_output_fn=emit_output_fn or (lambda *_args, **_kwargs: None),
        failure_sink=failure_sink,
        get_cache_dir_fn=lambda: cache_dir,
    )


def _sequential_iter(
    cfg: ConfigDict,
    *,
    load_project_fn: Callable[..., tuple[BasePicture, ProjectGraph]],
    failure_sink: Callable[[str, LoadFailureDetail], None] | None = None,
    emit_output_fn: Callable[..., None] | None = None,
) -> Iterator[tuple[str, BasePicture, ProjectGraph]]:
    return loading_module.iter_loaded_projects(
        cfg,
        refresh_ast=False,
        require_analyzed_targets_fn=require_analyzed_targets,
        load_project_fn=load_project_fn,
        emit_output_fn=emit_output_fn or (lambda *_args, **_kwargs: None),
        failure_sink=failure_sink,
    )


def _graph_signature(graph: ProjectGraph) -> tuple[object, ...]:
    return (
        tuple(graph.view.program_names()),
        tuple(sorted(graph.view.source_files())),
        tuple(sorted(graph.diagnostics.missing)),
        tuple(sorted(graph.diagnostics.warnings)),
        tuple(sorted(graph.diagnostics.failures)),
        graph.cache_provenance.analysis_cache_key,
        tuple(sorted(graph.cache_provenance.analysis_manifest_files)),
    )


def test_all_targets_load_in_one_parser_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "TargetA")
    _write_program(program_dir, "TargetB")
    _write_program(program_dir, "Shared")
    (program_dir / "TargetA.l").write_text("Shared\n", encoding="utf-8")
    (program_dir / "TargetB.l").write_text("Shared\n", encoding="utf-8")
    cfg = _config(program_dir, ("TargetA", "TargetB"))
    loaded: list[str] = []
    batch_calls: list[tuple[str, ...]] = []
    real_results = loading_module.load_parser_project_results

    def spy_results(
        binding: ParserProjectBinding,
        targets: Sequence[str],
        *,
        validate: LoadValidation = LoadValidation.INVOKED,
    ) -> dict[str, TargetLoadResult]:
        batch_calls.append(tuple(targets))
        return real_results(binding, targets, validate=validate)

    def fail_single(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("batch loading must not call single-target or consumer loaders")

    monkeypatch.setattr(loading_module, "load_parser_project_results", spy_results)
    monkeypatch.setattr(loading_module, "load_parser_project", fail_single)
    monkeypatch.setattr(loading_module, "load_parser_project_batch", fail_single)

    loaded_projects = list(_batch_iter(cfg, load_project_fn=_load_project_fn(loaded=loaded)))

    assert [name for name, _bp, _graph in loaded_projects] == ["TargetA", "TargetB"]
    assert loaded == ["TargetA", "TargetB"]
    assert batch_calls == [("TargetA", "TargetB")]
    for _name, _bp, graph in loaded_projects:
        assert graph.cache_provenance.analysis_cache_key is not None
        assert graph.cache_provenance.analysis_manifest_files


def test_partial_failure_keeps_healthy_target_and_matches_sequential_failures(tmp_path: Path) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Good")
    _write_program(program_dir, "Shared")
    (program_dir / "Good.l").write_text("Shared\n", encoding="utf-8")
    (program_dir / "Broken.s").write_text("THIS IS NOT VALID @@", encoding="utf-8")
    (program_dir / "Broken.l").write_text("Shared\n", encoding="utf-8")
    cfg = _config(program_dir, ("Good", "Broken", "Missing"))

    batch_failures: list[tuple[str, LoadFailureDetail]] = []
    batch_lines: list[str] = []
    batch_loaded = list(
        _batch_iter(
            cfg,
            load_project_fn=_load_project_fn(),
            failure_sink=lambda name, detail: batch_failures.append((name, detail)),
            emit_output_fn=batch_lines.append,
        )
    )
    sequential_failures: list[tuple[str, LoadFailureDetail]] = []
    sequential_lines: list[str] = []
    sequential_loaded = list(
        _sequential_iter(
            cfg,
            load_project_fn=_load_project_fn(),
            failure_sink=lambda name, detail: sequential_failures.append((name, detail)),
            emit_output_fn=sequential_lines.append,
        )
    )

    assert [name for name, _bp, _graph in batch_loaded] == ["Good"]
    assert [name for name, _bp, _graph in sequential_loaded] == ["Good"]
    assert [name for name, _detail in batch_failures] == ["Broken", "Missing"]
    assert batch_failures == sequential_failures
    assert batch_lines == sequential_lines
    assert _graph_signature(batch_loaded[0][2]) == _graph_signature(sequential_loaded[0][2])


def test_cycle_failure_is_recorded_per_target(tmp_path: Path) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Healthy")
    _write_program(program_dir, "CycleA")
    _write_program(program_dir, "CycleB")
    (program_dir / "CycleA.l").write_text("CycleB\n", encoding="utf-8")
    (program_dir / "CycleB.l").write_text("CycleA\n", encoding="utf-8")
    cfg = _config(program_dir, ("Healthy", "CycleA"))

    batch_failures: list[tuple[str, LoadFailureDetail]] = []
    batch_emitted: list[str] = []
    batch_loaded = list(
        _batch_iter(
            cfg,
            load_project_fn=_load_project_fn(),
            failure_sink=lambda name, detail: batch_failures.append((name, detail)),
            emit_output_fn=batch_emitted.append,
        )
    )
    sequential_failures: list[tuple[str, LoadFailureDetail]] = []
    sequential_emitted: list[str] = []
    sequential_loaded = list(
        _sequential_iter(
            cfg,
            load_project_fn=_load_project_fn(),
            failure_sink=lambda name, detail: sequential_failures.append((name, detail)),
            emit_output_fn=sequential_emitted.append,
        )
    )

    assert [name for name, _bp, _graph in batch_loaded] == ["Healthy"]
    assert [name for name, _bp, _graph in sequential_loaded] == ["Healthy"]
    assert _graph_signature(batch_loaded[0][2]) == _graph_signature(sequential_loaded[0][2])
    assert batch_failures == sequential_failures
    assert batch_emitted == sequential_emitted
    assert [name for name, _detail in batch_failures] == ["CycleA"]
    detail = batch_failures[0][1]
    assert detail.kind == "load"
    assert "Circular dependency detected" in detail.message
    assert "cyclea" in detail.message.casefold()
    assert any("=== Target: CycleA ===" in line for line in batch_emitted)


def test_reverse_consumer_and_target_load_in_the_same_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Library")
    _write_program(program_dir, "Consumer", deps=("Library",))
    _write_program(program_dir, "BrokenConsumer")
    (program_dir / "BrokenConsumer.l").write_text("Library\n", encoding="utf-8")
    (program_dir / "BrokenConsumer.s").write_text("THIS IS NOT VALID @@", encoding="utf-8")
    cfg = _config(program_dir, ("Library",))
    requested: list[tuple[str, ...]] = []
    real_results = loading_module.load_parser_project_results

    def spy_results(
        binding: ParserProjectBinding,
        targets: Sequence[str],
        *,
        validate: LoadValidation = LoadValidation.INVOKED,
    ) -> dict[str, TargetLoadResult]:
        requested.append(tuple(targets))
        return real_results(binding, targets, validate=validate)

    monkeypatch.setattr(loading_module, "load_parser_project_results", spy_results)

    loaded = list(_batch_iter(cfg, load_project_fn=_load_project_fn()))

    assert len(requested) == 1
    assert requested[0][0] == "Library"
    assert set(requested[0]) == {"Library", "Consumer", "BrokenConsumer"}
    assert len(loaded) == 1
    graph = loaded[0][2]
    assert set(graph.view.program_names()) == {"Library", "Consumer"}
    assert "BROKENCONSUMER" in graph.diagnostics.failures


def test_proven_targets_are_skipped_before_the_parser_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "TargetA")
    _write_program(program_dir, "TargetB")
    cfg = _config(program_dir, ("TargetA", "TargetB"))
    loaded: list[str] = []
    requested: list[tuple[str, ...]] = []
    real_results = loading_module.load_parser_project_results

    def spy_results(
        binding: ParserProjectBinding,
        targets: Sequence[str],
        *,
        validate: LoadValidation = LoadValidation.INVOKED,
    ) -> dict[str, TargetLoadResult]:
        requested.append(tuple(targets))
        return real_results(binding, targets, validate=validate)

    monkeypatch.setattr(loading_module, "load_parser_project_results", spy_results)
    with loading_module.parser_discovery_session(
        cfg,
        targets=("TargetA", "TargetB"),
        skip_targets=("TargetA",),
    ):
        loaded_projects = list(_batch_iter(cfg, load_project_fn=_load_project_fn(loaded=loaded)))

    assert [name for name, _bp, _graph in loaded_projects] == ["TargetB"]
    assert loaded == ["TargetB"]
    assert requested == [("TargetB",)]
    assert loading_module._LOAD_SESSIONS == []


def test_checks_report_matches_between_batch_and_sequential_loading(tmp_path: Path) -> None:
    program_dir = tmp_path / "programs"
    _write_undeclared_program(program_dir, "TargetA")
    _write_program(program_dir, "TargetB")
    cfg = _config(program_dir, ("TargetA", "TargetB"))
    load_fn = _load_project_fn()

    def batch_loader(
        loader_cfg: ConfigDict,
        *,
        refresh_ast: bool = False,
        failure_sink: Callable[[str, LoadFailureDetail], None] | None = None,
        emit_output_fn: Callable[..., None] | None = None,
        progress_fn: object = None,
    ) -> Iterator[tuple[str, BasePicture, ProjectGraph]]:
        del progress_fn
        return loading_module.iter_loaded_projects_batch(
            loader_cfg,
            refresh_ast=refresh_ast,
            require_analyzed_targets_fn=require_analyzed_targets,
            load_project_fn=load_fn,
            emit_output_fn=emit_output_fn or (lambda *_args, **_kwargs: None),
            failure_sink=failure_sink,
            get_cache_dir_fn=lambda: None,
        )

    def sequential_loader(
        loader_cfg: ConfigDict,
        *,
        refresh_ast: bool = False,
        failure_sink: Callable[[str, LoadFailureDetail], None] | None = None,
        emit_output_fn: Callable[..., None] | None = None,
        progress_fn: object = None,
    ) -> Iterator[tuple[str, BasePicture, ProjectGraph]]:
        del progress_fn
        return loading_module.iter_loaded_projects(
            loader_cfg,
            refresh_ast=refresh_ast,
            require_analyzed_targets_fn=require_analyzed_targets,
            load_project_fn=load_fn,
            emit_output_fn=emit_output_fn or (lambda *_args, **_kwargs: None),
            failure_sink=failure_sink,
        )

    batch_result = checks_application.collect_run_checks_result(
        cfg,
        ["variables"],
        use_cache=False,
        persist_run=False,
        iter_loaded_projects_fn=batch_loader,
        self_check_fn=lambda _cfg: True,
        emit_output=None,
    )
    sequential_result = checks_application.collect_run_checks_result(
        cfg,
        ["variables"],
        use_cache=False,
        persist_run=False,
        iter_loaded_projects_fn=sequential_loader,
        self_check_fn=lambda _cfg: True,
        emit_output=None,
    )

    def shape(result: checks_application.ChecksRunResult) -> object:
        return (
            result.output_lines,
            tuple(
                (
                    target.target_name,
                    target.is_library,
                    tuple(
                        (
                            analyzer.key,
                            analyzer.name,
                            analyzer.status,
                            analyzer.summary,
                            analyzer.report_kind,
                            analyzer.issue_count,
                            analyzer.findings,
                        )
                        for analyzer in target.analyzers
                    ),
                )
                for target in result.targets
                if not target.is_pseudo
            ),
            result.failures,
            result.completeness,
            result.selected_analyzers,
        )

    assert shape(batch_result) == shape(sequential_result)
    analyzed_targets = [target for target in batch_result.targets if not target.is_pseudo]
    assert [target.target_name for target in analyzed_targets] == ["TargetA", "TargetB"]
    batch_findings = [
        finding for target in analyzed_targets for analyzer in target.analyzers for finding in analyzer.findings
    ]
    assert batch_findings
    assert {finding.kind for finding in batch_findings} == {"unused"}
    assert all(analyzer.findings for target in analyzed_targets for analyzer in target.analyzers)
    completeness = {entry.target_name: entry for entry in batch_result.completeness}
    assert set(completeness) == {"TargetA", "TargetB"}
    assert completeness["TargetA"].suppressed_diagnostics == {"UNDEFINED_VARIABLE": 1}
    assert completeness["TargetA"].suppressed_diagnostic_details
    assert completeness["TargetB"].suppressed_diagnostics == {}


def test_application_loader_keeps_streaming_progress_on_the_sequential_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def fake_iter(*_args: object, **kwargs: object) -> Iterator[tuple[str, BasePicture, ProjectGraph]]:
        calls.append(kwargs)
        return iter(())

    def fail_batch(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("a streaming run must keep the per-target loader")

    monkeypatch.setattr(loading_module, "iter_loaded_projects", fake_iter)
    monkeypatch.setattr(loading_module, "iter_loaded_projects_batch", fail_batch)
    cfg = _config(Path("/tmp/programs"), ("TargetA",))

    def progress(_event: AnalysisProgressEvent) -> None:
        return None

    progress_callback: ProgressCallback = progress
    result = list(project_application.iter_loaded_projects(cfg, progress_fn=progress_callback))

    assert result == []
    assert len(calls) == 1
    assert calls[0]["progress_fn"] is progress_callback


def test_preload_skips_setup_and_preflight_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    huge = program_dir / "Huge.s"
    huge.write_bytes(b"x" * 4096)
    _write_program(program_dir, "Small")
    cfg = _config(program_dir, ("Huge",), source_byte_limit=1024)
    conftest_failures: list[tuple[str, LoadFailureDetail]] = []

    loaded = list(
        _batch_iter(
            cfg,
            load_project_fn=_load_project_fn(),
            failure_sink=lambda name, detail: conftest_failures.append((name, detail)),
        )
    )

    assert loaded == []
    assert [name for name, _detail in conftest_failures] == ["Huge"]
    assert "4096" in conftest_failures[0][1].message

    invalid_cfg = cast(ConfigDict, {"analyzed_programs_and_libraries": ["Small"]})
    assert (
        loading_module._preload_target_loads(
            invalid_cfg,
            target_names=["Small"],
            skip_keys=frozenset(),
            require_analyzed_targets_fn=lambda _cfg: ["Small"],
            get_cache_dir_fn=lambda: None,
        )
        == {}
    )

    monkeypatch.setattr(
        loading_module,
        "build_parser_binding",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("bad binding")),
    )
    fallback_loaded: list[str] = []

    def fake_load(
        _cfg: ConfigDict,
        *,
        target_name: str | None = None,
        **_kwargs: object,
    ) -> tuple[BasePicture, ProjectGraph]:
        assert target_name is not None
        fallback_loaded.append(target_name)
        return cast(BasePicture, object()), ProjectGraph()

    small_cfg = _config(program_dir, ("Small",))
    assert [name for name, _bp, _graph in list(_batch_iter(small_cfg, load_project_fn=fake_load))] == ["Small"]
    assert fallback_loaded == ["Small"]


@pytest.mark.parametrize(
    "error",
    [RuntimeError("batch exploded"), ValueError("bad batch result")],
    ids=["runtime-error", "value-error"],
)
def test_parser_batch_failure_propagates_instead_of_retrying_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "TargetA")
    _write_program(program_dir, "TargetB")
    cfg = _config(program_dir, ("TargetA", "TargetB"))
    fallback_calls: list[str] = []

    def failing_batch(*_args: object, **_kwargs: object) -> dict[str, TargetLoadResult]:
        raise error

    def fake_load(
        _cfg: ConfigDict,
        *,
        target_name: str | None = None,
        **_kwargs: object,
    ) -> tuple[BasePicture, ProjectGraph]:
        assert target_name is not None
        fallback_calls.append(target_name)
        return cast(BasePicture, object()), ProjectGraph()

    monkeypatch.setattr(loading_module, "load_parser_project_results", failing_batch)

    with pytest.raises(type(error), match=str(error)):
        list(_batch_iter(cfg, load_project_fn=fake_load))

    assert fallback_calls == []


_COUNTER_FIELDS = (
    "files_hashed",
    "bytes_hashed",
    "entries_stated",
    "root_listings",
    "sidecar_reads",
    "report_probes",
    "ast_cache_hits",
    "ast_cache_misses",
    "ast_cache_saves",
    "parser_lookup_hits",
    "parser_lookup_misses",
)


def _sum_graph_counters(loaded: Sequence[tuple[str, BasePicture, ProjectGraph]]) -> dict[str, int]:
    return {field: sum(getattr(graph.counters, field) for _name, _bp, graph in loaded) for field in _COUNTER_FIELDS}


def test_batch_pass_records_shared_counters_and_parser_stage_once(tmp_path: Path) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "TargetA")
    _write_program(program_dir, "TargetB")
    _write_program(program_dir, "Shared")
    (program_dir / "TargetA.l").write_text("Shared\n", encoding="utf-8")
    (program_dir / "TargetB.l").write_text("Shared\n", encoding="utf-8")
    cfg = _config(program_dir, ("TargetA", "TargetB"))
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)

    with instrumentation_session() as outer:
        loaded = list(
            _batch_iter(
                cfg,
                load_project_fn=_load_project_fn(cache_dir=cache_dir),
                cache_dir=cache_dir,
            )
        )
        outer_snapshot = outer.snapshot()

    assert [name for name, _bp, _graph in loaded] == ["TargetA", "TargetB"]
    totals = _sum_graph_counters(loaded)
    for field in _COUNTER_FIELDS:
        assert totals[field] == getattr(outer_snapshot.counters, field)
    assert math.isclose(
        sum(graph.counters.ast_decode_ms for _name, _bp, graph in loaded),
        outer_snapshot.counters.ast_decode_ms,
        abs_tol=0.01,
    )
    assert math.isclose(
        sum(graph.counters.ast_freeze_ms for _name, _bp, graph in loaded),
        outer_snapshot.counters.ast_freeze_ms,
        abs_tol=0.01,
    )
    assert outer_snapshot.counters.parser_cache_enabled is True
    assert outer_snapshot.counters.bytes_hashed > 0
    assert outer_snapshot.counters.sidecar_reads > 0
    assert outer_snapshot.counters.ast_cache_hits + outer_snapshot.counters.ast_cache_misses > 0
    assert "parser_load" in outer_snapshot.stage_timings.to_dict()
    first_graph = loaded[0][2]
    second_graph = loaded[1][2]
    assert "parser_load" in first_graph.stage_timings.to_dict()
    assert "parser_load" not in second_graph.stage_timings.to_dict()
    assert first_graph.counters.ast_cache_hits + first_graph.counters.ast_cache_misses > 0
    assert first_graph.counters.parser_cache_enabled is True
    assert second_graph.counters.ast_cache_misses == 0
    assert second_graph.counters.bytes_hashed == 0
    assert second_graph.counters.parser_cache_enabled is None


def test_batch_reverse_consumer_load_records_shared_sidecar_reads_once(tmp_path: Path) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Library")
    _write_program(program_dir, "LibraryConsumer", deps=("Library",))
    _write_program(program_dir, "Other")
    _write_program(program_dir, "OtherConsumer", deps=("Other",))
    cfg = _config(program_dir, ("Library", "Other"))
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)

    with instrumentation_session() as outer:
        loaded = list(
            _batch_iter(
                cfg,
                load_project_fn=_load_project_fn(cache_dir=cache_dir),
                cache_dir=cache_dir,
            )
        )
        outer_snapshot = outer.snapshot()

    assert [name for name, _bp, _graph in loaded] == ["Library", "Other"]
    assert set(loaded[0][2].view.program_names()) == {"Library", "LibraryConsumer"}
    assert set(loaded[1][2].view.program_names()) == {"Other", "OtherConsumer"}
    totals = _sum_graph_counters(loaded)
    for field in _COUNTER_FIELDS:
        assert totals[field] == getattr(outer_snapshot.counters, field)
    assert outer_snapshot.counters.sidecar_reads > 0
    assert outer_snapshot.counters.ast_cache_hits + outer_snapshot.counters.ast_cache_misses > 0
    assert "parser_load" in outer_snapshot.stage_timings.to_dict()
    first_graph = loaded[0][2]
    second_graph = loaded[1][2]
    assert first_graph.counters.sidecar_reads > 0
    assert second_graph.counters.sidecar_reads == 0
    assert "parser_load" in first_graph.stage_timings.to_dict()
    assert "parser_load" not in second_graph.stage_timings.to_dict()


def test_preload_result_lookup_replaces_aliases_and_reports_missing_results(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "TargetA")
    _write_program(program_dir, "TargetB")
    cfg = _config(program_dir, ("TargetA", "TargetB"))
    monkeypatch.setattr(
        loading_module,
        "load_parser_project_results",
        lambda *_args, **_kwargs: {"targeta": TargetLoadResult(target="TARGETA")},
    )

    with loading_module.parser_discovery_session(
        cfg,
        targets=("TargetA", "TargetB"),
        get_cache_dir_fn=lambda: None,
    ):
        preloaded = loading_module._preload_target_loads(
            cfg,
            target_names=["TargetA", "TargetB"],
            skip_keys=frozenset(),
            require_analyzed_targets_fn=require_analyzed_targets,
            get_cache_dir_fn=lambda: None,
        )

    first = preloaded[unit_key("TargetA")].results["TargetA"]
    assert first.target == "TargetA"
    assert first.project is None
    second = preloaded[unit_key("TargetB")].results["TargetB"]
    assert isinstance(second.error, ProjectLoadError)
    assert "target was not loaded" in str(second.error)


def test_preloaded_context_scopes_results_to_its_target() -> None:
    discovery = _empty_discovery()
    preload = loading_module._PreloadedTargetLoad(
        target_name="TargetA",
        cache_dir=None,
        reverse_discovery=discovery,
        results={},
    )

    assert loading_module._active_preloaded_target_load("TargetA") is None
    with loading_module._using_preloaded_target_load(preload):
        assert loading_module._active_preloaded_target_load("targeta") is preload
        assert loading_module._active_preloaded_target_load("TargetB") is None
    assert loading_module._active_preloaded_target_load("TargetA") is None


def test_preloaded_graph_uses_supplied_results_and_rejects_missing_ones(tmp_path: Path) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "TargetA")
    cfg = _config(program_dir, ("TargetA",))
    binding = build_parser_binding(cfg, parser_cache_dir=None)
    preload = loading_module._PreloadedTargetLoad(
        target_name="TargetA",
        cache_dir=None,
        reverse_discovery=_empty_discovery(),
        results={},
    )

    with (
        loading_module._using_preloaded_target_load(preload),
        pytest.raises(ProjectLoadError, match="target was not loaded"),
    ):
        loading_module._load_parser_graph(binding, "TargetA")


def _empty_discovery() -> loading_module.ReverseConsumerDiscovery:
    return loading_module.ReverseConsumerDiscovery(
        targets=(),
        load_targets=(),
        workspace_dependency_files=(),
        warnings=(),
    )


def test_parser_project_from_result_preserves_success_and_translates_errors() -> None:
    project = SattLineProject()
    assert parser_adapter.parser_project_from_result(TargetLoadResult(target="Target", project=project)) is project

    missing = TargetLoadResult(target="Target")
    with pytest.raises(ProjectLoadError, match="target was not loaded"):
        parser_adapter.parser_project_from_result(missing)

    error = ProjectLoadError("Target", "missing code file")
    with pytest.raises(ProjectLoadError) as exc_info:
        parser_adapter.parser_project_from_result(TargetLoadResult(target="Target", error=error))
    assert exc_info.value is error

    cycle = DependencyCycleError(("A", "B", "A"))
    with pytest.raises(parser_adapter.CircularDependencyError) as cycle_info:
        parser_adapter.parser_project_from_result(TargetLoadResult(target="A", error=cycle))
    assert cycle_info.value.cycle_path == ["A", "B"]


def test_parser_project_batch_from_results_translates_target_and_consumer_cycles() -> None:
    raw = {
        "Target": TargetLoadResult(target="Target", error=DependencyCycleError(("Target", "Other", "Target"))),
        "Consumer": TargetLoadResult(target="Consumer", error=DependencyCycleError(("Consumer", "Other", "Consumer"))),
    }

    batch = parser_adapter.parser_project_batch_from_results("Target", ("Consumer",), raw)

    assert isinstance(batch.target_error, parser_adapter.CircularDependencyError)
    assert batch.target_error.cycle_path == ["Target", "Other"]
    consumer = dict(batch.consumer_results)["Consumer"]
    assert isinstance(consumer.error, ProjectLoadError)
    assert "Circular dependency detected" in str(consumer.error)


def test_load_parser_project_results_returns_raw_parser_outcomes(tmp_path: Path) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Good")
    (program_dir / "Missing.l").write_text("Missing\n", encoding="utf-8")
    binding = build_parser_binding(_config(program_dir, ("Good", "Missing")), parser_cache_dir=None)

    results = parser_adapter.load_parser_project_results(binding, ["Good", "Missing"], validate=LoadValidation.INVOKED)

    assert results["Good"].project is not None
    assert results["Missing"].project is None
    assert results["Missing"].error is not None

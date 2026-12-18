# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false

"""Warm-run behaviour of the checks pipeline.

One project holds two unchanged, analysable targets. A cold run fills both
caches; a warm run must report an unchanged target without loading or converting
its graph, while a target whose source or analyzer settings changed must fall
back to the full path and produce the same result a cold run would.
"""

from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.models.ast_model import BasePicture, ModuleHeader, ModuleTypeDef, ModuleTypeInstance
from sattline_parser.project import LoadValidation

from sattlint.analyzers.framework import Issue
from sattlint.analyzers.registry import get_registry_analyzer_spec
from sattlint.analyzers.shared.instance_paths import scoped_analysis_basepicture
from sattlint.application import checks as checks_application
from sattlint.application import checks_execution
from sattlint.cache import (
    AnalysisReportCache,
    compute_analysis_report_cache_key,
    compute_cache_key,
    get_cache_dir,
)
from sattlint.cache import classes as cache_classes
from sattlint.config import DEFAULT_CONFIG
from sattlint.config._narrow import is_str_keyed_dict
from sattlint.config.types import ConfigDict
from sattlint.project import loading as project_loading_module
from sattlint.project.parser_adapter import ParserProjectBinding
from sattlint.project.support import cache_key_for_target
from sattlint.reporting.variables_report import VariablesReport
from sattlint.runs import RunRecord, load_run

_TARGET_NAMES = ("TargetA", "TargetB")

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

ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Acc = {value};
ENDDEF (*BasePicture*);
"""

#: A unit that declares a module type and invokes it in the same file. The
#: variables report names the module type by its synthetic definition path
#: until the target's module tree resolves it to the invoking submodule.
_MODULE_SOURCE = """
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Worker = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      Input: integer;
   LOCALVARIABLES
      Output: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Work COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Output = Input;
   ENDDEF (*Worker*);

SUBMODULES
   Worker1 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : Worker (
      Input => 1);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""


@pytest.fixture
def cache_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for variable, leaf in (
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"),
    ):
        directory = tmp_path / leaf
        directory.mkdir()
        monkeypatch.setenv(variable, str(directory))
    return tmp_path


@pytest.fixture
def project(cache_env: Path) -> tuple[ConfigDict, Path]:
    root = cache_env / "project"
    libs = root / "libs"
    libs.mkdir(parents=True)
    for name in ("programs", "icf"):
        (root / name).mkdir()
    for target_name in _TARGET_NAMES:
        _write_target(libs, target_name, value=42)

    cfg = deepcopy(DEFAULT_CONFIG)
    cfg.update(
        {
            "program_dir": str(root / "programs"),
            "ABB_lib_dir": str(libs),
            "icf_dir": str(root / "icf"),
            "other_lib_dirs": [],
            "mode": "draft",
            "debug": False,
            "analyzed_programs_and_libraries": list(_TARGET_NAMES),
            "analyzers": ["variables"],
        }
    )
    return cast(ConfigDict, cfg), libs


def _write_target(libs: Path, target_name: str, *, value: int) -> None:
    (libs / f"{target_name}.s").write_text(
        _SOURCE.format(name=target_name, value=value),
        encoding="utf-8",
        newline="\n",
    )


def _run(cfg: ConfigDict, *, keys: Sequence[str] = ("variables",), use_cache: bool = True):
    return checks_application.collect_run_checks_result(
        cfg,
        list(keys),
        use_cache=use_cache,
        persist_run=False,
        self_check_fn=lambda _cfg: True,
        emit_output=None,
    )


def _persisted_run(
    cfg: ConfigDict,
    *,
    build_module_tree: bool = False,
) -> checks_application.ChecksRunResult:
    return checks_application.collect_run_checks_result(
        cfg,
        ["variables"],
        use_cache=True,
        persist_run=True,
        build_module_tree=build_module_tree,
        self_check_fn=lambda _cfg: True,
        emit_output=None,
    )


def _snapshot(result: checks_application.ChecksRunResult) -> dict[str, object]:
    """Every field a run exposes for a non-pseudo target, findings included."""
    return {
        target.target_name: {
            "is_library": target.is_library,
            "analyzers": tuple(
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
        }
        for target in result.targets
        if not target.is_pseudo
    }


@pytest.fixture
def load_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record which targets still went through a parser load."""
    loaded: list[str] = []
    real_load = project_loading_module._load_parser_graph

    def spy(
        binding: ParserProjectBinding,
        target_name: str,
        *,
        lib_names: dict[str, str],
        validate: LoadValidation = LoadValidation.INVOKED,
        index_program_view: bool = True,
        extra_roots: Sequence[str] = (),
    ) -> project_loading_module.ProjectGraph:
        loaded.append(target_name)
        return real_load(
            binding,
            target_name,
            lib_names=lib_names,
            validate=validate,
            index_program_view=index_program_view,
            extra_roots=extra_roots,
        )

    monkeypatch.setattr(project_loading_module, "_load_parser_graph", spy)
    return loaded


@pytest.fixture
def graph_restore_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every restore of a cached project graph.

    A warm run that only reads reports must not restore a graph at all, which is
    the cost the short cut avoids even when the sources parse from cache.
    """
    restored: list[str] = []
    real_restore = cache_classes.ASTCache.load_validated

    def spy(self: cache_classes.ASTCache, key: str) -> object | None:
        restored.append(key)
        return real_restore(self, key)

    monkeypatch.setattr(cache_classes.ASTCache, "load_validated", spy)
    return restored


@pytest.fixture
def execute_spy(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record which targets were analysed from a loaded graph."""
    executed: list[str] = []
    real_execute = checks_execution.execute_target

    def spy(
        target_name: str,
        project_bp: BasePicture,
        graph: project_loading_module.ProjectGraph,
        *,
        execution: checks_execution.TargetExecution,
        load_duration_ms: float | None = None,
    ) -> checks_execution.TargetRunOutcome:
        executed.append(target_name)
        return real_execute(
            target_name,
            project_bp,
            graph,
            execution=execution,
            load_duration_ms=load_duration_ms,
        )

    monkeypatch.setattr(checks_execution, "execute_target", spy)
    return executed


def test_warm_run_reports_unchanged_targets_without_loading_their_graphs(
    project: tuple[ConfigDict, Path],
    load_spy: list[str],
) -> None:
    cfg, _libs = project
    cold = _run(cfg)
    load_spy.clear()

    warm = _run(cfg)

    assert load_spy == []
    assert _snapshot(warm) == _snapshot(cold)
    assert len(_snapshot(warm)) == len(_TARGET_NAMES)


def test_changed_target_falls_back_while_unchanged_target_stays_cached(
    project: tuple[ConfigDict, Path],
    load_spy: list[str],
    execute_spy: list[str],
) -> None:
    cfg, libs = project
    cold = _run(cfg)

    # The first warm run proves the fast path covers both targets.
    load_spy.clear()
    execute_spy.clear()
    unchanged = _run(cfg)
    assert load_spy == []
    assert execute_spy == []
    assert _snapshot(unchanged) == _snapshot(cold)

    _write_target(libs, "TargetB", value=43)
    load_spy.clear()
    execute_spy.clear()
    warm = _run(cfg)

    assert load_spy == ["TargetB"]
    assert execute_spy == ["TargetB"]
    cold_snapshot = _snapshot(cold)
    warm_snapshot = _snapshot(warm)
    assert warm_snapshot["TargetA"] == cold_snapshot["TargetA"]
    assert warm_snapshot["TargetB"] != cold_snapshot["TargetB"]

    # A run that cannot consult the report cache is the ground truth for the
    # changed project, and the warm run must agree with it exactly.
    cold_after_change = _run(cfg, use_cache=False)
    assert _snapshot(warm) == _snapshot(cold_after_change)


def test_changed_analyzer_setting_cannot_reuse_a_stale_report(
    project: tuple[ConfigDict, Path],
    execute_spy: list[str],
) -> None:
    cfg, _libs = project
    default_run = _run(cfg, keys=("module-layout",))
    assert all(analyzer.issue_count == 0 for target in default_run.targets for analyzer in target.analyzers)

    changed_cfg = ConfigDict(**deepcopy(cfg))
    changed_cfg["analysis"]["module_grid"] = 0.3
    execute_spy.clear()
    changed_run = _run(changed_cfg, keys=("module-layout",))

    assert execute_spy == list(_TARGET_NAMES)
    findings = [
        finding for target in changed_run.targets for analyzer in target.analyzers for finding in analyzer.findings
    ]
    assert {finding.kind for finding in findings} == {"module_layout.size_off_grid"}


def test_missing_report_for_one_analyzer_keeps_the_full_path(
    project: tuple[ConfigDict, Path],
    execute_spy: list[str],
) -> None:
    cfg, _libs = project
    _run(cfg, keys=("variables",))

    execute_spy.clear()
    extended = _run(cfg, keys=("variables", "module-layout"))

    # The new analyzer has no entry, so neither target can be proven and both
    # are analysed from their graphs as before.
    assert execute_spy == list(_TARGET_NAMES)
    assert set(_snapshot(extended)) == set(_TARGET_NAMES)


def _module_project(root: Path) -> ConfigDict:
    libs = root / "libs"
    libs.mkdir(parents=True)
    for name in ("programs", "icf"):
        (root / name).mkdir()
    (libs / "TargetA.s").write_text(
        _MODULE_SOURCE.format(name="TargetA"),
        encoding="utf-8",
        newline="\n",
    )
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg.update(
        {
            "program_dir": str(root / "programs"),
            "ABB_lib_dir": str(libs),
            "icf_dir": str(root / "icf"),
            "other_lib_dirs": [],
            "mode": "draft",
            "debug": False,
            "analyzed_programs_and_libraries": ["TargetA"],
            "analyzers": ["variables", "moduletype-usage"],
        }
    )
    return cast(ConfigDict, cfg)


def test_definition_path_reports_are_reproduced_without_the_module_tree(
    cache_env: Path,
    load_spy: list[str],
    execute_spy: list[str],
) -> None:
    cfg = _module_project(cache_env / "module-project")

    cold = _run(cfg, keys=("variables", "moduletype-usage"))
    cold_paths = [
        finding.module_path for target in cold.targets for analyzer in target.analyzers for finding in analyzer.findings
    ]
    # The stored report keeps the resolved invocation, not the synthetic path.
    assert ("BasePicture", "Worker1") in cold_paths

    load_spy.clear()
    execute_spy.clear()
    warm = _run(cfg, keys=("variables", "moduletype-usage"))

    assert load_spy == []
    assert execute_spy == []
    assert _snapshot(warm) == _snapshot(cold)
    assert all(
        not any(isinstance(segment, str) and segment.startswith("TypeDef:") for segment in finding.module_path)
        for target in warm.targets
        for analyzer in target.analyzers
        for finding in analyzer.findings
    )


def test_persisted_warm_run_reuses_the_cached_module_tree_for_an_explicit_tree(
    project: tuple[ConfigDict, Path],
    load_spy: list[str],
    execute_spy: list[str],
    graph_restore_spy: list[str],
) -> None:
    cfg, _libs = project
    cold = _persisted_run(cfg, build_module_tree=True)
    cold_trees = {target.target_name: target.module for target in cold.targets if not target.is_pseudo}
    assert all(tree is not None for tree in cold_trees.values())

    load_spy.clear()
    execute_spy.clear()
    graph_restore_spy.clear()
    warm = _persisted_run(cfg, build_module_tree=True)

    # A live API caller that explicitly wants the module tree gets it cached
    # beside the reports that share its file snapshot.
    assert load_spy == []
    assert execute_spy == []
    assert graph_restore_spy == []
    assert {target.target_name: target.module for target in warm.targets if not target.is_pseudo} == cold_trees
    assert _snapshot(warm) == _snapshot(cold)


def test_persisted_warm_run_without_a_cached_tree_takes_the_warm_path(
    project: tuple[ConfigDict, Path],
    load_spy: list[str],
    execute_spy: list[str],
    graph_restore_spy: list[str],
) -> None:
    cfg, _libs = project
    # A run that is not stored builds no presentation entry for the record to
    # reuse. A stored run no longer consumes a live module tree, so it still
    # takes the warm path instead of loading every graph.
    _run(cfg)

    load_spy.clear()
    execute_spy.clear()
    graph_restore_spy.clear()
    result = _persisted_run(cfg)

    assert load_spy == []
    assert execute_spy == []
    assert graph_restore_spy == []
    assert all(target.module is None for target in result.targets if not target.is_pseudo)


def test_an_explicit_module_tree_request_without_a_cached_tree_keeps_the_full_path(
    project: tuple[ConfigDict, Path],
    load_spy: list[str],
    execute_spy: list[str],
    graph_restore_spy: list[str],
) -> None:
    cfg, _libs = project
    _run(cfg)

    load_spy.clear()
    execute_spy.clear()
    graph_restore_spy.clear()
    result = _persisted_run(cfg, build_module_tree=True)

    assert load_spy == []
    assert execute_spy == list(_TARGET_NAMES)
    assert graph_restore_spy != []
    assert all(target.module is not None for target in result.targets if not target.is_pseudo)


def test_a_changed_source_rebuilds_the_cached_tree_for_a_stored_run(
    project: tuple[ConfigDict, Path],
    load_spy: list[str],
    execute_spy: list[str],
    graph_restore_spy: list[str],
) -> None:
    cfg, libs = project
    cold = _persisted_run(cfg, build_module_tree=True)
    cold_trees = {target.target_name: target.module for target in cold.targets if not target.is_pseudo}

    _write_target(libs, "TargetB", value=43)
    load_spy.clear()
    execute_spy.clear()
    graph_restore_spy.clear()
    warm = _persisted_run(cfg, build_module_tree=True)

    # Only the edited target needs its graph; the other target's cached tree
    # stays usable because its files did not move.
    assert load_spy == ["TargetB"]
    assert execute_spy == ["TargetB"]
    assert graph_restore_spy != []
    warm_trees = {target.target_name: target.module for target in warm.targets if not target.is_pseudo}
    assert warm_trees["TargetA"] == cold_trees["TargetA"]
    assert _snapshot(warm)["TargetB"] != _snapshot(cold)["TargetB"]

    # A refreshed run rebuilds every tree from the sources, which is the ground
    # truth for what the edited target's recorded tree must be.
    rebuilt = checks_application.collect_run_checks_result(
        cfg,
        ["variables"],
        use_cache=True,
        refresh_ast=True,
        persist_run=True,
        build_module_tree=True,
        self_check_fn=lambda _cfg: True,
        emit_output=None,
    )
    rebuilt_trees = {target.target_name: target.module for target in rebuilt.targets if not target.is_pseudo}
    assert warm_trees == rebuilt_trees


def _stored_shape(record: RunRecord) -> object:
    """A stored record without the wall-clock fields that vary between runs."""
    return (
        record.selected_analyzers,
        tuple(
            (
                target.target_name,
                target.is_library,
                target.module,
                target.stage_timings_ms,
                target.graphics_timings_ms,
                tuple(
                    (
                        analyzer.key,
                        analyzer.name,
                        analyzer.status,
                        analyzer.summary,
                        analyzer.report_kind,
                        analyzer.issue_count,
                        analyzer.findings,
                        analyzer.skip_reason,
                    )
                    for analyzer in target.analyzers
                ),
            )
            for target in record.targets
        ),
    )


def test_a_cached_module_tree_stores_the_same_record_the_full_path_stores(
    project: tuple[ConfigDict, Path],
    execute_spy: list[str],
) -> None:
    cfg, _libs = project
    _run(cfg)

    # Nothing cached the tree yet, so this run takes the full path and stores it.
    execute_spy.clear()
    full_run_id = _persisted_run(cfg, build_module_tree=True).run_id
    assert execute_spy == list(_TARGET_NAMES)

    # The tree is now cached, so the same project is reported from the cache.
    execute_spy.clear()
    cached_run_id = _persisted_run(cfg, build_module_tree=True).run_id
    assert execute_spy == []

    assert full_run_id is not None and cached_run_id is not None
    full_record = load_run(full_run_id)
    cached_record = load_run(cached_run_id)
    assert full_record is not None and cached_record is not None
    assert _stored_shape(cached_record) == _stored_shape(full_record)


def test_refresh_request_keeps_the_full_path(
    project: tuple[ConfigDict, Path],
    load_spy: list[str],
    execute_spy: list[str],
) -> None:
    cfg, _libs = project
    _run(cfg)

    load_spy.clear()
    execute_spy.clear()
    refreshed = checks_application.collect_run_checks_result(
        cfg,
        ["variables"],
        use_cache=True,
        refresh_ast=True,
        persist_run=False,
        self_check_fn=lambda _cfg: True,
        emit_output=None,
    )

    assert load_spy == list(_TARGET_NAMES)
    assert execute_spy == list(_TARGET_NAMES)
    assert set(_snapshot(refreshed)) == set(_TARGET_NAMES)


def test_an_older_saved_report_is_rebuilt_once_and_then_reused(
    cache_env: Path,
    load_spy: list[str],
    execute_spy: list[str],
) -> None:
    cfg = _module_project(cache_env / "legacy-project")
    cold = _run(cfg, keys=("variables", "moduletype-usage"))

    # An entry written by a build that stored the synthetic definition path
    # cannot be reproduced without the module tree.
    report_cache = AnalysisReportCache(get_cache_dir())
    project_key = cache_key_for_target(
        cfg,
        "TargetA",
        compute_cache_key_fn=compute_cache_key,
    )
    cache_key = compute_analysis_report_cache_key(
        project_key,
        "variables",
        analyzer_version=get_registry_analyzer_spec("variables").version,
        analysis_settings=cfg.get("analysis"),
    )
    payload = report_cache.load(cache_key)
    assert is_str_keyed_dict(payload)
    cached_report = payload["report"]
    assert isinstance(cached_report, VariablesReport)
    cached_report.issues = [
        replace(issue, module_path=["BasePicture", "TypeDef:Worker"]) for issue in cached_report.issues
    ]
    files = payload["files"]
    assert is_str_keyed_dict(files)
    report_cache.save(cache_key, report=cached_report, files=[Path(str(path)) for path in files])

    execute_spy.clear()
    rebuilt = _run(cfg, keys=("variables", "moduletype-usage"))

    # The unusable entry is dropped and the target rebuilt, with the same result.
    assert execute_spy == ["TargetA"]
    assert _snapshot(rebuilt) == _snapshot(cold)

    load_spy.clear()
    execute_spy.clear()
    reused = _run(cfg, keys=("variables", "moduletype-usage"))

    # The rebuild stored the presented form, so the next warm run is cached.
    assert load_spy == []
    assert execute_spy == []
    assert _snapshot(reused) == _snapshot(cold)


def test_a_presented_report_with_an_unresolvable_typedef_is_reused(
    cache_env: Path,
    load_spy: list[str],
    execute_spy: list[str],
) -> None:
    cfg = _module_project(cache_env / "presented-project")
    _run(cfg, keys=("variables", "moduletype-usage"))

    report_cache = AnalysisReportCache(get_cache_dir())
    project_key = cache_key_for_target(cfg, "TargetA", compute_cache_key_fn=compute_cache_key)
    cache_key = compute_analysis_report_cache_key(
        project_key,
        "variables",
        analyzer_version=get_registry_analyzer_spec("variables").version,
        analysis_settings=cfg.get("analysis"),
    )
    payload = report_cache.load(cache_key)
    assert is_str_keyed_dict(payload)
    cached_report = payload["report"]
    assert isinstance(cached_report, VariablesReport)
    cached_report.issues = [
        replace(issue, module_path=["BasePicture", "TypeDef:Worker"]) for issue in cached_report.issues
    ]
    files = payload["files"]
    assert is_str_keyed_dict(files)
    report_cache.save(
        cache_key,
        report=cached_report,
        files=[Path(str(path)) for path in files],
        presented=True,
    )

    load_spy.clear()
    execute_spy.clear()
    _run(cfg, keys=("variables", "moduletype-usage"))

    assert load_spy == []
    assert execute_spy == []


def test_an_ambiguous_stem_keeps_the_same_library_flag(
    project: tuple[ConfigDict, Path],
) -> None:
    cfg, _libs = project
    programs = Path(cfg["program_dir"])
    (programs / "TargetA.s").write_text(
        _SOURCE.format(name="TargetA", value=44),
        encoding="utf-8",
        newline="\n",
    )

    cold = _run(cfg)
    warm = _run(cfg)

    cold_flags = {target.target_name: target.is_library for target in cold.targets if not target.is_pseudo}
    warm_flags = {target.target_name: target.is_library for target in warm.targets if not target.is_pseudo}
    assert warm_flags == cold_flags


class _RecordingReportCache:
    """Minimal report cache that keeps the last saved report."""

    def __init__(self) -> None:
        self.report: SimpleNamespace | None = None

    def load(self, key: str) -> object | None:
        del key
        return None

    def validate(self, payload: object, *, fast: bool = False) -> bool:
        del payload, fast
        return True

    def save(
        self,
        key: str,
        *,
        report: SimpleNamespace,
        files: Sequence[Path],
        presented: bool = False,
        snapshot: object | None = None,
    ) -> bool:
        del key, files, presented, snapshot
        self.report = report
        return True


def _module_header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def test_the_presented_cache_stores_the_scoped_instance_path() -> None:
    worker = ModuleTypeDef(
        name="Worker",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
        origin_lib="RootLib",
    )
    bp = BasePicture(
        header=_module_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        moduletype_defs=[worker],
        submodules=[
            ModuleTypeInstance(
                header=_module_header("WorkerInst"),
                moduletype_name="Worker",
                parametermappings=[],
            )
        ],
    )
    report = SimpleNamespace(
        issues=[Issue(kind="unused", message="m", module_path=["Root", "TypeDef:Worker"])],
        hits=[],
    )
    inner = _RecordingReportCache()
    adapter = checks_execution._PresentedReportCache(
        cast(AnalysisReportCache, inner),
        scoped_analysis_basepicture(bp),
    )

    assert adapter.save("key", report=report, files=(), presented=True) is True

    stored = inner.report
    assert stored is not None
    assert stored.issues[0].module_path == ["Root", "WorkerInst"]


def test_a_report_needing_a_rewrite_is_detected_in_any_case() -> None:
    report = SimpleNamespace(
        issues=[Issue(kind="unused", message="m", module_path=["ROOT", "TYPEDEF:WORKER"])],
        hits=[],
    )

    assert checks_execution._report_needs_instance_path_rewrite(report) is True

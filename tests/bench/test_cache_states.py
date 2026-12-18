# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false
"""Cache-state transitions have exact parse, cache, and executor contracts."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path

import pytest
from sattline_parser.project import LoadValidation

from bench.generate_project import generate_project
from sattlint import cache as cache_module
from sattlint.application import checks as checks_application
from sattlint.application import checks_execution
from sattlint.cache.classes import AnalysisReportCache, ASTCache
from sattlint.config.types import ConfigDict
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture
from sattlint.project import loading as project_loading_module
from sattlint.project.io import load_project as load_project_file
from sattlint.project.parser_adapter import ParserProjectBinding


class _Spies:
    def __init__(self) -> None:
        self.parser_calls: list[str] = []
        self.ast_loads: list[str] = []
        self.ast_saves: list[str] = []
        self.report_loads: list[str] = []
        self.executed: list[str] = []

    def clear(self) -> None:
        self.parser_calls.clear()
        self.ast_loads.clear()
        self.ast_saves.clear()
        self.report_loads.clear()
        self.executed.clear()


@pytest.fixture
def spies(monkeypatch: pytest.MonkeyPatch) -> _Spies:
    recorded = _Spies()
    real_parser_load = project_loading_module._load_parser_graph
    real_ast_load = ASTCache.load_validated
    real_ast_save = ASTCache.save
    real_report_load = AnalysisReportCache.load
    real_execute = checks_execution.execute_target

    def parser_load(
        binding: ParserProjectBinding,
        target_name: str,
        *,
        lib_names: dict[str, str],
        validate: LoadValidation = LoadValidation.INVOKED,
        index_program_view: bool = True,
        extra_roots: Sequence[str] = (),
    ) -> ProjectGraph:
        recorded.parser_calls.append(target_name)
        return real_parser_load(
            binding,
            target_name,
            lib_names=lib_names,
            validate=validate,
            index_program_view=index_program_view,
            extra_roots=extra_roots,
        )

    def ast_load(self: ASTCache, key: str) -> object | None:
        recorded.ast_loads.append(key)
        return real_ast_load(self, key)

    def ast_save(
        self: ASTCache,
        key: str,
        *,
        project: object,
        files: Iterable[Path],
        snapshot: cache_module.CacheManifest | None = None,
        reject_if_modified_since: int | None = None,
    ) -> None:
        recorded.ast_saves.append(key)
        real_ast_save(
            self,
            key,
            project=project,
            files=files,
            snapshot=snapshot,
            reject_if_modified_since=reject_if_modified_since,
        )

    def report_load(self: AnalysisReportCache, key: str) -> object | None:
        recorded.report_loads.append(key)
        return real_report_load(self, key)

    def execute_target(
        target_name: str,
        project_bp: BasePicture,
        graph: ProjectGraph,
        *,
        execution: checks_execution.TargetExecution,
        load_duration_ms: float | None = None,
    ) -> checks_execution.TargetRunOutcome:
        recorded.executed.append(target_name)
        return real_execute(
            target_name,
            project_bp,
            graph,
            execution=execution,
            load_duration_ms=load_duration_ms,
        )

    monkeypatch.setattr(project_loading_module, "_load_parser_graph", parser_load)
    monkeypatch.setattr(ASTCache, "load_validated", ast_load)
    monkeypatch.setattr(ASTCache, "save", ast_save)
    monkeypatch.setattr(AnalysisReportCache, "load", report_load)
    monkeypatch.setattr(checks_execution, "execute_target", execute_target)
    return recorded


def _config(project_file: Path) -> ConfigDict:
    project = load_project_file(project_file)
    return project.to_default_merged_config_dict()


def _run(
    cfg: ConfigDict,
    *,
    use_cache: bool = True,
    refresh_ast: bool = False,
    persist_run: bool = False,
    build_module_tree: bool = False,
) -> checks_application.ChecksRunResult:
    return checks_application.collect_run_checks_result(
        cfg,
        ["variables"],
        use_cache=use_cache,
        refresh_ast=refresh_ast,
        persist_run=persist_run,
        build_module_tree=build_module_tree,
        self_check_fn=lambda _cfg: True,
        emit_output=None,
    )


def _snapshot(result: checks_application.ChecksRunResult) -> dict[str, object]:
    return {
        target.target_name: {
            "is_library": target.is_library,
            "module": target.module,
            "analyzers": tuple(
                (
                    analyzer.key,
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


def test_each_cache_state_takes_its_expected_path(
    tmp_path: Path,
    spies: _Spies,
) -> None:
    generated = generate_project(tmp_path / "project", units=2, lines_per_unit=40)
    cfg = _config(generated.project_file)

    cold = _run(cfg)
    cold_snapshot = _snapshot(cold)
    assert set(spies.parser_calls) == {"BenchUnit000", "BenchUnit001"}
    assert len(spies.parser_calls) == 2
    assert len(spies.ast_loads) == 2
    assert len(spies.ast_saves) == 2
    assert set(spies.executed) == {"BenchUnit000", "BenchUnit001"}
    assert len(spies.executed) == 2

    spies.clear()
    warm = _run(cfg)
    assert _snapshot(warm) == cold_snapshot
    assert spies.parser_calls == []
    assert spies.ast_loads == []
    assert spies.ast_saves == []
    assert spies.executed == []
    assert len(spies.report_loads) >= 2

    spies.clear()
    graph_warm = _run(cfg, use_cache=False)
    assert _snapshot(graph_warm) == cold_snapshot
    assert spies.parser_calls == []
    assert len(spies.ast_loads) == 2
    assert spies.ast_saves == []
    assert len(spies.executed) == 2

    spies.clear()
    refreshed = _run(cfg, use_cache=False, refresh_ast=True)
    assert _snapshot(refreshed) == cold_snapshot
    assert len(spies.parser_calls) == 2
    assert spies.ast_loads == []
    assert len(spies.ast_saves) == 2
    assert len(spies.executed) == 2


def test_persisted_warm_run_reuses_reports_and_module_tree(
    tmp_path: Path,
    spies: _Spies,
) -> None:
    generated = generate_project(tmp_path / "project", units=2, lines_per_unit=40)
    cfg = _config(generated.project_file)

    first = _run(cfg, persist_run=True, build_module_tree=True)
    first_snapshot = _snapshot(first)
    first_trees = {target.target_name: target.module for target in first.targets if not target.is_pseudo}
    assert all(tree is not None for tree in first_trees.values())
    assert len(spies.parser_calls) == 2
    assert len(spies.ast_saves) == 2
    assert len(spies.executed) == 2

    spies.clear()
    warm = _run(cfg, persist_run=True, build_module_tree=True)
    assert _snapshot(warm) == first_snapshot
    assert {target.target_name: target.module for target in warm.targets if not target.is_pseudo} == first_trees
    assert spies.parser_calls == []
    assert spies.ast_loads == []
    assert spies.ast_saves == []
    assert spies.executed == []
    assert len(spies.report_loads) >= 2

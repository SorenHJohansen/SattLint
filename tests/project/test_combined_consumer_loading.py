# pyright: reportPrivateUsage=false
"""Combined target and reverse-consumer loading in one shared parser pass."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from sattlint.cache import compute_cache_key
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.string_capacities import StringCapacities
from sattlint.config.types import ConfigDict
from sattlint.models.project_graph import GraphicsAttachments, ProjectGraph
from sattlint.parser_api import (
    BasePicture,
    CompanionIndex,
    DataType,
    GraphicsModel,
    LoadValidation,
    ModuleTypeDef,
    ProjectLoadError,
    SattLineProject,
)
from sattlint.project import loading as loading_module
from sattlint.project import loading_support as loading_support_module
from sattlint.project import parser_adapter
from sattlint.project.loader_config import build_parser_binding
from sattlint.project.parser_adapter import (
    ParserProjectBatch,
    ParserProjectBinding,
    attach_parser_project,
    build_project_analysis,
    load_parser_project,
)
from sattlint.project.support import cache_key_for_target, require_analyzed_targets
from sattlint.utils.casefolding import unit_key
from tests.helpers.parser_project_graph import project_graph_with_sources

_PROGRAM = """"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"

BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   Acc: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      {statement}
ENDDEF (*BasePicture*);
"""


def _write_program(
    program_dir: Path,
    name: str,
    *,
    statement: str = "Acc = 1;",
    deps: Sequence[str] = (),
) -> Path:
    program_dir.mkdir(parents=True, exist_ok=True)
    path = program_dir / f"{name}.s"
    path.write_text(_PROGRAM.format(name=name, statement=statement), encoding="utf-8", newline="\n")
    if deps:
        (program_dir / f"{name}.l").write_text("\n".join(deps) + "\n", encoding="utf-8", newline="\n")
    return path


def _config(program_dir: Path, *, target: str = "Selected") -> ConfigDict:
    cfg = ConfigDict(**DEFAULT_CONFIG)
    cfg["program_dir"] = str(program_dir)
    cfg["ABB_lib_dir"] = ""
    cfg["other_lib_dirs"] = []
    cfg["icf_dir"] = ""
    cfg["mode"] = "draft"
    cfg["debug"] = False
    cfg["analyzed_programs_and_libraries"] = [target]
    return cfg


def _load(
    cfg: ConfigDict,
    target: str = "Selected",
    *,
    cache_dir: Path | None = None,
) -> tuple[BasePicture, ProjectGraph]:
    return loading_module.load_project(
        cfg,
        target,
        collect_stage_timings=False,
        require_analyzed_targets_fn=require_analyzed_targets,
        cache_key_for_target_fn=lambda key_cfg, name: cache_key_for_target(
            key_cfg,
            name,
            compute_cache_key_fn=compute_cache_key,
        ),
        target_load_error_factory=None,
        get_cache_dir_fn=lambda: cache_dir,
    )


def _two_pass_baseline(
    cfg: ConfigDict,
    target: str,
    consumer_names: Sequence[str],
) -> tuple[ProjectGraph, ParserProjectBinding]:
    binding = build_parser_binding(cfg, parser_cache_dir=None)
    graph = ProjectGraph()
    target_project = load_parser_project(binding, [target])
    build_project_analysis(target_project, graph, binding=binding, root_names=[target])
    attach_parser_project(graph, target_project)
    for consumer in consumer_names:
        consumer_project = load_parser_project(binding, [consumer])
        build_project_analysis(consumer_project, graph, binding=binding, root_names=[consumer])
        attach_parser_project(graph, consumer_project)
    return graph, binding


def _definition_keys(definitions: Sequence[ModuleTypeDef | DataType]) -> tuple[tuple[str, str, str], ...]:
    return tuple(
        sorted(
            (
                unit_key(getattr(item, "origin_lib", None) or ""),
                unit_key(getattr(item, "name", "")),
                unit_key(getattr(item, "origin_file", None) or ""),
            )
            for item in definitions
        )
    )


def _graph_signature(graph: ProjectGraph) -> object:
    pictures = graph.view.program_pictures()
    return (
        tuple(pictures),
        tuple(picture.name for picture in pictures.values()),
        tuple(sorted(graph.view.source_files())),
        {name: (origin.source_path, origin.library_name) for name, origin in sorted(graph.view.root_origins().items())},
        {name: sorted(dependencies) for name, dependencies in sorted(graph.view.library_dependencies().items())},
        {name: sorted(dependencies) for name, dependencies in sorted(graph.view.source_dependencies().items())},
        _definition_keys(graph.view.loaded_moduletype_defs()),
        _definition_keys(graph.view.loaded_datatype_defs()),
        tuple(sorted(graph.view.source_file_libraries().items())),
        tuple(sorted(graph.graphics_attachments)),
        tuple(
            (
                name,
                attachments.file_name,
                attachments.composite_records,
                attachments.composite_occurrences,
                attachments.picture_display_records,
                attachments.picture_display_occurrences,
                attachments.picture_display_diagnostics,
                attachments.picture_display_diagnostics_computed,
            )
            for name, attachments in sorted(graph.graphics_attachments.items())
        ),
        tuple(graph.diagnostics.warnings),
        tuple(graph.diagnostics.missing),
        tuple(sorted(graph.diagnostics.failures)),
        tuple(sorted(graph.diagnostics.suppressed_diagnostics.items())),
        tuple(
            (detail.code, detail.message, detail.program, detail.file, detail.library, detail.line, detail.column)
            for detail in graph.diagnostics.suppressed_diagnostic_details
        ),
    )


def test_consumer_processing_view_keeps_prior_accepted_consumers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected")
    _write_program(program_dir, "AConsumer", deps=("Selected",))
    _write_program(program_dir, "BConsumer", deps=("Selected",))
    cfg = _config(program_dir)
    seen: dict[str, tuple[str, ...]] = {}
    real_attach = parser_adapter.attach_graphics_companion

    def spy(
        bp: BasePicture,
        *,
        graphics: GraphicsModel | None,
        companion_path: Path | None,
        code_path: Path,
        graph: ProjectGraph,
        owner_name: str,
        capacities: StringCapacities,
        timing_sink: Callable[[str, str, float], None] | None = None,
        status_callback: Callable[[str], None] | None = None,
    ) -> GraphicsAttachments:
        seen[owner_name] = graph.view.program_names()
        return real_attach(
            bp,
            graphics=graphics,
            companion_path=companion_path,
            code_path=code_path,
            graph=graph,
            owner_name=owner_name,
            capacities=capacities,
            timing_sink=timing_sink,
            status_callback=status_callback,
        )

    monkeypatch.setattr(parser_adapter, "attach_graphics_companion", spy)

    _bp, graph = _load(cfg)

    assert seen == {
        "Selected": ("Selected",),
        "AConsumer": ("Selected", "AConsumer"),
        "BConsumer": ("Selected", "AConsumer", "BConsumer"),
    }
    assert set(graph.view.program_names()) == {"Selected", "AConsumer", "BConsumer"}


def test_target_and_reverse_consumer_load_in_one_shared_parser_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected", deps=("Shared",))
    _write_program(program_dir, "Shared")
    _write_program(program_dir, "Consumer", deps=("Selected",))
    cfg = _config(program_dir)
    calls: list[tuple[str, tuple[str, ...]]] = []
    real_batch = loading_module.load_parser_project_batch

    def spy_batch(
        binding: ParserProjectBinding,
        target_name: str,
        consumer_names: Sequence[str],
        *,
        validate: LoadValidation = LoadValidation.INVOKED,
    ) -> ParserProjectBatch:
        calls.append((target_name, tuple(consumer_names)))
        return real_batch(binding, target_name, consumer_names, validate=validate)

    def fail_separate_load(*_args: object, **_kwargs: object) -> ParserProjectBatch:
        raise AssertionError("a combined load must not load the target or a consumer separately")

    monkeypatch.setattr(loading_module, "load_parser_project_batch", spy_batch)
    monkeypatch.setattr(loading_module, "load_parser_project", fail_separate_load)

    _bp, graph = _load(cfg)

    assert calls == [("Selected", ("Consumer",))]
    assert list(graph.view.program_names()) == ["Shared", "Selected", "Consumer"]
    assert len(graph.view.program_names()) == 3
    assert {path.name for path in graph.view.source_files()} == {"Selected.s", "Shared.s", "Consumer.s"}


def test_combined_load_matches_the_separate_target_and_consumer_graph(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected", deps=("Shared",))
    _write_program(program_dir, "Shared")
    _write_program(program_dir, "Consumer", deps=("Selected",))
    cfg = _config(program_dir)

    _bp, combined = _load(cfg)
    baseline, baseline_binding = _two_pass_baseline(cfg, "Selected", ("Consumer",))
    baseline_session = parser_adapter.ProjectLoadSession(
        baseline_binding.roots,
        baseline_binding.parser_mode(),
        strict=True,
    )
    try:
        baseline_plan = baseline_session.plan_project(("Selected", "Consumer"))
        baseline_manifest = loading_module.cache_manifest_files(
            cfg,
            baseline,
            plan=baseline_plan,
            session=baseline_session,
        )
    finally:
        baseline_session.close()

    assert _graph_signature(combined) == _graph_signature(baseline)
    assert combined.cache_provenance.analysis_cache_key == cache_key_for_target(
        cfg,
        "Selected",
        compute_cache_key_fn=compute_cache_key,
    )
    assert combined.cache_provenance.analysis_manifest_files == baseline_manifest


def test_consumer_only_suppressed_diagnostics_match_the_separate_load(tmp_path: Path) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected")
    _write_program(program_dir, "Consumer", statement="Acc = MissingVar;", deps=("Selected",))
    cfg = _config(program_dir)

    _bp, combined = _load(cfg)
    baseline, _binding = _two_pass_baseline(cfg, "Selected", ("Consumer",))

    assert combined.diagnostics.failures == {}
    assert dict(combined.diagnostics.suppressed_diagnostics) == dict(baseline.diagnostics.suppressed_diagnostics)
    assert combined.diagnostics.suppressed_diagnostics.get("UNDEFINED_VARIABLE") == 1
    details = [
        (detail.code, detail.message, detail.program, detail.file, detail.library, detail.line, detail.column)
        for detail in combined.diagnostics.suppressed_diagnostic_details
    ]
    baseline_details = [
        (detail.code, detail.message, detail.program, detail.file, detail.library, detail.line, detail.column)
        for detail in baseline.diagnostics.suppressed_diagnostic_details
    ]
    assert details == baseline_details


def test_a_broken_consumer_is_recorded_without_failing_the_target_or_healthy_consumer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected")
    _write_program(program_dir, "Healthy", deps=("Selected",))
    (program_dir / "Broken.s").write_text("THIS IS NOT VALID @@", encoding="utf-8")
    (program_dir / "Broken.l").write_text("Selected\n", encoding="utf-8")
    cfg = _config(program_dir)
    _bp, graph = _load(cfg)

    assert set(graph.view.program_names()) == {"Selected", "Healthy"}
    failure = graph.diagnostics.failures["BROKEN"]
    assert failure.name == "Broken"
    assert "failed to parse" in failure.message
    assert graph.cache_provenance.analysis_cache_key is None


def test_a_missing_consumer_is_recorded_without_failing_the_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected")
    (program_dir / "Missing.l").write_text("Selected\n", encoding="utf-8")
    cfg = _config(program_dir)
    _bp, graph = _load(cfg)

    assert set(graph.view.program_names()) == {"Selected"}
    failure = graph.diagnostics.failures["MISSING"]
    assert failure.name == "Missing"
    assert "missing code file" in failure.message
    assert graph.cache_provenance.analysis_cache_key is None


def test_a_cyclic_consumer_keeps_its_cycle_diagnostic_and_does_not_fail_the_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected")
    _write_program(program_dir, "CycleA", deps=("Selected", "CycleB"))
    _write_program(program_dir, "CycleB", deps=("CycleA",))
    cfg = _config(program_dir)
    _bp, graph = _load(cfg)

    assert set(graph.view.program_names()) == {"Selected"}
    for key in ("CYCLEA", "CYCLEB"):
        failure = graph.diagnostics.failures[key]
        assert "Circular dependency detected" in failure.message
    assert graph.cache_provenance.analysis_cache_key is None


def test_a_broken_target_does_not_convert_any_consumer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    (program_dir / "Selected.s").write_text("THIS IS NOT VALID @@", encoding="utf-8")
    (program_dir / "Selected.l").write_text("", encoding="utf-8")
    _write_program(program_dir, "Consumer", deps=("Selected",))
    cfg = _config(program_dir)
    converted: list[str] = []
    real_convert = loading_module.build_project_analysis

    def spy_convert(
        project: SattLineProject,
        graph: ProjectGraph,
        *,
        binding: ParserProjectBinding,
        root_names: Sequence[str],
    ) -> None:
        converted.extend(root_names)
        real_convert(project, graph, binding=binding, root_names=root_names)

    monkeypatch.setattr(loading_module, "build_project_analysis", spy_convert)

    with pytest.raises(ProjectLoadError, match=r"failed to parse Selected\.s"):
        _load(cfg)

    assert converted == []


def test_a_target_that_fails_validation_converts_no_consumer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected")
    _write_program(program_dir, "Consumer", deps=("Selected",))
    cfg = _config(program_dir)
    converted: list[str] = []
    real_convert = loading_module.build_project_analysis

    def spy_convert(
        project: SattLineProject,
        graph: ProjectGraph,
        *,
        binding: ParserProjectBinding,
        root_names: Sequence[str],
    ) -> None:
        converted.extend(root_names)
        real_convert(project, graph, binding=binding, root_names=root_names)

    def fail_attach(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("graphics exploded")

    monkeypatch.setattr(parser_adapter, "attach_graphics_companion", fail_attach)
    monkeypatch.setattr(loading_module, "build_project_analysis", spy_convert)

    with pytest.raises(RuntimeError, match="Target 'Selected' was not parsed"):
        _load(cfg)

    assert converted == ["Selected"]


def test_a_cyclic_target_raises_before_converting_target_or_consumers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected", deps=("Shared",))
    _write_program(program_dir, "Shared", deps=("Selected",))
    _write_program(program_dir, "Consumer", deps=("Selected",))
    cfg = _config(program_dir)
    converted: list[str] = []

    def fail_convert(
        _project: SattLineProject,
        _graph: ProjectGraph,
        *,
        binding: ParserProjectBinding,
        root_names: Sequence[str],
    ) -> None:
        del binding
        converted.extend(root_names)

    monkeypatch.setattr(loading_module, "build_project_analysis", fail_convert)

    with pytest.raises(parser_adapter.CircularDependencyError) as excinfo:
        _load(cfg)

    assert converted == []
    assert excinfo.value.library == "selected"


def test_one_workspace_sidecar_scan_serves_reverse_discovery_and_the_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected")
    _write_program(program_dir, "Consumer", deps=("Selected",))
    cfg = _config(program_dir)
    scans: list[tuple[tuple[str, Path], ...]] = []
    real_scan = loading_support_module._workspace_dependency_files

    def counting_scan(scan_cfg: ConfigDict, *, session: object | None = None) -> tuple[tuple[str, Path], ...]:
        entries = real_scan(scan_cfg, session=session)  # type: ignore[arg-type]
        scans.append(entries)
        return entries

    monkeypatch.setattr(
        loading_support_module,
        "_workspace_dependency_files",
        counting_scan,
    )

    _bp, graph = _load(cfg)

    assert len(scans) == 1
    assert (program_dir / "Consumer.l") in graph.cache_provenance.analysis_manifest_files


def test_reverse_consumers_prefer_a_dependency_consumer_before_its_dependent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected")
    _write_program(program_dir, "AConsumer", deps=("Selected", "ZConsumer"))
    _write_program(program_dir, "ZConsumer", deps=("Selected",))
    cfg = _config(program_dir)
    calls: list[tuple[str, ...]] = []
    real_batch = loading_module.load_parser_project_batch

    def spy_batch(
        binding: ParserProjectBinding,
        target_name: str,
        consumer_names: Sequence[str],
        *,
        validate: LoadValidation = LoadValidation.INVOKED,
    ) -> ParserProjectBatch:
        calls.append(tuple(consumer_names))
        return real_batch(binding, target_name, consumer_names, validate=validate)

    monkeypatch.setattr(loading_module, "load_parser_project_batch", spy_batch)

    _bp, graph = _load(cfg)

    assert calls == [("ZConsumer", "AConsumer")]
    assert list(graph.view.program_names()) == ["Selected", "ZConsumer", "AConsumer"]


def test_discovery_ignores_a_cycle_among_consumers_when_ordering_loads(
    tmp_path: Path,
) -> None:
    program_dir = tmp_path / "programs"
    _write_program(program_dir, "Selected")
    _write_program(program_dir, "CycleA", deps=("Selected", "CycleB"))
    _write_program(program_dir, "CycleB", deps=("CycleA",))
    cfg = _config(program_dir)
    binding = build_parser_binding(cfg, parser_cache_dir=None)
    session = parser_adapter.ProjectLoadSession(binding.roots, binding.parser_mode(), strict=True)
    try:
        discovery = loading_support_module.discover_reverse_library_consumers(
            cfg,
            selected_target="Selected",
            session=session,
            require_analyzed_targets_fn=require_analyzed_targets,
        )
    finally:
        session.close()

    assert [name for name, _directory in discovery.load_targets] == ["CycleA", "CycleB"]


def test_cache_manifest_uses_one_shared_companion_index_per_load(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources: set[Path] = set()
    companions: set[Path] = set()
    for stem in ("Alpha", "Beta", "Gamma"):
        source = tmp_path / f"{stem}.s"
        source.write_text("body", encoding="utf-8")
        companions_path = tmp_path / f"{stem.lower()}.g"
        companions_path.write_text("graphics", encoding="utf-8")
        sources.add(source)
        companions.add(companions_path)
    scan_calls: list[Path] = []
    real_scan = CompanionIndex._scan

    def counting_scan(self: CompanionIndex, base: Path) -> dict[tuple[str, str], tuple[Path, ...]]:
        if base not in self._entries:
            scan_calls.append(base)
        return real_scan(self, base)

    monkeypatch.setattr(CompanionIndex, "_scan", counting_scan)
    cfg = _config(tmp_path)
    binding = build_parser_binding(cfg, parser_cache_dir=None)
    session = parser_adapter.ProjectLoadSession(binding.roots, binding.parser_mode(), strict=True)
    try:
        plan = session.plan_project(("Alpha", "Beta", "Gamma"))
        files = loading_module.cache_manifest_files(
            cfg,
            project_graph_with_sources(sources),
            plan=plan,
            session=session,
        )
    finally:
        session.close()

    assert scan_calls == [tmp_path]
    assert sources <= files
    assert companions <= files

# pyright: reportPrivateUsage=false
"""Focused unit tests for the parser-backed project loader adapter.

Covers ``sattlint.project.parser_adapter``: graph conversion from a loaded
``SattLineProject``, missing-root recording, cycle translation, reverse-consumer
dedup, library naming, AST-only graph conversion, and the hermetic
``load_parser_project`` I/O path. Programs are built schema-only via
``SattLineProject.from_programs`` (no filesystem) except for the I/O
round-trip test, which writes real ``.s`` / ``.l`` fixtures into ``tmp_path``.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest
from sattline_parser import Diagnostic, DiagnosticCode, parse_source_text
from sattline_parser.models.ast_model import BasePicture, DataType, ModuleTypeDef
from sattline_parser.project import (
    CacheDisabledReason,
    DependencyCycleError,
    LoadStats,
    ProjectLoadError,
    SattLineProgram,
    SattLineProject,
    TargetLoadResult,
)

from sattlint.config.string_capacities import StringCapacities
from sattlint.core.syntax import CodeMode
from sattlint.models.project_graph import GraphicsAttachments, ProjectGraph
from sattlint.parser_api import GraphicsModel, LoadValidation
from sattlint.project import parser_adapter as parser_adapter_module
from sattlint.project.parser_adapter import (
    CircularDependencyError,
    ParserProjectBinding,
    attach_parser_project,
    build_project_analysis,
    find_code_path,
    find_dependency_path,
    load_parser_project,
    load_parser_project_batch,
    load_parser_project_results,
    load_parser_projects,
    read_dependency_names,
    with_load_options,
)
from sattlint.utils.casefolding import unit_key

_SMALL_PROGRAM = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ENDDEF (*BasePicture*);\n"
)


def _code() -> BasePicture:
    return parse_source_text(_SMALL_PROGRAM)


def _program(name: str, *, dependencies: tuple[str, ...] = (), source_path: Path | None = None) -> SattLineProgram:
    return SattLineProgram(name=name, code=_code(), dependencies=dependencies, source_path=source_path)


def _binding(
    program_dir: Path, *, other_lib_dirs: tuple[Path, ...] = (), abb_lib_dir: Path | None = None
) -> ParserProjectBinding:
    return ParserProjectBinding(
        program_dir=program_dir,
        other_lib_dirs=other_lib_dirs,
        abb_lib_dir=abb_lib_dir,
        mode=CodeMode.DRAFT,
    )


def _analyze(
    project: SattLineProject,
    graph: ProjectGraph,
    *,
    binding: ParserProjectBinding,
    root_name: str,
    extra_roots: Sequence[str] = (),
) -> None:
    build_project_analysis(project, graph, binding=binding, root_names=[root_name, *extra_roots])
    attach_parser_project(graph, project)


def test_binding_roots_orders_dirs_without_none() -> None:
    program_dir = Path("/p")
    lib = Path("/lib")
    binding = _binding(program_dir, other_lib_dirs=(lib,), abb_lib_dir=None)
    assert binding.roots == (program_dir, lib)
    assert binding.parser_mode().value == "draft"


def test_convert_populates_graph_from_registry() -> None:
    tmp = Path("/tmp/base")
    prg = tmp / "prg"
    lib = tmp / "lib"
    a = _program("A", source_path=lib / "A.s")
    b = _program("B", dependencies=("A",), source_path=prg / "B.s")
    project = SattLineProject.from_programs({"A": a, "B": b})
    graph = ProjectGraph()
    _analyze(project, graph, binding=_binding(prg, other_lib_dirs=(lib,)), root_name="B")

    assert set(graph.view.program_names()) == {"A", "B"}
    assert graph.view.program_for("A") is project.programs()["a"].code
    assert graph.view.program_for("B") is project.programs()["b"].code
    assert graph.view.source_files() == {lib / "A.s", prg / "B.s"}
    assert graph.view.library_dependencies()["PRG"] == {"LIB"}
    assert graph.view.source_dependencies() == {"A": set(), "B": {"A"}}
    assert graph.diagnostics.missing == []


def test_convert_flags_root_not_loaded_as_missing() -> None:
    prg = Path("/tmp/base/prg")
    a = _program("A", source_path=prg / "A.s")
    project = SattLineProject.from_programs({"A": a})
    graph = ProjectGraph()
    _analyze(project, graph, binding=_binding(prg), root_name="R")

    assert set(graph.view.program_names()) == {"A"}
    assert "R" in graph.diagnostics.unavailable_libraries
    assert any("'R'" in entry and "B" not in entry for entry in graph.diagnostics.missing)
    assert len(graph.diagnostics.missing) == 1


def test_convert_failed_root_is_not_also_reported_as_missing() -> None:
    prg = Path("/tmp/base/prg")
    a = SattLineProgram(
        name="A",
        code=_code(),
        source_path=prg / "A.s",
        diagnostics=(Diagnostic(DiagnosticCode.DUPLICATE_VARIABLE_NAME, "duplicate variable"),),
    )
    project = SattLineProject.from_programs({"A": a})
    graph = ProjectGraph()
    _analyze(project, graph, binding=_binding(prg), root_name="A")

    assert graph.view.program_names() == ()
    assert set(graph.diagnostics.failures) == {"A"}
    assert "A" not in graph.diagnostics.unavailable_libraries
    assert not any("Missing code file" in entry for entry in graph.diagnostics.missing)
    assert graph.diagnostics.missing == [graph.diagnostics.failures["A"].message]


def test_index_failure_retracts_a_partially_committed_program(monkeypatch: pytest.MonkeyPatch) -> None:
    prg = Path("/tmp/base/prg")
    binding = _binding(prg)
    a = _program("A", source_path=prg / "A.s")

    def fail_attach(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("graphics exploded")

    monkeypatch.setattr(parser_adapter_module, "attach_graphics_companion", fail_attach)
    graph = ProjectGraph()
    _analyze(SattLineProject.from_programs({"A": a}), graph, binding=binding, root_name="A")

    assert graph.view.program_names() == ()
    assert "A" not in binding._indexed_names
    assert graph.graphics_attachments == {}
    assert set(graph.diagnostics.failures) == {"A"}
    assert graph.diagnostics.missing == [graph.diagnostics.failures["A"].message]


def test_convert_raises_on_cycle_always() -> None:
    prg = Path("/tmp/base/prg")
    a = _program("A", dependencies=("B",), source_path=prg / "A.s")
    b = _program("B", dependencies=("A",), source_path=prg / "B.s")
    project = SattLineProject.from_programs({"A": a, "B": b})
    graph = ProjectGraph()
    with pytest.raises(CircularDependencyError) as excinfo:
        _analyze(project, graph, binding=_binding(prg), root_name="A")
    assert excinfo.value.library == "A"


def test_convert_skips_already_present_programs() -> None:
    prg = Path("/tmp/base/prg")
    lib = _program("A", source_path=prg / "A.s")
    owner = _program("B", dependencies=("A",), source_path=prg / "B.s")
    project = SattLineProject.from_programs({"A": lib, "B": owner})
    graph = ProjectGraph()
    _analyze(project, graph, binding=_binding(prg), root_name="B")
    indexed_before = len(graph.view.loaded_moduletype_defs())

    other = SattLineProject.from_programs({"A": lib, "C": _program("C", dependencies=("A",), source_path=prg / "C.s")})
    _analyze(other, graph, binding=_binding(prg), root_name="C")

    assert graph.view.program_for("A") is project.programs()["a"].code
    assert len(graph.view.loaded_moduletype_defs()) == indexed_before
    assert set(graph.view.program_names()) == {"A", "B", "C"}


def test_source_path_less_program_is_recorded_and_hidden_from_every_surface() -> None:
    prg = Path("/tmp/base/prg")
    no_path_code = replace(
        _code(),
        datatype_defs=[DataType(name="NoPathRec", description=None, datecode=None)],
        moduletype_defs=[ModuleTypeDef(name="NoPathType")],
    )
    no_path = SattLineProgram(name="NoPath", code=no_path_code, source_path=None)
    root = _program("Root", source_path=prg / "Root.s")
    project = SattLineProject.from_programs({"Root": root, "NoPath": no_path})
    graph = ProjectGraph()

    _analyze(project, graph, binding=_binding(prg), root_name="Root")

    assert graph.view.program_names() == ("Root",)
    assert graph.view.program_pictures().keys() == {"Root"}
    assert graph.view.program_for("NoPath") is None
    assert graph.view.origin_for_name("NoPath") is None
    assert graph.view.source_files() == {prg / "Root.s"}
    assert graph.view.source_file_libraries() == {prg / "Root.s": "prg"}
    assert graph.view.source_dependencies() == {"ROOT": set()}
    assert graph.view.library_dependencies() == {"PRG": set()}
    assert all(item.name != "NoPathRec" for item in graph.view.loaded_datatype_defs())
    assert all(item.name != "NoPathType" for item in graph.view.loaded_moduletype_defs())
    assert "NOPATH" in graph.diagnostics.failures
    assert "NOPATH" in graph.diagnostics.unavailable_libraries
    assert "Missing code file for 'NoPath' (draft)" in graph.diagnostics.missing


def test_processing_view_hides_unprocessed_and_later_failing_programs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prg = Path("/tmp/base/prg")
    good = _program("Good", source_path=prg / "Good.s")
    bad = _program("Bad", source_path=prg / "Bad.s")
    project = SattLineProject.from_programs({"Good": good, "Bad": bad})
    graph = ProjectGraph()
    seen: dict[str, tuple[str, ...]] = {}
    real_attach = parser_adapter_module.attach_graphics_companion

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
        if owner_name == "Bad":
            raise RuntimeError("graphics exploded")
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

    monkeypatch.setattr(parser_adapter_module, "attach_graphics_companion", spy)

    _analyze(project, graph, binding=_binding(prg), root_name="Good", extra_roots=("Bad",))

    assert seen == {
        "Good": ("Good",),
        "Bad": ("Good", "Bad"),
    }
    assert graph.view.program_names() == ("Good",)
    assert set(graph.diagnostics.failures) == {"BAD"}
    assert set(graph.graphics_attachments) == {"Good"}


def _failing_program(name: str, source_path: Path) -> SattLineProgram:
    return SattLineProgram(
        name=name,
        code=_code(),
        source_path=source_path,
        diagnostics=(Diagnostic(DiagnosticCode.DUPLICATE_VARIABLE_NAME, "duplicate variable"),),
    )


def test_convert_does_not_reindex_a_unit_that_already_failed() -> None:
    """A failed root stays failed when a later project names it as a dependency."""
    prg = Path("/tmp/base/prg")
    binding = _binding(prg)
    graph = ProjectGraph()
    _analyze(
        SattLineProject.from_programs({"A": _failing_program("A", prg / "A.s")}),
        graph,
        binding=binding,
        root_name="A",
    )
    assert set(graph.diagnostics.failures) == {"A"}

    consumer = _program("B", dependencies=("A",), source_path=prg / "B.s")
    _analyze(
        SattLineProject.from_programs(
            {
                "A": _program("A", source_path=prg / "A.s"),
                "B": consumer,
            }
        ),
        graph,
        binding=binding,
        root_name="B",
    )

    assert set(graph.view.program_names()) == {"B"}
    assert set(graph.diagnostics.failures) == {"A"}
    assert not set(graph.view.program_names()) & set(graph.diagnostics.failures)


def test_an_unrelated_broken_consumer_leaves_the_target_graph_unchanged() -> None:
    """Four units, where a failed root and an unrelated broken consumer do not bleed."""
    prg = Path("/tmp/base/prg")
    consumer = _program("B", dependencies=("A",), source_path=prg / "B.s")
    target = _program("T", source_path=prg / "T.s")

    def build(*, load_broken_consumer: bool) -> ProjectGraph:
        binding = _binding(prg)
        graph = ProjectGraph()
        _analyze(
            SattLineProject.from_programs({"A": _failing_program("A", prg / "A.s")}),
            graph,
            binding=binding,
            root_name="A",
        )
        _analyze(
            SattLineProject.from_programs(
                {
                    "A": _program("A", source_path=prg / "A.s"),
                    "B": consumer,
                }
            ),
            graph,
            binding=binding,
            root_name="B",
        )
        _analyze(
            SattLineProject.from_programs({"T": target}),
            graph,
            binding=binding,
            root_name="T",
        )
        if load_broken_consumer:
            _analyze(
                SattLineProject.from_programs({"X": _failing_program("X", prg / "X.s")}),
                graph,
                binding=binding,
                root_name="X",
            )
        return graph

    plain = build(load_broken_consumer=False)
    with_broken_consumer = build(load_broken_consumer=True)

    assert set(plain.view.program_names()) == {"B", "T"}
    assert set(with_broken_consumer.view.program_names()) == {"B", "T"}
    assert with_broken_consumer.view.root_origins() == plain.view.root_origins()
    assert with_broken_consumer.view.loaded_moduletype_defs() == plain.view.loaded_moduletype_defs()
    assert with_broken_consumer.view.loaded_datatype_defs() == plain.view.loaded_datatype_defs()
    assert with_broken_consumer.view.source_files() == plain.view.source_files()
    assert with_broken_consumer.view.source_file_libraries() == plain.view.source_file_libraries()
    assert with_broken_consumer.view.source_dependencies() == plain.view.source_dependencies()
    assert with_broken_consumer.view.library_dependencies() == plain.view.library_dependencies()
    assert set(with_broken_consumer.diagnostics.failures) == {"A", "X"}


def _definition_program(name: str, source_path: Path) -> SattLineProgram:
    """A program whose indexing would populate every merged collection."""
    code = replace(
        _code(),
        datatype_defs=[DataType(name="Rec", description=None, datecode=None)],
        moduletype_defs=[ModuleTypeDef(name="Type")],
    )
    return SattLineProgram(name=name, code=code, source_path=source_path)


def _assert_only_the_failure_is_recorded(graph: ProjectGraph) -> None:
    assert graph.view.program_names() == ()
    assert graph.view.root_origins() == {}
    assert graph.view.loaded_moduletype_defs() == ()
    assert graph.view.loaded_datatype_defs() == ()
    assert graph.view.source_files() == set()
    assert graph.view.source_file_libraries() == {}
    assert graph.view.source_dependencies() == {}
    assert graph.view.library_dependencies() == {}
    assert graph.graphics_attachments == {}
    assert set(graph.diagnostics.failures) == {"A"}
    assert graph.diagnostics.missing == [graph.diagnostics.failures["A"].message]


def test_a_failing_stage_timing_sink_leaves_no_graph_trace() -> None:
    """The timing callback runs before the merge, so its failure commits nothing."""
    prg = Path("/tmp/base/prg")

    def raising_sink(_name: str, _stage: str, _duration: float) -> None:
        raise RuntimeError("timing exploded")

    binding = ParserProjectBinding(
        program_dir=prg,
        other_lib_dirs=(),
        abb_lib_dir=None,
        mode=CodeMode.DRAFT,
        stage_timing_sink=raising_sink,
    )
    graph = ProjectGraph()
    _analyze(
        SattLineProject.from_programs({"A": _definition_program("A", prg / "A.s")}),
        graph,
        binding=binding,
        root_name="A",
    )

    _assert_only_the_failure_is_recorded(graph)


def test_a_successful_index_commits_every_definition_collection() -> None:
    """The non-raising control shows the merge still populates every collection."""
    prg = Path("/tmp/base/prg")
    recorded: list[tuple[str, str]] = []
    binding = ParserProjectBinding(
        program_dir=prg,
        other_lib_dirs=(),
        abb_lib_dir=None,
        mode=CodeMode.DRAFT,
        stage_timing_sink=lambda name, stage, _duration: recorded.append((name, stage)),
    )
    graph = ProjectGraph()
    _analyze(
        SattLineProject.from_programs({"A": _definition_program("A", prg / "A.s")}),
        graph,
        binding=binding,
        root_name="A",
    )

    assert set(graph.view.program_names()) == {"A"}
    assert set(graph.view.root_origins()) == {"A"}
    moduletypes = graph.view.loaded_moduletype_defs()
    datatypes = graph.view.loaded_datatype_defs()
    assert {
        (unit_key(item.origin_lib or ""), unit_key(item.name), unit_key(item.origin_file or "")) for item in moduletypes
    } == {("PRG", "TYPE", "A.S")}
    assert {
        (unit_key(item.origin_lib or ""), unit_key(item.name), unit_key(item.origin_file or "")) for item in datatypes
    } == {("PRG", "REC", "A.S")}
    assert graph.view.source_files() == {prg / "A.s"}
    assert graph.view.source_file_libraries() == {prg / "A.s": "prg"}
    assert graph.view.library_dependencies() == {"PRG": set()}
    assert recorded == [("A", "index")]
    assert graph.diagnostics.failures == {}


def test_a_failed_root_drops_the_warnings_it_recorded() -> None:
    """A datecode warning recorded before a fatal diagnostic describes no loaded unit."""
    prg = Path("/tmp/base/prg")
    program = SattLineProgram(
        name="A",
        code=_code(),
        source_path=prg / "A.s",
        diagnostics=(
            Diagnostic(DiagnosticCode.DATECODE_CONFLICT, "conflicting datecode"),
            Diagnostic(DiagnosticCode.DUPLICATE_VARIABLE_NAME, "duplicate variable"),
        ),
    )
    graph = ProjectGraph()
    _analyze(
        SattLineProject.from_programs({"A": program}),
        graph,
        binding=_binding(prg),
        root_name="A",
    )

    assert graph.diagnostics.warnings == []
    assert set(graph.diagnostics.failures) == {"A"}


def test_a_dependency_keeps_the_warning_it_recorded() -> None:
    """The non-failing control keeps a notice that belongs to an indexed dependency."""
    prg = Path("/tmp/base/prg")
    dependency = SattLineProgram(
        name="A",
        code=_code(),
        source_path=prg / "A.s",
        diagnostics=(Diagnostic(DiagnosticCode.DATECODE_CONFLICT, "conflicting datecode"),),
    )
    root = _program("B", dependencies=("A",), source_path=prg / "B.s")
    graph = ProjectGraph()
    _analyze(
        SattLineProject.from_programs({"A": dependency, "B": root}),
        graph,
        binding=_binding(prg),
        root_name="B",
    )

    assert set(graph.view.program_names()) == {"A", "B"}
    assert graph.diagnostics.failures == {}
    assert graph.diagnostics.warnings == ["A: conflicting datecode"]


def test_load_parser_project_round_trip_hermetic(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "Main.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "Dep.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "Main.l").write_text("Dep\n", encoding="utf-8")

    binding = _binding(program_dir)
    project = load_parser_project(binding, ["Main"])
    assert "Dep" in project
    assert "Main" in project
    assert project.dependencies_of("Main") == ("Dep",)
    assert project.get("Main").source_path == (program_dir / "Main.s").resolve()

    graph = ProjectGraph()
    _analyze(project, graph, binding=binding, root_name="Main")
    assert set(graph.view.program_names()) == {"Main", "Dep"}


def test_load_parser_project_raises_on_missing_target(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "Main.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    binding = _binding(program_dir)
    with pytest.raises(ProjectLoadError, match="missing code file"):
        load_parser_project(binding, ["Nope"])


def test_load_parser_project_translates_parser_cycle(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "A.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "B.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "A.l").write_text("B\n", encoding="utf-8")
    (program_dir / "B.l").write_text("A\n", encoding="utf-8")

    binding = _binding(program_dir)
    with pytest.raises(CircularDependencyError) as excinfo:
        load_parser_project(binding, ["A"])

    # A load-time cycle is rejected before any project exists, so the path
    # carries the loader's canonical identities.
    assert excinfo.value.library == "a"
    assert excinfo.value.cycle_path == ["a", "b"]


def test_find_code_and_dependency_paths_and_names(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "Main.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "Dep.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "Main.l").write_text("Dep\n", encoding="utf-8")

    binding = _binding(program_dir)
    assert find_code_path(binding, "Main") == (program_dir / "Main.s").resolve()
    assert find_dependency_path(binding, "Main") == (program_dir / "Main.l").resolve()
    assert read_dependency_names(program_dir / "Main.l") == ("Dep",)
    assert find_code_path(binding, "Nope") is None


def test_library_name_falls_through_to_program_root() -> None:
    prg = Path("/tmp/base/prg")
    lib_a = Path("/tmp/base/libA")
    lib_b = Path("/tmp/base/libB")
    abb = Path("/tmp/base/abb")

    def _bound(program_dir: Path) -> ParserProjectBinding:
        return _binding(program_dir, other_lib_dirs=(lib_a, lib_b), abb_lib_dir=abb)

    a = _program("A", source_path=lib_a / "A.s")
    b = _program("B", source_path=lib_b / "B.s")
    c = _program("C", source_path=abb / "C.s")
    root = _program("Root", dependencies=("A", "B", "C"), source_path=prg / "Root.s")
    project = SattLineProject.from_programs({p.name: p for p in (a, b, c, root)})
    graph = ProjectGraph()
    _analyze(project, graph, binding=_bound(prg), root_name="Root")

    assert graph.view.library_dependencies()["PRG"] == {"ABB", "LIBA", "LIBB"}


def test_load_parser_projects_keeps_the_targets_that_load(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "Shared.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "Good.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "Good.l").write_text("Shared\n", encoding="utf-8")

    results = load_parser_projects(_binding(program_dir), ["Good", "Missing"])

    good = results["Good"]
    assert good.ok
    assert good.error is None
    assert good.project is not None
    assert good.project.get("Good") is not None
    assert good.project.get("Shared") is not None

    missing = results["Missing"]
    assert not missing.ok
    assert missing.project is None
    assert isinstance(missing.error, ProjectLoadError)


def test_load_parser_projects_shares_a_dependency_across_targets(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "Shared.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    for name in ("First", "Second"):
        (program_dir / f"{name}.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
        (program_dir / f"{name}.l").write_text("Shared\n", encoding="utf-8")

    results = load_parser_projects(_binding(program_dir), ["First", "Second"])

    first = results["First"].project
    second = results["Second"].project
    assert first is not None
    assert second is not None
    assert first.get("First") is not None
    assert first.get("Shared") is not None
    assert second.get("Second") is not None
    assert second.get("Shared") is not None


def test_load_parser_projects_translates_a_real_parser_cycle(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    for name in ("A", "B", "Healthy"):
        (program_dir / f"{name}.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "A.l").write_text("B\n", encoding="utf-8")
    (program_dir / "B.l").write_text("A\n", encoding="utf-8")

    results = load_parser_projects(_binding(program_dir), ["A", "B", "Healthy"])

    assert results["Healthy"].ok
    for name in ("A", "B"):
        result = results[name]
        assert not result.ok
        assert result.project is None
        assert result.error is not None
        assert "Circular dependency detected" in str(result.error)


def test_cycle_error_for_translates_parser_cycles() -> None:
    cycle = parser_adapter_module._cycle_error_for(DependencyCycleError(("A", "B", "A")))

    assert isinstance(cycle, CircularDependencyError)
    assert cycle.cycle_path == ["A", "B"]
    assert parser_adapter_module._cycle_error_for(ProjectLoadError("A", "missing code file")) is None


def test_load_parser_project_memoizes_single_target(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "Main.s").write_text(_SMALL_PROGRAM, encoding="utf-8")

    binding = _binding(program_dir)
    first = load_parser_project(binding, ["Main"])
    second = load_parser_project(binding, ["Main"])
    assert second is first


def test_load_parser_project_memo_partitions_by_validation_scope(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "Main.s").write_text(_SMALL_PROGRAM, encoding="utf-8")

    binding = _binding(program_dir)
    invoked = load_parser_project(binding, ["Main"])
    parse_only = load_parser_project(binding, ["Main"], validate=LoadValidation.NONE)
    assert parse_only is not invoked


def test_load_parser_project_memo_partitions_by_mode(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "Main.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "Main.x").write_text(_SMALL_PROGRAM, encoding="utf-8")

    draft_binding = _binding(program_dir)
    official_binding = replace(draft_binding, mode=CodeMode.OFFICIAL)
    draft_project = load_parser_project(draft_binding, ["Main"])
    official_project = load_parser_project(official_binding, ["Main"])

    assert official_project is not draft_project
    assert draft_project.get("Main").source_path == program_dir / "Main.s"
    assert official_project.get("Main").source_path == program_dir / "Main.x"


def test_convert_reuses_indexed_names_within_one_binding() -> None:
    prg = Path("/tmp/base/prg")
    binding = _binding(prg)
    a = _program("A", source_path=prg / "A.s")
    b = _program("B", dependencies=("A",), source_path=prg / "B.s")
    graph = ProjectGraph()
    project = SattLineProject.from_programs({"A": a, "B": b})
    _analyze(
        project,
        graph,
        binding=binding,
        root_name="B",
    )
    indexed_before = len(graph.view.loaded_moduletype_defs())

    c = _program("C", dependencies=("A",), source_path=prg / "C.s")
    _analyze(
        SattLineProject.from_programs({"A": a, "C": c}),
        graph,
        binding=binding,
        root_name="C",
    )

    assert graph.view.program_for("A") is project.programs()["a"].code
    assert len(graph.view.loaded_moduletype_defs()) == indexed_before
    assert set(graph.view.program_names()) == {"A", "B", "C"}


def test_new_lookup_reused_per_binding() -> None:
    binding = _binding(Path("/p"))
    assert binding.new_lookup() is binding.new_lookup()


def test_emit_status_dedupes_consecutive_messages() -> None:
    seen: list[str] = []
    binding = ParserProjectBinding(
        program_dir=Path("/p"),
        other_lib_dirs=(),
        abb_lib_dir=None,
        mode=CodeMode.DRAFT,
        status_update_fn=seen.append,
    )
    parser_adapter_module._emit_status(binding, "hello")
    parser_adapter_module._emit_status(binding, "hello")
    parser_adapter_module._emit_status(binding, "world")
    assert seen == ["hello", "world"]


def test_convert_batched_extra_roots_indexes_each_once() -> None:
    prg = Path("/tmp/base/prg")
    a = _program("A", source_path=prg / "A.s")
    r1 = _program("R1", dependencies=("A",), source_path=prg / "R1.s")
    r2 = _program("R2", dependencies=("A",), source_path=prg / "R2.s")
    project = SattLineProject.from_programs({p.name: p for p in (a, r1, r2)})
    graph = ProjectGraph()
    _analyze(
        project,
        graph,
        binding=_binding(prg),
        root_name="R1",
        extra_roots=("R2",),
    )

    assert set(graph.view.program_names()) == {"A", "R1", "R2"}
    assert graph.view.program_for("R1") is project.programs()["r1"].code
    assert graph.view.program_for("R2") is project.programs()["r2"].code
    assert graph.view.library_dependencies()["PRG"] == {"PRG"}


def test_convert_extra_roots_records_each_missing_root() -> None:
    prg = Path("/tmp/base/prg")
    a = _program("A", source_path=prg / "A.s")
    project = SattLineProject.from_programs({"A": a})
    graph = ProjectGraph()
    _analyze(
        project,
        graph,
        binding=_binding(prg),
        root_name="R1",
        extra_roots=("R2",),
    )

    assert set(graph.view.program_names()) == {"A"}
    assert any("'R1'" in entry for entry in graph.diagnostics.missing)
    assert any("'R2'" in entry for entry in graph.diagnostics.missing)


def _recording_binding(program_dir: Path, cache_dir: Path | None) -> ParserProjectBinding:
    return ParserProjectBinding(
        program_dir=program_dir,
        other_lib_dirs=(),
        abb_lib_dir=None,
        mode=CodeMode.DRAFT,
        parser_cache_dir=cache_dir,
    )


class _RecordingProject:
    """Stands in for the parser project so the loader's call can be inspected."""

    captured: ClassVar[dict[str, object]] = {}
    captured_many: ClassVar[dict[str, object]] = {}

    @staticmethod
    def load(**kwargs: object) -> SimpleNamespace:
        _RecordingProject.captured.update(kwargs)
        return SimpleNamespace(
            load_stats=LoadStats(),
            cache_info=SimpleNamespace(enabled=False, disabled_reason=CacheDisabledReason.PRIVACY),
        )

    @staticmethod
    def load_many(**kwargs: object) -> dict[str, TargetLoadResult]:
        _RecordingProject.captured_many.update(kwargs)
        return {}


def _record_parser_load(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    _RecordingProject.captured = {}
    _RecordingProject.captured_many = {}
    monkeypatch.setattr(parser_adapter_module, "SattLineProject", _RecordingProject)
    return _RecordingProject.captured


@pytest.mark.parametrize(
    ("cpu_count", "expected"),
    [(None, 1), (0, 1), (1, 1), (4, 4), (12, 8), (64, 8)],
)
def test_default_parser_workers_is_capped_cpu_count(
    cpu_count: int | None,
    expected: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(parser_adapter_module.os, "cpu_count", lambda: cpu_count)

    assert parser_adapter_module._default_parser_workers() == expected


def test_binding_defaults_to_fast_parser_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parser_adapter_module.os, "cpu_count", lambda: 12)

    assert _binding(Path("/p")).parser_workers == 8


def test_a_binding_without_a_cache_dir_loads_hermetically(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parser_adapter_module.os, "cpu_count", lambda: 12)
    captured = _record_parser_load(monkeypatch)

    load_parser_project(_recording_binding(Path("/p"), None), ["Main"])

    assert captured["cache_dir"] is None
    assert captured["workers"] == 8
    assert captured["load_graphics"] is True
    assert captured["load_distribution"] is False


def test_many_targets_use_the_fast_parser_worker_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(parser_adapter_module.os, "cpu_count", lambda: 12)
    _record_parser_load(monkeypatch)

    results = load_parser_project_results(_recording_binding(Path("/p"), None), ["Main"], validate=LoadValidation.NONE)

    assert results == {}
    assert _RecordingProject.captured_many["workers"] == 8


def test_explicit_parser_workers_override_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _record_parser_load(monkeypatch)
    binding = replace(_recording_binding(Path("/p"), None), parser_workers=3)

    load_parser_project(binding, ["Main"])

    assert captured["workers"] == 3


def test_with_load_options_returns_the_binding_when_options_match() -> None:
    binding = _recording_binding(Path("/p"), None)

    assert with_load_options(binding) is binding
    assert with_load_options(binding, load_graphics=True) is binding
    disabled = with_load_options(binding, load_graphics=False)
    assert disabled.load_graphics is False
    assert disabled.load_distribution is False
    assert with_load_options(disabled, load_graphics=False) is disabled


def test_a_binding_with_a_cache_dir_passes_it_to_the_parser(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    captured = _record_parser_load(monkeypatch)
    cache_dir = tmp_path / "cache"

    load_parser_project(_recording_binding(Path("/p"), cache_dir), ["Main"])

    assert captured["cache_dir"] == cache_dir


def test_two_targets_share_one_parser_cache(tmp_path: Path) -> None:
    """A cached binding lets the second target build on the first target's parses."""
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "Shared.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "First.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "Second.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "First.l").write_text("Shared\n", encoding="utf-8")
    (program_dir / "Second.l").write_text("Shared\n", encoding="utf-8")
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)

    first = load_parser_project(_recording_binding(program_dir, cache_dir), ["First"])
    second = load_parser_project(_recording_binding(program_dir, cache_dir), ["Second"])

    assert "Shared" in first
    assert "Shared" in second
    assert second.dependencies_of("Second") == ("Shared",)

    # The parser owns the cache layout and disables the cache when it cannot
    # prove the directory private to the user (for example under a shared temp
    # directory on Windows). Its public status is the contract, not the files
    # it writes.
    info = first.cache_info
    if info.enabled:
        assert second.cache_info.enabled
        assert second.cache_info.ast_hits > 0
    else:
        assert info.disabled_reason is CacheDisabledReason.PRIVACY


def test_load_parser_project_batch_reports_a_target_missing_from_raw_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def raw_results(
        _binding: ParserProjectBinding,
        _targets: Sequence[str],
        *,
        validate: LoadValidation,
    ) -> dict[str, TargetLoadResult]:
        del validate
        return {"Consumer": TargetLoadResult(target="Consumer", project=_project_for_batch("Consumer"))}

    monkeypatch.setattr(parser_adapter_module, "_load_parser_project_many", raw_results)

    batch = load_parser_project_batch(_binding(Path("/p")), "Target", ("Consumer", "Missing"))

    assert batch.target_project is None
    assert isinstance(batch.target_error, ProjectLoadError)
    assert "target was not loaded" in str(batch.target_error)
    by_name = dict(batch.consumer_results)
    assert set(by_name) == {"Consumer", "Missing"}
    assert by_name["Consumer"].project is not None
    missing = by_name["Missing"]
    assert missing.project is None
    assert isinstance(missing.error, ProjectLoadError)
    assert "target was not loaded" in str(missing.error)


def test_load_parser_project_batch_treats_an_empty_target_result_as_unloaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def raw_results(
        _binding: ParserProjectBinding,
        _targets: Sequence[str],
        *,
        validate: LoadValidation,
    ) -> dict[str, TargetLoadResult]:
        del validate
        return {"Target": TargetLoadResult(target="Target")}

    monkeypatch.setattr(parser_adapter_module, "_load_parser_project_many", raw_results)

    batch = load_parser_project_batch(_binding(Path("/p")), "Target", ("Target",))

    assert batch.target_project is None
    assert isinstance(batch.target_error, ProjectLoadError)
    assert "target was not loaded" in str(batch.target_error)
    assert batch.consumer_results == ()


def _project_for_batch(name: str) -> SattLineProject:
    return SattLineProject.from_programs({name: _program(name, source_path=Path(f"/p/{name}.s"))})

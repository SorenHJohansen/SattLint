# pyright: reportPrivateUsage=false
"""Behavior coverage for the project package's file, loader, and scan helpers.

The tests stay on the seams the project commands call: `.slproj` validation
and atomic writes, parser-adapter cycle translation and missing roots, the
reverse-consumer scan, failure classification, target modes, and the shared
root ordering rule.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import NoReturn, cast

import pytest
from lark.exceptions import UnexpectedCharacters, VisitError
from sattline_parser import parse_source_text
from sattline_parser.project import ModuleTypeCycleError, SattLineProgram, SattLineProject

from sattlint.config.defaults import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core.syntax import CodeMode
from sattlint.models.project_graph import ProjectFailure, ProjectGraph
from sattlint.project import io as io_module
from sattlint.project import loading as loading_module
from sattlint.project import loading_support as loading_support_module
from sattlint.project import parser_adapter as parser_adapter_module
from sattlint.project import support as support_module
from sattlint.project.io import (
    SLPROJ_VERSION,
    load_project,
    migrate_project,
    save_project,
)
from sattlint.project.loader_config import build_parser_binding
from sattlint.project.parser_adapter import (
    CircularDependencyError,
    ParserProjectBinding,
    attach_parser_project,
    build_project_analysis,
    find_dependency_path,
    load_parser_project,
    record_missing_library,
)
from sattlint.project.targets import infer_project_mode, scan_project_targets
from sattlint.project.types import DEFAULT_PROJECT_DICT
from sattlint.utils.root_order import ordered_roots

_SMALL_PROGRAM = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1\n"
    "ModuleDef\n"
    "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ENDDEF (*BasePicture*);\n"
)

_STANDARD_STRING_CAPACITIES_TOML = (
    "[string_capacities]\nidentstring = 15\ntagstring = 30\nstring = 40\nlinestring = 80\nmaxstring = 140\n"
)


def _write_project(path: Path, body: str = "") -> None:
    path.write_text(
        f"slproj_version = {SLPROJ_VERSION}\n{body}{_STANDARD_STRING_CAPACITIES_TOML}",
        encoding="utf-8",
    )


def _binding(program_dir: Path) -> ParserProjectBinding:
    return ParserProjectBinding(
        program_dir=program_dir,
        other_lib_dirs=(),
        abb_lib_dir=None,
        mode=CodeMode.DRAFT,
    )


def _program(name: str, source_path: Path | None) -> SattLineProgram:
    return SattLineProgram(name=name, code=parse_source_text(_SMALL_PROGRAM), source_path=source_path)


# ---------------------------------------------------------------------------
# .slproj read, write, and migration
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["program_dir", "ABB_lib_dir", "icf_dir"])
def test_load_project_rejects_a_non_string_root(tmp_path: Path, key: str) -> None:
    path = tmp_path / "proj.slproj"
    _write_project(path, f"{key} = 3\n")

    with pytest.raises(ValueError, match=rf"'{key}' in .*expected a string") as raised:
        load_project(path)

    assert "expected a string" in str(raised.value)


def test_load_project_decodes_nested_analysis_sequences_and_tables(tmp_path: Path) -> None:
    path = tmp_path / "proj.slproj"
    _write_project(path, "analysis = { flags = [true, 2], nested = { depth = 3 } }\n")

    project = load_project(path)

    assert project.data["analysis"] == {"flags": [True, 2], "nested": {"depth": 3}}


def test_a_failed_atomic_replace_removes_the_temporary_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "proj.slproj"

    def fail_replace(_source: object, _target: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(io_module.os, "replace", fail_replace)

    with pytest.raises(OSError, match="disk full"):
        save_project(path, deepcopy(DEFAULT_PROJECT_DICT))

    assert not path.exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_migrate_project_rejects_a_directory(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="is a directory"):
        migrate_project(tmp_path)


# ---------------------------------------------------------------------------
# Parser adapter: failures, cycles, and status plumbing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("requester", "expected"),
    [
        (None, "Missing code file for 'Missing' (draft)"),
        ("Missing", "Missing code file for 'Missing' (draft)"),
        ("Consumer", "Missing code file for dependency 'Missing' referenced by 'Consumer' (draft)"),
    ],
)
def test_record_missing_library_names_the_requester_only_when_it_differs(requester: str | None, expected: str) -> None:
    graph = ProjectGraph()

    record_missing_library(graph, name="Missing", mode="draft", requester=requester)

    assert graph.diagnostics.missing == [expected]
    assert graph.diagnostics.unavailable_libraries == {"MISSING"}
    failure = graph.diagnostics.failures["MISSING"]
    assert failure.detail == "code file is missing (draft)"


def test_cycle_translation_keeps_a_module_type_explanation() -> None:
    error = ModuleTypeCycleError("Program", ("Type", "Type"))

    translated = parser_adapter_module._cycle_error_for(error)

    assert isinstance(translated, CircularDependencyError)
    assert translated.cycle_path == ["Type"]
    assert str(translated) == str(error)


def test_load_translates_a_module_type_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_load(**_kwargs: object) -> NoReturn:
        raise ModuleTypeCycleError("Type", ("Type", "Type"))

    monkeypatch.setattr(parser_adapter_module.SattLineProject, "load", staticmethod(fail_load))

    with pytest.raises(CircularDependencyError) as raised:
        load_parser_project(_binding(Path("/p")), ["Main"])

    assert raised.value.cycle_path == ["Type"]
    assert "module type instantiates itself" in str(raised.value)


@pytest.mark.parametrize(
    ("cycle", "program", "expected"),
    [
        (("A", "B", "A"), "P", ["A", "B"]),
        (("A",), "P", ["A"]),
        (("A", "B"), "P", ["A", "B"]),
        ((), "P", ["P"]),
    ],
)
def test_circular_dependency_error_normalizes_the_cycle(
    cycle: tuple[str, ...], program: str, expected: list[str]
) -> None:
    error = parser_adapter_module._circular_dependency_error(cycle, program=program)

    assert error.cycle_path == expected
    assert error.library == expected[0]


def test_find_dependency_path_without_a_code_file_is_none(tmp_path: Path) -> None:
    assert find_dependency_path(_binding(tmp_path), "Nope") is None


def test_a_program_without_a_source_path_is_skipped() -> None:
    graph = ProjectGraph()
    project = SattLineProject.from_programs({"A": _program("A", None)})

    build_project_analysis(project, graph, binding=_binding(Path("/p")), root_names=["A"])
    attach_parser_project(graph, project)

    assert graph.view.program_names() == ()
    assert graph.diagnostics.missing == ["Missing code file for 'A' (draft)"]


def test_load_parser_project_loads_several_targets_in_one_pass(tmp_path: Path) -> None:
    program_dir = tmp_path / "prg"
    program_dir.mkdir()
    (program_dir / "Main.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "Dep.s").write_text(_SMALL_PROGRAM, encoding="utf-8")
    (program_dir / "Main.l").write_text("Dep\n", encoding="utf-8")

    project = load_parser_project(_binding(program_dir), ["Main", "Dep"])

    assert {"main", "dep"} <= set(project.programs())
    assert project.dependencies_of("Main") == ("Dep",)


def _project_config(program_dir: Path) -> ConfigDict:
    values = {**deepcopy(DEFAULT_CONFIG), "mode": "draft"}
    values.update(
        {
            "program_dir": str(program_dir),
            "other_lib_dirs": [],
            "ABB_lib_dir": "",
        }
    )
    return cast(ConfigDict, values)


def test_graphics_status_updates_reach_the_binding_sink(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    binding = ParserProjectBinding(
        program_dir=Path("/p"),
        other_lib_dirs=(),
        abb_lib_dir=None,
        mode=CodeMode.DRAFT,
        status_update_fn=seen.append,
    )

    def fake_attach(
        _code: object,
        *,
        status_callback: Callable[[str], None],
        **_kwargs: object,
    ) -> None:
        status_callback("companion ready")

    monkeypatch.setattr(parser_adapter_module, "attach_graphics_companion", fake_attach)

    project = SattLineProject.from_programs({"A": _program("A", Path("/p/A.s"))})
    graph = ProjectGraph()
    build_project_analysis(project, graph, binding=binding, root_names=["A"])
    attach_parser_project(graph, project)

    assert "Loading A: companion ready" in seen


# ---------------------------------------------------------------------------
# Reverse-consumer scan
# ---------------------------------------------------------------------------


def test_an_unreadable_candidate_sidecar_is_skipped_with_a_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    (program_dir / "Broken.s").write_text("body", encoding="utf-8")
    broken_sidecar = program_dir / "Broken.l"
    broken_sidecar.write_text("Selected\n", encoding="utf-8")
    graph = ProjectGraph()
    visits: list[tuple[str, Path | None]] = []
    cfg = _project_config(program_dir)
    binding = build_parser_binding(cfg, parser_cache_dir=None)
    session = loading_module._new_project_session(binding.roots, binding.parser_mode())
    real_read_bytes = Path.read_bytes

    def unreadable_read_bytes(self: Path) -> bytes:
        if self == broken_sidecar:
            raise PermissionError("permission denied")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", unreadable_read_bytes)
    try:
        loading_support_module._include_reverse_library_consumers(
            cfg,
            selected_target="Selected",
            root_bp=parse_source_text(_SMALL_PROGRAM),
            graph=graph,
            session=session,
            visit_targets_fn=visits.extend,
            require_analyzed_targets_fn=lambda _cfg: ["Broken"],
        )
    finally:
        session.close()

    assert visits == []
    assert graph.diagnostics.warnings == [
        f"Broken: dependency sidecar {broken_sidecar} could not be read: permission denied"
    ]


def test_reverse_consumers_are_visited_once_in_breadth_first_order(tmp_path: Path) -> None:
    graph = ProjectGraph()
    dependencies = {
        "C": ["Selected"],
        "A": ["C", "B"],
        "B": ["A", "B"],
    }
    for name, names in dependencies.items():
        (tmp_path / f"{name}.l").write_text("\n".join(names) + "\n", encoding="utf-8")
    cfg = _project_config(tmp_path)
    binding = build_parser_binding(cfg, parser_cache_dir=None)
    session = loading_module._new_project_session(binding.roots, binding.parser_mode())
    visits: list[tuple[str, Path | None]] = []
    try:
        loading_support_module._include_reverse_library_consumers(
            cfg,
            selected_target="Selected",
            root_bp=parse_source_text(_SMALL_PROGRAM),
            graph=graph,
            session=session,
            visit_targets_fn=visits.extend,
            require_analyzed_targets_fn=lambda _cfg: [],
        )
    finally:
        session.close()

    assert visits == [("C", tmp_path), ("A", tmp_path), ("B", tmp_path)]


def test_refresh_timings_state_no_skips_for_a_full_load() -> None:
    assert loading_support_module._format_refresh_stage_timings({}) == "AST refresh stage totals: "


def test_project_failure_uses_the_wrapped_exception_position() -> None:
    class PositionedError(Exception):
        def __init__(self) -> None:
            super().__init__("nested failure")
            self.line = 4
            self.column = 7
            self.length = 2

    failure = loading_support_module.project_failure("Program", VisitError("rule", object(), PositionedError()))

    assert failure.line == 4
    assert failure.column == 7
    assert failure.length == 2
    assert "nested failure" in failure.message


# ---------------------------------------------------------------------------
# Failure classification
# ---------------------------------------------------------------------------


def test_a_direct_os_error_is_a_read_failure() -> None:
    detail = support_module.describe_load_failure("Target", OSError(13, "Permission denied", "/tmp/Target.s"))

    assert support_module.classify_load_failure(OSError("boom")) == "read"
    assert detail.kind == "read"


def test_a_parse_failure_without_a_path_keeps_the_parser_sentence() -> None:
    detail = support_module.describe_load_failure("Target", UnexpectedCharacters("abcdef", 2, 1, 3))

    assert detail.kind == "parse"
    assert detail.path is None
    assert "unexpected character 'c'" in detail.message


def test_root_failure_lookup_scans_past_an_unrelated_failure() -> None:
    error = support_module.TargetLoadError(
        "Root",
        resolved=["Root"],
        missing=[],
        warnings=[],
        failures={
            "other": ProjectFailure("Other", "Other parse/transform error: broken", detail="broken"),
            "root": ProjectFailure("Root", "Root parse/transform error: broken", detail="broken", line=5),
        },
    )

    detail = support_module.describe_load_failure("Root", error)

    assert support_module.classify_load_failure(error) == "parse"
    assert detail.line == 5


def test_warnings_from_different_targets_keep_their_prefix() -> None:
    printed: list[str] = []

    support_module.print_validation_warnings(["Alpha: one", "Beta: two"], print_fn=printed.append)

    assert printed == ["Validation warnings (2):", "  - Alpha: one", "  - Beta: two"]


@pytest.mark.parametrize(("targets", "expected"), [([], False), (["Demo"], True)])
def test_has_analyzed_targets_reports_whether_any_are_configured(targets: list[str], expected: bool) -> None:
    cfg = cast(ConfigDict, {"analyzed_programs_and_libraries": targets})

    assert support_module.has_analyzed_targets(cfg) is expected


def test_split_csv_values_trims_and_drops_blank_entries() -> None:
    assert support_module.split_csv_values(" alpha, beta ,, gamma ") == ["alpha", "beta", "gamma"]


# ---------------------------------------------------------------------------
# Target scan and mode inference
# ---------------------------------------------------------------------------


def _scan_config(program_dir: Path, **overrides: object) -> ConfigDict:
    values: dict[str, object] = {
        **deepcopy(DEFAULT_CONFIG),
        "program_dir": str(program_dir),
        "ABB_lib_dir": "",
        "other_lib_dirs": [],
        "analyzed_programs_and_libraries": [],
        "mode": "official",
    }
    values.update(overrides)
    return cast(ConfigDict, values)


def test_a_file_as_program_dir_yields_no_targets(tmp_path: Path) -> None:
    program_file = tmp_path / "not-a-directory.x"
    program_file.write_text("(* module *)\n", encoding="utf-8")

    scan = scan_project_targets(_scan_config(program_file))

    assert scan.targets == []
    assert scan.errors == []


def test_blank_library_entries_are_not_searched(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "Demo.x").write_text("(* module *)\n", encoding="utf-8")

    scan = scan_project_targets(
        _scan_config(programs, other_lib_dirs=["", "   "], analyzed_programs_and_libraries=["Demo"])
    )

    assert [target.name for target in scan.targets] == ["Demo"]
    assert scan.errors == []


def test_infer_project_mode_ignores_subdirectories(tmp_path: Path) -> None:
    (tmp_path / "nested").mkdir()

    inference = infer_project_mode(tmp_path)

    assert inference.mode == "official"
    assert "No .s or .x source files were found" in inference.reason


# ---------------------------------------------------------------------------
# Root ordering
# ---------------------------------------------------------------------------


def test_an_unresolvable_root_is_kept_in_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    broken = tmp_path / "broken"
    good = tmp_path / "good"
    good.mkdir()
    original_resolve = Path.resolve

    def fake_resolve(self: Path, *args: object, **kwargs: object) -> Path:
        if self == broken:
            raise OSError("cannot resolve")
        return original_resolve(self)

    monkeypatch.setattr(Path, "resolve", fake_resolve)

    assert ordered_roots([broken, good]) == (broken, good)


def test_a_root_without_a_directory_name_is_kept() -> None:
    assert ordered_roots([Path("/"), Path("/")]) == (Path("/"),)

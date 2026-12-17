# pyright: reportPrivateUsage=false
"""Parser diagnostics SattLint accepts or stops on are counted, not dropped.

The loader deliberately keeps some parser codes out of the load result, and a
target's own errors stop the load at the first one. Both paths must leave a
count behind, because a report that omits them makes a partly analyzed target
look complete.
"""

from __future__ import annotations

from pathlib import Path

from sattline_parser import Diagnostic, DiagnosticCode, SourceSpan, parse_source_text
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.project import SattLineProgram, SattLineProject

from sattlint.core.syntax import CodeMode
from sattlint.models.load_diagnostics import SuppressedParserDiagnostic
from sattlint.models.project_graph import ProjectGraph
from sattlint.project.parser_adapter import (
    _SUPPRESSED_DIAGNOSTIC_CODES,
    _SUPPRESSED_DIAGNOSTIC_OWNERS,
    ParserProjectBinding,
    convert_project_into_graph,
)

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


def _diagnostic(code: DiagnosticCode, message: str) -> Diagnostic:
    return Diagnostic(code, message)


def _program(
    name: str,
    *,
    dependencies: tuple[str, ...] = (),
    diagnostics: tuple[Diagnostic, ...] = (),
    source_path: Path | None = None,
) -> SattLineProgram:
    return SattLineProgram(
        name=name,
        code=_code(),
        dependencies=dependencies,
        diagnostics=diagnostics,
        source_path=source_path,
    )


def _binding(program_dir: Path) -> ParserProjectBinding:
    return ParserProjectBinding(
        program_dir=program_dir,
        other_lib_dirs=(),
        abb_lib_dir=None,
        mode=CodeMode.DRAFT,
    )


def test_every_suppressed_diagnostic_names_an_owner_or_parser_cli_delegation() -> None:
    """Every accepted code points at a producer or explicitly at the parser CLI."""
    assert set(_SUPPRESSED_DIAGNOSTIC_OWNERS) == set(_SUPPRESSED_DIAGNOSTIC_CODES)
    repository_root = Path(__file__).resolve().parents[2]

    for code, owner in _SUPPRESSED_DIAGNOSTIC_OWNERS.items():
        assert owner.owner.strip(), f"{code.name} has no named owner"
        assert owner.reason.strip(), f"{code.name} has no written reason"
        if owner.delegated_to_parser_cli:
            assert owner.owner == "parser CLI", f"{code.name} claims a SattLint owner without a producer"
        else:
            assert owner.producing_path is not None
            assert (repository_root / owner.producing_path).is_file(), f"{code.name} names a missing producer"


def test_duplicate_sibling_and_unknown_mapping_target_delegate_to_the_parser_cli() -> None:
    """Neither code has a SattLint analyzer that produces the matching finding."""
    for code in (DiagnosticCode.DUPLICATE_SIBLING_SUBMODULE, DiagnosticCode.PARAMETER_MAPPING_TARGET_UNKNOWN):
        owner = _SUPPRESSED_DIAGNOSTIC_OWNERS[code]

        assert owner.delegated_to_parser_cli is True
        assert owner.owner == "parser CLI"


def test_suppressed_diagnostics_are_counted_per_code_without_failing_the_load() -> None:
    program_dir = Path("/tmp/base/prg")
    root = _program(
        "A",
        source_path=program_dir / "A.s",
        diagnostics=(
            _diagnostic(DiagnosticCode.UNDEFINED_VARIABLE, "undefined 'vMissing'"),
            _diagnostic(DiagnosticCode.UNDEFINED_VARIABLE, "undefined 'vOther'"),
            _diagnostic(DiagnosticCode.UNKNOWN_DATATYPE_NAME, "unknown datatype 'Missing'"),
        ),
    )
    graph = ProjectGraph()

    convert_project_into_graph(
        SattLineProject.from_programs({"A": root}),
        graph,
        binding=_binding(program_dir),
        root_name="A",
    )

    assert set(graph.ast_by_name) == {"A"}
    assert graph.diagnostics.failures == {}
    assert graph.diagnostics.suppressed_diagnostics == {"UNDEFINED_VARIABLE": 2, "UNKNOWN_DATATYPE_NAME": 1}
    assert graph.diagnostics.root_diagnostics == {}


def test_suppressed_diagnostics_keep_their_program_and_span_details() -> None:
    program_dir = Path("/tmp/base/prg")
    span = SourceSpan(start=10, end=14, line=3, column=4)
    root = _program(
        "A",
        source_path=program_dir / "A.s",
        diagnostics=(Diagnostic(DiagnosticCode.PARAMETER_MAPPING_TARGET_UNKNOWN, "unknown mapping target 'x'", span),),
    )
    graph = ProjectGraph()

    convert_project_into_graph(
        SattLineProject.from_programs({"A": root}),
        graph,
        binding=_binding(program_dir),
        root_name="A",
    )

    assert graph.diagnostics.suppressed_diagnostic_details == (
        SuppressedParserDiagnostic(
            code="PARAMETER_MAPPING_TARGET_UNKNOWN",
            message="unknown mapping target 'x'",
            program="A",
            file=str(program_dir / "A.s"),
            library="prg",
            line=3,
            column=4,
        ),
    )


def test_a_dependency_diagnostic_is_reported_as_a_notice_when_not_suppressed() -> None:
    program_dir = Path("/tmp/base/prg")
    dependency = _program(
        "Dep",
        source_path=program_dir / "Dep.s",
        diagnostics=(_diagnostic(DiagnosticCode.DUPLICATE_VARIABLE_NAME, "duplicate variable 'vA'"),),
    )
    root = _program("R", dependencies=("Dep",), source_path=program_dir / "R.s")
    graph = ProjectGraph()

    convert_project_into_graph(
        SattLineProject.from_programs({"Dep": dependency, "R": root}),
        graph,
        binding=_binding(program_dir),
        root_name="R",
    )

    assert set(graph.ast_by_name) == {"Dep", "R"}
    assert graph.diagnostics.suppressed_diagnostics == {}
    assert graph.diagnostics.root_diagnostics == {}
    assert any("duplicate variable" in warning for warning in graph.diagnostics.warnings)


def test_a_suppressed_dependency_diagnostic_is_counted_not_reported_as_a_notice() -> None:
    program_dir = Path("/tmp/base/prg")
    dependency = _program(
        "Dep",
        source_path=program_dir / "Dep.s",
        diagnostics=(_diagnostic(DiagnosticCode.UNKNOWN_MODULETYPE_NAME, "unknown moduletype 'Missing'"),),
    )
    root = _program("R", dependencies=("Dep",), source_path=program_dir / "R.s")
    graph = ProjectGraph()

    convert_project_into_graph(
        SattLineProject.from_programs({"Dep": dependency, "R": root}),
        graph,
        binding=_binding(program_dir),
        root_name="R",
    )

    assert set(graph.ast_by_name) == {"Dep", "R"}
    assert graph.diagnostics.suppressed_diagnostics == {"UNKNOWN_MODULETYPE_NAME": 1}
    assert graph.diagnostics.warnings == []


def test_every_root_diagnostic_is_counted_while_the_first_still_decides() -> None:
    program_dir = Path("/tmp/base/prg")
    first = _diagnostic(DiagnosticCode.DUPLICATE_VARIABLE_NAME, "duplicate variable 'vA'")
    second = _diagnostic(DiagnosticCode.DUPLICATE_RECORD_FIELD_NAME, "duplicate field 'fA'")
    root = _program("A", source_path=program_dir / "A.s", diagnostics=(first, second))
    graph = ProjectGraph()

    convert_project_into_graph(
        SattLineProject.from_programs({"A": root}),
        graph,
        binding=_binding(program_dir),
        root_name="A",
    )

    assert graph.ast_by_name == {}
    assert graph.diagnostics.root_diagnostics == {"DUPLICATE_VARIABLE_NAME": 1, "DUPLICATE_RECORD_FIELD_NAME": 1}
    assert sum(graph.diagnostics.root_diagnostics.values()) == 2
    assert graph.diagnostics.suppressed_diagnostics == {}
    failure = graph.diagnostics.failures["A"]
    assert first.message in failure.message
    assert second.message not in failure.message


def test_a_suppressed_code_is_never_counted_as_a_root_error() -> None:
    program_dir = Path("/tmp/base/prg")
    root = _program(
        "A",
        source_path=program_dir / "A.s",
        diagnostics=(
            _diagnostic(DiagnosticCode.PARAMETER_MAPPING_TARGET_UNKNOWN, "unknown mapping target 'x'"),
            _diagnostic(DiagnosticCode.DUPLICATE_SIBLING_SUBMODULE, "duplicate sibling 'M'"),
        ),
    )
    graph = ProjectGraph()

    convert_project_into_graph(
        SattLineProject.from_programs({"A": root}),
        graph,
        binding=_binding(program_dir),
        root_name="A",
    )

    assert graph.diagnostics.root_diagnostics == {}
    assert graph.diagnostics.suppressed_diagnostics == {
        "PARAMETER_MAPPING_TARGET_UNKNOWN": 1,
        "DUPLICATE_SIBLING_SUBMODULE": 1,
    }

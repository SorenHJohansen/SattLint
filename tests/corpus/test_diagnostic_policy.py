# pyright: reportPrivateUsage=false
"""Parser diagnostic policy matrix.

SattLint owns a small policy over the parser's diagnostics: a suppressed code is
accepted and counted, the target's own error fails the target, and the same
error on a dependency becomes a notice. This module pins that policy for every
diagnostic code the parser defines, so a newly added code cannot enter without
a decision and a suppressed code cannot silently start failing a load.

Programs are built with the public ``SattLineProject.from_programs``
constructor, so the matrix needs no parser change and no filesystem.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sattline_parser import Diagnostic, DiagnosticCode, parse_source_text
from sattline_parser.project import SattLineProgram, SattLineProject

from sattlint.core.syntax import CodeMode
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture
from sattlint.project.parser_adapter import (
    _SUPPRESSED_DIAGNOSTIC_CODES,
    ParserProjectBinding,
    attach_parser_project,
    build_project_analysis,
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

#: Codes that never fail a load: suppressed codes are counted and ignored,
#: a datecode conflict is a warning even on the target itself.
_WARNING_ONLY_CODES = frozenset({DiagnosticCode.DATECODE_CONFLICT})

SUPPRESSED_CODES = tuple(sorted(_SUPPRESSED_DIAGNOSTIC_CODES, key=lambda code: code.name))
FATAL_CODES = tuple(
    sorted(
        (
            code
            for code in DiagnosticCode
            if code not in _SUPPRESSED_DIAGNOSTIC_CODES and code not in _WARNING_ONLY_CODES
        ),
        key=lambda code: code.name,
    )
)


def _code_name(code: DiagnosticCode) -> str:
    return code.name


def _code() -> BasePicture:
    return parse_source_text(_SMALL_PROGRAM)


def _diagnostic(code: DiagnosticCode) -> Diagnostic:
    return Diagnostic(code, f"policy matrix diagnostic {code.name}")


def _binding(program_dir: Path) -> ParserProjectBinding:
    return ParserProjectBinding(
        program_dir=program_dir,
        other_lib_dirs=(),
        abb_lib_dir=None,
        mode=CodeMode.DRAFT,
    )


def _convert(
    *,
    root_diagnostics: tuple[Diagnostic, ...] = (),
    dependency_diagnostics: tuple[Diagnostic, ...] = (),
) -> ProjectGraph:
    """Load a root plus optional dependency through the adapter, in memory."""
    base = Path("/tmp/diagnostic-policy")
    root_dir = base / "prg"
    lib_dir = base / "lib"
    root_program = SattLineProgram(
        name="Root",
        code=_code(),
        dependencies=("Dep",),
        source_path=root_dir / "Root.s",
        diagnostics=root_diagnostics,
    )
    dependency_program = SattLineProgram(
        name="Dep",
        code=_code(),
        source_path=lib_dir / "Dep.s",
        diagnostics=dependency_diagnostics,
    )
    project = SattLineProject.from_programs({"Root": root_program, "Dep": dependency_program})
    graph = ProjectGraph()
    build_project_analysis(project, graph, binding=_binding(root_dir), root_names=["Root"])
    attach_parser_project(graph, project)
    return graph


def test_suppression_set_matches_the_documented_policy() -> None:
    """The suppressed set is exactly the five codes with a written reason."""
    assert {code.name for code in _SUPPRESSED_DIAGNOSTIC_CODES} == {
        "DUPLICATE_SIBLING_SUBMODULE",
        "UNDEFINED_VARIABLE",
        "UNKNOWN_DATATYPE_NAME",
        "UNKNOWN_MODULETYPE_NAME",
        "PARAMETER_MAPPING_TARGET_UNKNOWN",
    }


def test_every_diagnostic_code_has_a_policy_bucket() -> None:
    """A parser release that adds a code must be classified explicitly."""
    classified = set(SUPPRESSED_CODES) | set(FATAL_CODES) | set(_WARNING_ONLY_CODES)
    known = set(DiagnosticCode)
    assert classified == known, f"unclassified diagnostic codes: {sorted(known - classified, key=lambda c: c.name)}"


@pytest.mark.parametrize("code", SUPPRESSED_CODES, ids=_code_name)
def test_suppressed_code_never_fails_a_load_and_is_counted(code: DiagnosticCode) -> None:
    """A suppressed root diagnostic is accepted, indexed, and counted per code."""
    graph = _convert(root_diagnostics=(_diagnostic(code),))

    assert graph.program_for("Root") is not None
    assert graph.diagnostics.failures == {}
    assert graph.diagnostics.root_diagnostics == {}
    assert graph.diagnostics.warnings == []
    assert graph.diagnostics.suppressed_diagnostics == {code.name: 1}


@pytest.mark.parametrize("code", SUPPRESSED_CODES, ids=_code_name)
def test_suppressed_code_on_a_dependency_is_counted_too(code: DiagnosticCode) -> None:
    """Suppression counts every report, whatever program carried it."""
    graph = _convert(dependency_diagnostics=(_diagnostic(code),) * 3)

    assert graph.program_for("Root") is not None
    assert graph.program_for("Dep") is not None
    assert graph.diagnostics.failures == {}
    assert graph.diagnostics.suppressed_diagnostics == {code.name: 3}


@pytest.mark.parametrize("code", FATAL_CODES, ids=_code_name)
def test_root_error_fails_the_target(code: DiagnosticCode) -> None:
    """A non-suppressed root error is fatal and counted under the target."""
    graph = _convert(root_diagnostics=(_diagnostic(code),))

    assert unit_key("Root") in graph.diagnostics.failures
    assert graph.program_for("Root") is None
    assert graph.diagnostics.root_diagnostics == {code.name: 1}
    assert graph.diagnostics.warnings == []


@pytest.mark.parametrize("code", FATAL_CODES, ids=_code_name)
def test_dependency_notice_warns_and_keeps_both_programs(code: DiagnosticCode) -> None:
    """The same error on a dependency becomes a notice and the load completes."""
    graph = _convert(dependency_diagnostics=(_diagnostic(code),))

    assert graph.program_for("Root") is not None
    assert graph.program_for("Dep") is not None
    assert graph.diagnostics.failures == {}
    assert graph.diagnostics.root_diagnostics == {}
    assert len(graph.diagnostics.warnings) == 1
    assert code.name in graph.diagnostics.warnings[0] or "policy matrix" in graph.diagnostics.warnings[0]


@pytest.mark.parametrize("code", sorted(_WARNING_ONLY_CODES, key=_code_name), ids=_code_name)
def test_warning_only_code_never_fails_even_on_the_target(code: DiagnosticCode) -> None:
    """A datecode conflict is a warning on the target, not a target failure."""
    graph = _convert(root_diagnostics=(_diagnostic(code),))

    assert graph.program_for("Root") is not None
    assert graph.diagnostics.failures == {}
    assert graph.diagnostics.root_diagnostics == {}
    assert len(graph.diagnostics.warnings) == 1


def test_repeated_root_errors_count_every_report() -> None:
    """Counts describe every diagnostic, not just the first that failed the target."""
    code = DiagnosticCode.DUPLICATE_VARIABLE_NAME
    graph = _convert(root_diagnostics=(_diagnostic(code),) * 2)

    assert unit_key("Root") in graph.diagnostics.failures
    assert graph.diagnostics.root_diagnostics == {code.name: 2}

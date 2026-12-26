# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false
"""Comment attribution comes from the parsed tree, not the text scan.

Each fixture pins one shape where the text-level section stack could drift: a
record typedef, a commented header, ``Name = value`` in an invocation header,
nested modules, sequence steps, SFC steps, and a comment on an equation
boundary. The expected equation, sequence and step are the parser's own tree.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sattlint.analyzers import comment_code as comment_code_module
from sattlint.analyzers.comment_code import (
    CommentStructureIndex,
    _comment_module_paths,
    _comment_structure_index,
    _source_base_picture,
    _StructureSpan,
    _target_source_paths,
    analyze_comment_code,
    analyze_comment_code_files,
)
from sattlint.analyzers.framework import AnalysisContext, AnalysisSharedArtifacts, build_analysis_context
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    BasePicture,
    CodeComment,
    Equation,
    ModuleCode,
    ModuleHeader,
    Sequence,
    SFCCodeBlocks,
    SFCStep,
    SourceSpan,
)
from sattlint.reporting.comment_code_report import CommentCodeReport
from sattlint.utils.casefolding import identifier_key
from tests.helpers.project_loading import load_target_project

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "comment_code"

_SOURCE_NAME = identifier_key("Program.s")


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _report(fixture_name: str) -> CommentCodeReport:
    base_picture, graph = load_target_project(FIXTURES / fixture_name)
    context = build_analysis_context(
        base_picture,
        graph=graph,
        debug=False,
        shared_artifacts=AnalysisSharedArtifacts(),
        create_shared_artifacts=True,
    )
    return analyze_comment_code(context)


def _hits_by_preview(report: CommentCodeReport) -> dict[str, tuple[str | None, str | None, str | None]]:
    return {hit.preview: (hit.equation_name, hit.sequence_name, hit.step_name) for hit in report.hits}


def test_record_typedef_keeps_equation_attribution() -> None:
    report = _report("RecordTypedef.s")

    hits = _hits_by_preview(report)

    assert hits["Reading.Value = 0;"] == ("Read", None, None)
    assert hits["Output = Reading.Value + 1;"] == ("Publish", None, None)
    assert all(hit.module_path == ("BasePicture",) for hit in report.hits)


def test_commented_header_is_not_module_code_without_losing_equation_attribution() -> None:
    report = _report("CommentedHeader.s")

    hits = _hits_by_preview(report)

    assert len(hits) == 1
    assert hits["Output = 1;"] == ("Main", None, None)


def test_invocation_header_assignment_does_not_leak_into_the_module_path() -> None:
    report = _report("InvocationHeaderAssignment.s")

    by_preview = {hit.preview: hit for hit in report.hits}

    inner = by_preview["Inside = Gain + 1;"]
    assert (inner.equation_name, inner.sequence_name, inner.step_name) == ("Inner", None, None)
    assert inner.module_path == ("BasePicture", "Child")
    outer = by_preview["Output = 2;"]
    assert (outer.equation_name, outer.sequence_name, outer.step_name) == ("Main", None, None)
    assert outer.module_path == ("BasePicture",)


def test_nested_module_equations_are_attributed_per_module() -> None:
    report = _report("NestedEquations.s")

    by_preview = {hit.preview: hit for hit in report.hits}

    inner = by_preview["Held = 1;"]
    assert (inner.equation_name, inner.sequence_name, inner.step_name) == ("NestedWork", None, None)
    assert inner.module_path == ("BasePicture", "Inner")
    outer = by_preview["Output = 2;"]
    assert (outer.equation_name, outer.sequence_name, outer.step_name) == ("OuterWork", None, None)
    assert outer.module_path == ("BasePicture",)


def test_sequence_steps_are_attributed_from_the_ast() -> None:
    report = _report("SequenceSteps.s")

    hits = _hits_by_preview(report)

    assert hits["Count = 0;"] == (None, "MainSequence", None)
    assert hits["Ready = False;"] == (None, "MainSequence", "InitStep")
    assert hits["Count = Count + 1;"] == (None, "MainSequence", "Running")


def test_sfc_steps_inside_alternative_parallel_and_subsequence_are_attributed() -> None:
    report = _report("SfcSteps.s")

    hits = _hits_by_preview(report)

    assert hits["Count = Count + 1;"] == (None, "SfcFlow", "BranchA")
    assert hits["Count = Count - 1;"] == (None, "SfcFlow", "BranchB")
    assert hits["Count = Count + 2;"] == (None, "SfcFlow", "Left")
    assert hits["Count = Count - 2;"] == (None, "SfcFlow", "Right")
    assert hits["Count = Count + 3;"] == (None, "SfcFlow", "Inside")


def test_sfc_steps_inside_subtransition_are_attributed() -> None:
    report = _report("TransitionSub.s")

    hits = _hits_by_preview(report)

    assert hits["Counter = Counter + 1;"] == (None, "MainSequence", "InnerStep")


def test_comment_on_the_boundary_between_equations_belongs_to_the_preceding_equation() -> None:
    report = _report("EquationBoundary.s")

    hits = _hits_by_preview(report)

    assert hits["Second = 2;"] == ("Produce", None, None)


def test_structure_index_keeps_the_innermost_node_per_kind() -> None:
    index = CommentStructureIndex(
        _SOURCE_NAME,
        (
            _StructureSpan(0, 100, "sequence", "Outer", ("BasePicture",)),
            _StructureSpan(10, 60, "step", "Inner", ("BasePicture",)),
        ),
    )

    structure = index.for_comment(20, 30)

    assert structure is not None
    assert structure.sequence_name == "Outer"
    assert structure.step_name == "Inner"
    assert structure.equation_name is None
    assert index.for_comment(200, 210) is None


def test_structure_index_builds_spans_from_an_unmerged_target_ast() -> None:
    comment = CodeComment(text="(* Work = 1; *)", span=SourceSpan(start=0, end=15, line=3, column=1))
    equation = Equation(
        name="Work",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[comment],
        declaration_span=SourceSpan(start=0, end=40, line=3, column=1),
    )
    base_picture = BasePicture(
        header=_header("Program"),
        modulecode=ModuleCode(equationblocks=[equation]),
        origin_file="Program.s",
    )

    index = _comment_structure_index(base_picture)

    structure = index.for_comment(0, 15)
    assert index.source_name == _SOURCE_NAME
    assert structure is not None
    assert structure.equation_name == "Work"
    assert structure.module_path == ("Program",)


def test_structure_index_records_unnamed_sections_and_spanless_steps() -> None:
    unnamed_equation = Equation(
        name=None,
        code=[],
        declaration_span=SourceSpan(start=0, end=20, line=1, column=1),
    )
    step = SFCStep(kind="step", name="Running", code=SFCCodeBlocks())
    sequence = Sequence(
        name="MainSequence",
        type="SEQUENCE",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[step],
        declaration_span=SourceSpan(start=0, end=60, line=1, column=1),
    )
    base_picture = BasePicture(
        header=_header("Program"),
        modulecode=ModuleCode(equationblocks=[unnamed_equation], sequences=[sequence]),
        origin_file="Program.s",
    )

    index = _comment_structure_index(base_picture)

    inside_unnamed = index.for_comment(5, 10)
    assert inside_unnamed is not None
    assert inside_unnamed.equation_name is None
    assert inside_unnamed.sequence_name == "MainSequence"
    structure = index.for_comment(40, 50)
    assert structure is not None
    assert structure.equation_name is None
    assert structure.sequence_name == "MainSequence"
    assert structure.step_name is None


def test_structure_index_is_empty_without_a_root_name_or_origin_file() -> None:
    base_picture = BasePicture(header=_header(""), modulecode=ModuleCode())

    index = _comment_structure_index(base_picture)

    assert index.source_name is None
    assert index.for_comment(0, 1) is None


def test_module_type_typedef_equation_is_attributed_with_its_typedef_path() -> None:
    report = _report("ModuleTypeEquation.s")

    assert len(report.hits) == 1
    hit = report.hits[0]
    assert (hit.equation_name, hit.sequence_name, hit.step_name) == ("TypedefWork", None, None)
    assert hit.module_path == ("BasePicture", "TypeDef:WorkerType")


def test_comment_module_paths_needs_a_root_name_and_origin_file() -> None:
    assert _comment_module_paths(BasePicture(header=_header(""), origin_file="Program.s")) == {}
    assert _comment_module_paths(BasePicture(header=_header("Program"), origin_file=None)) == {}


def test_target_source_paths_returns_none_for_an_empty_graph() -> None:
    context = AnalysisContext(base_picture=BasePicture(header=_header("Program")), graph=ProjectGraph())

    assert _target_source_paths(context) is None


def test_source_base_picture_falls_back_without_a_project_graph() -> None:
    base_picture = BasePicture(header=_header("Program"))
    context = AnalysisContext(base_picture=base_picture, graph=None)

    assert _source_base_picture(context) is base_picture


def test_unreadable_source_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "Program.s"
    path.write_text("ModuleCode\n", encoding="utf-8")

    def _raise_oserror(_path: Path) -> str:
        raise OSError

    monkeypatch.setattr(comment_code_module, "_read_source_text", _raise_oserror)

    report = analyze_comment_code_files([path], "Program")

    assert report.files_scanned == 1
    assert report.hits == []
    assert report.issues == []


def test_mismatched_structure_source_falls_back_to_the_text_scan(tmp_path: Path) -> None:
    source = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 123\n"
        "ModuleCode\n"
        "EQUATIONBLOCK Main :\n"
        "    (* OldCode = 1; *)\n"
        "ENDDEF (*BasePicture*);\n"
    )
    path = tmp_path / "Program.s"
    path.write_text(source, encoding="utf-8")
    index = CommentStructureIndex(
        identifier_key("Other.s"),
        (_StructureSpan(0, 100, "equation", "Elsewhere", ("BasePicture",)),),
    )

    report = analyze_comment_code_files(
        [path],
        "Program",
        module_paths_by_line={(_SOURCE_NAME, 7): ("BasePicture", "FromText")},
        structure_index=index,
    )

    assert len(report.hits) == 1
    assert report.hits[0].equation_name == "Main"
    assert report.hits[0].module_path == ("BasePicture", "FromText")


def test_matching_source_without_a_containing_span_falls_back_to_the_text_scan(tmp_path: Path) -> None:
    source = (
        '"SyntaxVersion"\n'
        '"OriginalFileDate"\n'
        '"ProgramDate"\n'
        "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 123\n"
        "ModuleCode\n"
        "EQUATIONBLOCK Main :\n"
        "    (* OldCode = 1; *)\n"
        "ENDDEF (*BasePicture*);\n"
    )
    path = tmp_path / "Program.s"
    path.write_text(source, encoding="utf-8")
    index = CommentStructureIndex(
        _SOURCE_NAME,
        (_StructureSpan(500, 600, "equation", "Elsewhere", ("BasePicture",)),),
    )

    report = analyze_comment_code_files([path], "Program", structure_index=index)

    assert len(report.hits) == 1
    assert report.hits[0].equation_name == "Main"


def test_source_base_picture_falls_back_when_the_graph_cannot_address_the_unit() -> None:
    base_picture = BasePicture(header=_header("Program"))
    context = AnalysisContext(base_picture=base_picture, graph=ProjectGraph())

    assert _source_base_picture(context) is base_picture

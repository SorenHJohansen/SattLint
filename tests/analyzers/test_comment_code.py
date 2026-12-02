# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from sattlint.analyzers import comment_code as comment_code_module
from sattlint.analyzers.comment_code import _comment_module_paths, analyze_comment_code_files
from sattlint.analyzers.framework import AnalysisContext
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    BasePicture,
    CodeComment,
    Equation,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    SourceSpan,
    load_source_text,
)
from sattlint.utils import text_processing
from sattlint.utils.casefolding import identifier_key
from sattlint.utils.text_processing import find_comments_with_code
from tests.helpers.source_encoding import encode_coded_stream


def test_find_comments_with_code_detects_assignments_and_calls():
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
(* Counter = Counter + 1; *)
(* CallSomething(A, B); *)
(* Just a comment with no code *)
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)
    indicators = [hit.indicators for hit in hits]

    assert any("assignment" in ind for ind in indicators)
    assert any("call" in ind for ind in indicators)


def test_comment_code_analysis_reports_hits(tmp_path: Path):
    source = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
(* IF Start THEN
    Running = True;
ENDIF; *)
(* Note: nothing special here. *)
ENDDEF (*BasePicture*);
"""
    path = tmp_path / "Program.s"
    path.write_text(source, encoding="utf-8")

    report = analyze_comment_code_files([path], basepicture_name="Program")

    assert report.files_scanned == 1
    assert len(report.hits) == 1
    assert report.hits[0].file_path.name == "Program.s"
    assert report.hits[0].module_path == ("BasePicture",)
    assert "control" in report.hits[0].indicators


def test_comment_code_analysis_copies_context_into_report_hits_and_issue_data(tmp_path: Path):
    source = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
EQUATIONBLOCK MainEq :
    (* OldEquation = Value + 1; *)
ENDEQUATIONBLOCK;
OPENSEQUENCE MainSequence (SeqControl) COORD 0.0, 0.2 OBJSIZE 2.0, 1.68
    SEQSTEP Running
        (* CallSomething(A); *)
ENDOPENSEQUENCE
ENDDEF (*BasePicture*);
"""
    path = tmp_path / "Program.s"
    path.write_text(source, encoding="utf-8")

    report = analyze_comment_code_files([path], basepicture_name="Program")

    assert len(report.hits) == 2
    assert report.hits[0].equation_name == "MainEq"
    assert report.hits[0].sequence_name is None
    assert report.hits[0].step_name is None
    assert report.hits[1].equation_name is None
    assert report.hits[1].sequence_name == "MainSequence"
    assert report.hits[1].step_name == "Running"
    issue0_data = report.issues[0].data
    issue1_data = report.issues[1].data

    assert issue0_data is not None
    assert issue0_data["path"] == str(path)
    assert issue0_data["start_line"] == 8
    assert issue0_data["end_line"] == 8
    assert issue0_data["start_col"] == 5
    assert issue0_data["end_col"] > issue0_data["start_col"]
    assert issue0_data["indicators"] == ("assignment",)
    assert issue0_data["equation_name"] == "MainEq"
    assert issue0_data["sequence_name"] is None
    assert issue0_data["step_name"] is None

    assert issue1_data is not None
    assert issue1_data["path"] == str(path)
    assert issue1_data["start_line"] == 12
    assert issue1_data["end_line"] == 12
    assert issue1_data["start_col"] == 9
    assert issue1_data["end_col"] > issue1_data["start_col"]
    assert issue1_data["indicators"] == ("call",)
    assert issue1_data["equation_name"] is None
    assert issue1_data["sequence_name"] == "MainSequence"
    assert issue1_data["step_name"] == "Running"


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def test_comment_module_paths_anchor_typedef_owned_code() -> None:
    comment = CodeComment(
        text="(* Counter = Counter + 1; *)",
        span=SourceSpan(start=0, end=0, line=42, column=1),
    )
    inner = SingleModule(
        header=_header("Inner"),
        modulecode=ModuleCode(
            equationblocks=[
                Equation(name="Work", position=(0.0, 0.0), size=(1.0, 1.0), code=[comment]),
            ]
        ),
    )
    worker = ModuleTypeDef(name="Worker", submodules=[inner])
    instance = ModuleTypeInstance(header=_header("Worker1"), moduletype_name="Worker")
    base_picture = BasePicture(
        header=_header("Program"),
        moduletype_defs=[worker],
        submodules=[instance],
        origin_file="Program.s",
    )

    paths = _comment_module_paths(base_picture)

    assert paths[(identifier_key("Program.s"), 42)] == ("Program", "TypeDef:Worker", "Inner")


def test_source_base_picture_prefers_unmerged_target_ast() -> None:
    target = BasePicture(
        header=_header("BasePicture"),
        program_name="Program",
        modulecode=None,
        moduletype_defs=[],
        submodules=[],
    )
    merged = BasePicture(
        header=_header("BasePicture"),
        program_name="Program",
        modulecode=None,
        moduletype_defs=[ModuleTypeDef(name="Dependency")],
        submodules=[],
    )
    context = cast(
        AnalysisContext,
        SimpleNamespace(
            base_picture=merged,
            graph=ProjectGraph(ast_by_name={"Program": target}),
        ),
    )

    assert comment_code_module._source_base_picture(context) is target


def test_source_base_picture_resolves_a_unit_whose_header_name_differs() -> None:
    target = BasePicture(
        header=_header("BasePicture"),
        program_name="LegacyName",
        origin_file="Alpha.s",
        origin_lib="ProjectLib",
        modulecode=None,
        moduletype_defs=[],
        submodules=[],
    )
    merged = BasePicture(
        header=_header("BasePicture"),
        program_name="LegacyName",
        origin_file="Alpha.s",
        origin_lib="ProjectLib",
        modulecode=None,
        moduletype_defs=[ModuleTypeDef(name="Dependency")],
        submodules=[],
    )
    context = cast(
        AnalysisContext,
        SimpleNamespace(
            base_picture=merged,
            graph=ProjectGraph(ast_by_name={"Alpha": target}),
        ),
    )

    assert comment_code_module._source_base_picture(context) is target


def test_source_base_picture_does_not_follow_a_header_name_to_another_unit() -> None:
    alpha = BasePicture(
        header=_header("BasePicture"),
        program_name="Beta",
        origin_file="Alpha.s",
        origin_lib="ProjectLib",
        modulecode=None,
        moduletype_defs=[],
        submodules=[],
    )
    beta = BasePicture(
        header=_header("BasePicture"),
        program_name="Beta",
        origin_file="Beta.s",
        origin_lib="ProjectLib",
        modulecode=None,
        moduletype_defs=[],
        submodules=[],
    )
    merged = BasePicture(
        header=_header("BasePicture"),
        program_name="Beta",
        origin_file="Alpha.s",
        origin_lib="ProjectLib",
        modulecode=None,
        moduletype_defs=[ModuleTypeDef(name="Dependency")],
        submodules=[],
    )
    context = cast(
        AnalysisContext,
        SimpleNamespace(
            base_picture=merged,
            graph=ProjectGraph(ast_by_name={"Alpha": alpha, "Beta": beta}),
        ),
    )

    assert comment_code_module._source_base_picture(context) is alpha


def test_comment_code_analysis_prefers_supplied_ast_module_paths(tmp_path: Path):
    source = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
(* IF Start THEN
    Running = True;
ENDIF; *)
ENDDEF (*BasePicture*);
"""
    path = tmp_path / "Program.s"
    path.write_text(source, encoding="utf-8")

    report = analyze_comment_code_files(
        [path],
        basepicture_name="Program",
        module_paths_by_line={(identifier_key("Program.s"), 7): ("Program", "TypeDef:Worker", "Inner")},
    )

    assert len(report.hits) == 1
    assert report.hits[0].module_path == ("Program", "TypeDef:Worker", "Inner")
    assert report.issues[0].module_path == ["Program", "TypeDef:Worker", "Inner"]


def test_comment_code_analysis_skips_missing_and_unsupported_paths(tmp_path: Path):
    txt_path = tmp_path / "Notes.txt"
    txt_path.write_text("(* Counter = Counter + 1; *)", encoding="utf-8")

    report = analyze_comment_code_files([tmp_path / "Missing.s", txt_path], basepicture_name="Program")

    assert report.files_scanned == 0
    assert report.hits == []
    assert report.issues == []


_COMMENTED_CODE_PROGRAM = (
    '"SyntaxVersion"\n'
    '"OriginalFileDate"\n'
    '"ProgramDate"\n'
    "BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123\n"
    "ModuleCode\n"
    "(* IF Start THEN\n"
    "    Running = True;\n"
    "ENDIF; *)\n"
    "ENDDEF (*BasePicture*);\n"
)


def test_read_source_text_decodes_a_coded_stream(tmp_path: Path) -> None:
    path = tmp_path / "Program.x"
    path.write_bytes(encode_coded_stream(_COMMENTED_CODE_PROGRAM))

    text = comment_code_module._read_source_text(path)

    assert text == load_source_text(path)
    assert "Running = True;" in text
    assert len(text.splitlines()) == len(_COMMENTED_CODE_PROGRAM.splitlines())


def test_comment_code_analysis_finds_hits_in_a_coded_source(tmp_path: Path) -> None:
    path = tmp_path / "Program.x"
    path.write_bytes(encode_coded_stream(_COMMENTED_CODE_PROGRAM))

    report = analyze_comment_code_files([path], basepicture_name="Program")

    assert report.files_scanned == 1
    assert len(report.hits) == 1
    assert report.hits[0].start_line == 6
    assert report.hits[0].preview == "IF Start THEN"
    assert "control" in report.hits[0].indicators


def test_comment_code_analysis_reads_cp1252_comment_text(tmp_path: Path) -> None:
    source = _COMMENTED_CODE_PROGRAM.replace(
        "(* IF Start THEN\n    Running = True;\nENDIF; *)", '(* Message = "Größe"; *)'
    )
    path = tmp_path / "Program.s"
    path.write_bytes(source.encode("cp1252"))

    report = analyze_comment_code_files([path], basepicture_name="Program")

    assert len(report.hits) == 1
    assert "Größe" in report.hits[0].preview
    assert "\ufffd" not in report.hits[0].preview


def test_comment_code_analysis_finds_hits_in_a_compressed_source(tmp_path: Path) -> None:
    source = (
        '"Syntax version 2.23, date: 2026-11-29-10:00:00.000 C"\n'
        '"Original file date: ---"\n'
        '"Program date: 2026-11-29-10:00:00.000, name: CompressedComment"\n'
        "\n"
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : #71 DateCode_ 1\n"
        "\n"
        "#84\n"
        "   #20 B0 COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      (* Wert = 1; *)\n"
        "\n"
        "#85 (*BasePicture*);\n"
    )
    path = tmp_path / "Compressed.s"
    path.write_text(source, encoding="utf-8")

    report = analyze_comment_code_files([path], basepicture_name="CompressedComment")

    assert len(report.hits) == 1
    assert report.hits[0].start_line == 11
    assert report.hits[0].preview == "Wert = 1;"


def test_comment_code_comment_preview_handles_empty_and_truncates() -> None:
    assert comment_code_module._comment_preview("\n   \n") == ""

    preview = comment_code_module._comment_preview("\n  " + "A" * 140)

    assert preview == ("A" * 117) + "..."


def test_comment_code_format_line_range_handles_single_line_and_range() -> None:
    assert comment_code_module._format_line_range(4, 4) == "4"
    assert comment_code_module._format_line_range(4, 6) == "4-6"


def test_analyze_comment_code_marks_a_missing_graph_as_not_computed() -> None:
    context = cast(
        AnalysisContext,
        SimpleNamespace(
            base_picture=SimpleNamespace(
                header=SimpleNamespace(name="Program"),
                moduletype_defs=[],
                submodules=[],
                modulecode=None,
            ),
            graph=None,
        ),
    )

    report = comment_code_module.analyze_comment_code(context)

    assert report.basepicture_name == "Program"
    assert report.files_scanned == 0
    assert report.hits == []
    assert report.skipped_reason is not None
    assert "Status: not computed" in report.summary()
    assert "No code-like comments found." not in report.summary()


def test_comments_outside_modulecode_are_ignored():
    """Comments in header, LocalVariables, or type definitions should be ignored."""
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
(* Counter = Counter + 1; *)
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
LOCALVARIABLES
    (* CallSomething(A, B); *)
    Var1: integer;
ModuleCode
    Var1 = 5;
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)

    # Comments outside ModuleCode should not be detected
    assert len(hits) == 0


def test_pseudocode_with_ellipsis_not_detected():
    """Comments with ellipsis (...) should not be detected as they're pseudocode."""
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
(* IF NOT StateSequence.Reset THEN ... ENDIF *);
(* FOR i := 1 TO 10 DO ... END FOR *);
(* WHILE Condition DO ... END WHILE *);
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)

    # Ellipsis indicates pseudocode/documentation, not actual code
    assert len(hits) == 0


def test_control_structures_detected():
    """Various control structures should be detected when properly commented out."""
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
(* IF Condition THEN
    DoSomething();
ENDIF; *)
(* FOR i := 1 TO 10 DO
    Process(i);
END FOR; *)
(* WHILE Running DO
    CheckStatus();
END WHILE; *)
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)

    # All three control structure comments should be detected
    assert len(hits) == 3
    indicators = [hit.indicators for hit in hits]
    assert all("control" in ind for ind in indicators)


def test_equation_block_comments():
    """Comments inside EQUATIONBLOCK should be detected."""
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
EQUATIONBLOCK Main :
    (* OldCode = OldCode + 1; *)
    Var1 = 5;
ENDDEF (*Main*);
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)

    assert len(hits) == 1
    assert hits[0].indicators == ("assignment",)
    assert hits[0].equation_name == "Main"
    assert hits[0].sequence_name is None
    assert hits[0].step_name is None


def test_sequence_block_comments():
    """Comments inside SEQUENCE should be detected."""
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
SEQUENCE MySeq (SeqControl, SeqTimer)
    (* IF OldCondition THEN
        DoOldThing();
    ENDIF; *)
    Step NewStep
        Active:
            DoNewThing();
ENDSEQUENCE;
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)

    assert len(hits) == 1
    assert hits[0].sequence_name == "MySeq"
    assert hits[0].step_name is None


def test_sequence_step_comments_track_step_name():
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
OPENSEQUENCE MainSequence (SeqControl) COORD 0.0, 0.2 OBJSIZE 2.0, 1.68
    SEQINITSTEP InitStep
        (* Counter = Counter + 1; *)
    SEQTRANSITION Next WAIT_FOR Ready
    SEQSTEP Running
        (* CallSomething(A); *)
ENDOPENSEQUENCE
ENDDEF (*BasePicture*);
"""

    hits = find_comments_with_code(text)

    assert len(hits) == 2
    assert hits[0].sequence_name == "MainSequence"
    assert hits[0].step_name == "InitStep"
    assert hits[0].equation_name is None
    assert hits[1].sequence_name == "MainSequence"
    assert hits[1].step_name == "Running"


def test_sequence_transition_comments_clear_step_name():
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
OPENSEQUENCE MainSequence (SeqControl) COORD 0.0, 0.2 OBJSIZE 2.0, 1.68
    SEQSTEP Running
        Active:
            DoNewThing();
    SEQTRANSITION Next WAIT_FOR Ready
    (* OldTransitionLogic = True; *)
ENDOPENSEQUENCE
ENDDEF (*BasePicture*);
"""

    hits = find_comments_with_code(text)

    assert len(hits) == 1
    assert hits[0].sequence_name == "MainSequence"
    assert hits[0].step_name is None


def test_nested_module_code_restores_outer_sequence_context_after_inner_module():
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
SUBMODULES
    Sub1 Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 456
    ModuleCode
        OPENSEQUENCE OuterSequence (SeqControl) COORD 0.0, 0.2 OBJSIZE 2.0, 1.68
            SEQSTEP OuterStep
                (* OuterCode = True; *)
            SUBMODULES
                Sub2 Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 789
                ModuleCode
                    EQUATIONBLOCK InnerEquation :
                        (* InnerCode = True; *)
                    ENDEQUATIONBLOCK;
                ENDDEF (*Sub2*);
            (* OuterStillApplies = True; *)
        ENDOPENSEQUENCE
    ENDDEF (*Sub1*);
ENDDEF (*BasePicture*);
"""

    hits = find_comments_with_code(text)

    assert len(hits) == 3
    assert hits[0].sequence_name == "OuterSequence"
    assert hits[0].step_name == "OuterStep"
    assert hits[1].equation_name == "InnerEquation"
    assert hits[1].sequence_name is None
    assert hits[2].sequence_name == "OuterSequence"
    assert hits[2].step_name == "OuterStep"


def test_nested_module_code_sections():
    """Nested modules with their own ModuleCode should all be checked."""
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
SUBMODULES
    Sub1 Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 456
    ModuleCode
        (* OuterModuleCode = True; *)
        SUBMODULES
            Sub2 Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 789
            ModuleCode
                (* InnerModuleCode = True; *)
            ENDDEF (*Sub2*);
    ENDDEF (*Sub1*);
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)

    # Both comments in nested ModuleCode sections should be detected
    assert len(hits) == 2
    assert hits[0].module_path == ("BasePicture", "Sub1")
    assert hits[1].module_path == ("BasePicture", "Sub1", "Sub2")


def test_find_comments_with_code_tracks_typedef_module_paths():
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
TYPEDEFINITIONS
    WorkerType = MODULEDEFINITION DateCode_ 456
    ModuleCode
        (* Result = InputValue + 1; *)
    ENDDEF (*WorkerType*);
ENDDEF (*BasePicture*);
"""

    hits = find_comments_with_code(text)

    assert len(hits) == 1
    assert hits[0].module_path == ("BasePicture", "TypeDef:WorkerType")


def test_find_comments_with_code_keeps_module_code_after_a_record_typedef():
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
TYPEDEFINITIONS
    ReadingType = RECORD DateCode_ 456
        Value: integer;
    ENDDEF
     (*ReadingType*);
ModuleCode
    EQUATIONBLOCK Main :
        (* OldCode = Value + 1; *)
ENDDEF (*BasePicture*);
"""

    hits = find_comments_with_code(text)

    assert len(hits) == 1
    assert hits[0].module_path == ("BasePicture",)
    assert hits[0].equation_name == "Main"


def test_invalid_code_not_detected():
    """Invalid SattLine syntax should not be flagged even if it looks like code."""
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
(* This is not valid code @#$% *)
(* IF THEN ELSE ENDIF *)
(* = = = broken syntax = = = *)
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)

    # Invalid code should not be detected
    assert len(hits) == 0


def test_comparison_operators_detected():
    """Comments with comparison operators should be detected."""
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
(* IF Value > 100 THEN
    Alert = True;
ENDIF; *)
(* IF Status <> 0 THEN
    Error = True;
ENDIF; *)
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)

    assert len(hits) == 2
    assert all("comparison" in hit.indicators for hit in hits)


def test_single_word_not_detected():
    """Single words that happen to be valid identifiers should not be detected."""
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
(* FUNCTIONS *)
(* Counter *)
(* IF *)
(* SEQUENCE *)
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)

    # Single words without operators are not code
    assert len(hits) == 0


def test_empty_and_whitespace_comments_ignored():
    """Empty or whitespace-only comments should be ignored."""
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
(* *)
(*    *)
(*

*)
ENDDEF (*BasePicture*);
"""
    hits = find_comments_with_code(text)

    assert len(hits) == 0


def test_find_comments_with_code_handles_nested_comments_inside_modulecode(monkeypatch: pytest.MonkeyPatch):
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
(* Outer note (* nested note *) Counter = Counter + 1; *)
ENDDEF (*BasePicture*);
"""
    seen_comment_text: list[str] = []

    def _fake_indicators(comment_text: str) -> tuple[str, ...]:
        seen_comment_text.append(comment_text)
        return ("assignment",)

    monkeypatch.setattr(text_processing, "_comment_code_indicators", _fake_indicators)

    hits = find_comments_with_code(text)

    assert len(hits) == 1
    assert seen_comment_text == [" Outer note  nested note  Counter = Counter + 1; "]
    assert "assignment" in hits[0].indicators


def test_find_comments_with_code_ignores_comment_markers_inside_strings():
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
EQUATIONBLOCK Main :
    Message = "(* not a comment *) and ""quoted"" text";
    PathValue = ".\\Temp\\(* keep *)";
ENDDEF (*BasePicture*);
"""

    hits = find_comments_with_code(text)

    assert hits == []


def test_find_comments_with_code_tracks_private_typedef_module_paths():
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
TYPEDEFINITIONS
    WorkerType = Private_ MODULEDEFINITION DateCode_ 456
    ModuleCode
        (* Result = InputValue + 1; *)
    ENDDEF (*WorkerType*);
ENDDEF (*BasePicture*);
"""

    hits = find_comments_with_code(text)

    assert len(hits) == 1
    assert hits[0].module_path == ("BasePicture", "TypeDef:WorkerType")


def test_find_comments_with_code_treats_newline_as_end_of_unterminated_string():
    text = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation (0,0,0,1,1) : MODULEDEFINITION DateCode_ 123
ModuleCode
Message = "unterminated
(* Counter = Counter + 1; *)
ENDDEF (*BasePicture*);
"""

    hits = find_comments_with_code(text)

    assert len(hits) == 1
    assert hits[0].start_line == 8


# --- comment_code_report.py CommentCodeReport.summary() ---
def test_comment_code_report_summary_no_hits_returns_ok():
    from sattlint.reporting.comment_code_report import CommentCodeReport  # noqa: PLC0415

    report = CommentCodeReport(basepicture_name="Main", hits=[], issues=[], files_scanned=3)
    assert report.name == "Main"
    result = report.summary()
    assert "Report: Commented-out code" in result
    assert "No code-like comments found" in result


def test_comment_code_report_summary_with_single_line_hit():
    from pathlib import Path  # noqa: PLC0415

    from sattlint.reporting.comment_code_report import CommentCodeHit, CommentCodeReport  # noqa: PLC0415

    hit = CommentCodeHit(
        file_path=Path("Main.s"),
        start_line=10,
        end_line=10,
        start_col=0,
        end_col=20,
        indicators=("IF", "THEN"),
        preview="IF x THEN",
        module_path=("BasePicture", "Pump"),
        sequence_name="MainSequence",
        step_name="Running",
    )
    report = CommentCodeReport(basepicture_name="Main", hits=[hit], issues=[], files_scanned=1)
    result = report.summary()
    assert "Findings:" in result
    assert "BasePicture.Pump (Main.s:10) [sequence=MainSequence | step=Running]" in result
    assert "IF, THEN" in result


def test_comment_code_report_summary_with_multi_line_hit():
    from pathlib import Path  # noqa: PLC0415

    from sattlint.reporting.comment_code_report import CommentCodeHit, CommentCodeReport  # noqa: PLC0415

    hit = CommentCodeHit(
        file_path=Path("Main.s"),
        start_line=5,
        end_line=8,
        start_col=0,
        end_col=0,
        indicators=(),
        preview="",
        module_path=("BasePicture", "TypeDef:WorkerType"),
        equation_name="MainEq",
    )
    report = CommentCodeReport(basepicture_name="Main", hits=[hit], issues=[], files_scanned=1)
    result = report.summary()
    assert "BasePicture.WorkerType (Main.s:5-8) [equation=MainEq]" in result
    assert "<empty>" in result
    assert "unknown" in result


def test_comment_code_report_summary_without_module_path_uses_source_location_only():
    from pathlib import Path  # noqa: PLC0415

    from sattlint.reporting.comment_code_report import CommentCodeHit, CommentCodeReport  # noqa: PLC0415

    hit = CommentCodeHit(
        file_path=Path("Main.s"),
        start_line=12,
        end_line=12,
        start_col=1,
        end_col=8,
        indicators=("assignment",),
        preview="Value := 1;",
    )
    report = CommentCodeReport(basepicture_name="Main", hits=[hit], issues=[], files_scanned=1)

    result = report.summary()

    assert "Main.s:12 [assignment] Value := 1;" in result


def test_comment_code_report_summary_without_module_path_shows_sequence_context():
    from pathlib import Path  # noqa: PLC0415

    from sattlint.reporting.comment_code_report import CommentCodeHit, CommentCodeReport  # noqa: PLC0415

    hit = CommentCodeHit(
        file_path=Path("Main.s"),
        start_line=12,
        end_line=12,
        start_col=1,
        end_col=8,
        indicators=("assignment",),
        preview="Value := 1;",
        sequence_name="MainSequence",
        step_name="Running",
    )
    report = CommentCodeReport(basepicture_name="Main", hits=[hit], issues=[], files_scanned=1)

    result = report.summary()

    assert "Main.s:12 [sequence=MainSequence | step=Running] [assignment] Value := 1;" in result


def test_comment_code_report_summary_with_only_scan_issues_reports_info_status():
    from sattlint.analyzers.framework import Issue  # noqa: PLC0415
    from sattlint.reporting.comment_code_report import CommentCodeReport  # noqa: PLC0415

    report = CommentCodeReport(
        basepicture_name="Main",
        hits=[],
        issues=[Issue(kind="comment_scan", message="one source file could not be decoded")],
        files_scanned=4,
    )

    result = report.summary()

    assert "Status: info" in result
    assert "Files scanned: 4" in result
    assert "Comment blocks with code: 0" in result
    assert "Findings:" not in result

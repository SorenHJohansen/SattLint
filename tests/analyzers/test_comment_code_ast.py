# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false
"""Comment-code analysis reads parser comment nodes instead of scanning text."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattlint.analyzers import comment_code as comment_code_module
from sattlint.analyzers.comment_code import (
    CommentStructureIndex,
    analyze_comment_code,
    analyze_comment_code_files,
)
from sattlint.analyzers.framework import (
    AnalysisContext,
    AnalysisSharedArtifacts,
    build_analysis_context,
)
from sattlint.parser_api import (
    BasePicture,
    CodeComment,
    Equation,
    ModuleCode,
    ModuleHeader,
    SourceDocument,
    SourceSpan,
    load_source_text,
)
from sattlint.reporting.comment_code_report import CommentCodeReport
from sattlint.utils.casefolding import identifier_key
from sattlint.utils.text_processing import find_comments_with_code
from tests.helpers.project_loading import load_target_project

_FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "comment_code"

_VARIANT_SOURCE = """"Syntax version 2.23, date: 2026-11-29-10:00:00.000 N"
"Original file date: ---"
"Program date: 2026-11-29-10:00:00.000, name: Variants"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Counter: integer  := 0;
   Running: boolean  := False;
   Value: integer  := 0;
   Alert: boolean  := False;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main :
      (* Counter = Counter + 1; *)
      (* CallSomething(Counter, Value); *)
      (* IF Running THEN
         Value = 1;
      ENDIF; *)
      (* IF Value > 100 THEN
         Alert = True;
      ENDIF; *)
      (* This is not valid code @#$% *)
      (* Counter *)
      (* *)
      (* (*   *) Counter = Counter + 3; *)
      IF Running THEN
         (* Value = 2; *)
         Counter = Counter + 1;
      ELSE
         (* Alert = True; *)
         Counter = Counter - 1;
      ENDIF;
      IF Alert THEN
         Counter = Counter + 2;
      ENDIF;
ENDDEF (*BasePicture*);
"""

_NO_COMMENT_SOURCE = """"Syntax version 2.23, date: 2026-11-29-10:00:00.000 N"
"Original file date: ---"
"Program date: 2026-11-29-10:00:00.000, name: Plain"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Counter: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main :
      Counter = Counter + 1;
ENDDEF (*BasePicture*);
"""


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _context(path: Path) -> AnalysisContext:
    base_picture, graph = load_target_project(path)
    return build_analysis_context(
        base_picture,
        graph=graph,
        debug=False,
        shared_artifacts=AnalysisSharedArtifacts(),
        create_shared_artifacts=True,
    )


def _write_source(tmp_path: Path, name: str, source: str, *, newline: str = "") -> Path:
    path = tmp_path / name
    path.write_text(source, encoding="utf-8", newline=newline)
    return path


def _scanner_comment_text(comment_text: str) -> str:
    source = "\n".join(
        [
            "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1",
            "ModuleDef",
            "ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )",
            "ModuleCode",
            comment_text,
            "ENDDEF (*BasePicture*);",
        ]
    )
    hits = find_comments_with_code(source)
    assert len(hits) == 1
    return hits[0].text


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_ast_comment_analysis_matches_text_scan_for_comment_variants(tmp_path: Path, newline: str) -> None:
    path = _write_source(tmp_path, "Variants.s", _VARIANT_SOURCE.replace("\n", newline), newline="")
    context = _context(path)
    report = analyze_comment_code(context)
    source_picture = comment_code_module._source_base_picture(context)
    paths = comment_code_module._target_source_paths(context)
    assert paths is not None
    fallback: CommentCodeReport = analyze_comment_code_files(
        paths,
        context.base_picture.header.name,
        module_paths_by_line=comment_code_module._comment_module_paths(source_picture),
        structure_index=comment_code_module._comment_structure_index(source_picture),
    )

    assert report.hits == fallback.hits
    assert report.issues == fallback.issues
    assert report.files_scanned == fallback.files_scanned == 1
    assert {hit.preview for hit in report.hits} == {
        "Counter = Counter + 1;",
        "CallSomething(Counter, Value);",
        "IF Running THEN",
        "IF Value > 100 THEN",
        "Counter = Counter + 3;",
        "Value = 2;",
        "Alert = True;",
    }
    assert all("(*" not in hit.preview and "*)" not in hit.preview for hit in report.hits)


def test_ast_comment_analysis_does_not_run_text_scanner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write_source(tmp_path, "Variants.s", _VARIANT_SOURCE)
    context = _context(path)

    def _unexpected(*_args: str, **_kwargs: str) -> None:
        raise AssertionError("AST-backed analysis must not use the legacy reader or scanner")

    monkeypatch.setattr(comment_code_module, "_read_source_text", _unexpected)
    monkeypatch.setattr(comment_code_module, "find_comments_with_code", _unexpected)

    report = analyze_comment_code(context)

    assert len(report.hits) == 7
    assert report.files_scanned == 1


def test_ast_comment_analysis_skips_text_scan_when_source_has_no_comments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_source(tmp_path, "Plain.s", _NO_COMMENT_SOURCE)
    context = _context(path)

    def _unexpected(*_args: str, **_kwargs: str) -> None:
        raise AssertionError("An empty AST comment set is already complete")

    monkeypatch.setattr(comment_code_module, "_read_source_text", _unexpected)
    monkeypatch.setattr(comment_code_module, "find_comments_with_code", _unexpected)

    report = analyze_comment_code(context)

    assert report.hits == []
    assert report.issues == []
    assert report.files_scanned == 1


def test_comment_ast_index_requires_spans_and_source_identity() -> None:
    spanless = CodeComment(text="(* Value = 1; *)")
    equation = Equation(
        name="Work",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[spanless],
        declaration_span=SourceSpan(start=0, end=20, line=1, column=1),
    )
    picture = BasePicture(
        header=_header("Program"),
        modulecode=ModuleCode(equationblocks=[equation]),
        origin_file="Program.s",
    )

    index = comment_code_module._comment_ast_index(picture)

    assert index.comments_by_source == {}
    assert comment_code_module._comment_module_paths(picture) == {}
    assert (
        comment_code_module._comment_ast_index(
            BasePicture(header=_header(""), origin_file="Program.s")
        ).comments_by_source
        == {}
    )
    empty = BasePicture(
        header=_header("Program"),
        modulecode=ModuleCode(),
        origin_file="Program.s",
    )
    assert comment_code_module._comment_module_paths(empty) == {}


@pytest.mark.parametrize(
    ("comment_text", "expected"),
    [
        (
            "(* Counter = 2; a *(*) b *) *)",
            " Counter = 2; a *) b  ",
        ),
        (
            "(* Counter = 2;\r(*\n note *) *)",
            " Counter = 2;\r\n note  ",
        ),
    ],
    ids=["nested-overlap", "crlf-nested"],
)
def test_comment_inner_text_matches_scanner_for_nested_and_crlf_edges(comment_text: str, expected: str) -> None:
    scanner_text = _scanner_comment_text(comment_text)
    inner_text = comment_code_module._comment_inner_text(CodeComment(text=comment_text))

    assert scanner_text == expected
    assert inner_text == scanner_text


def test_ast_hit_range_matches_scanner_and_exact_structure_span(tmp_path: Path) -> None:
    source = _NO_COMMENT_SOURCE.replace(
        "Counter = Counter + 1;",
        "(* Counter = Counter + 1; *)\n      Counter = Counter + 1;",
    )
    path = _write_source(tmp_path, "Offsets.s", source)
    context = _context(path)
    source_picture = comment_code_module._source_base_picture(context)
    ast_index = comment_code_module._comment_ast_index(source_picture)
    source_name = identifier_key(path.name)
    entries = ast_index.comments_by_source[source_name]
    ast_hits = list(comment_code_module._iter_ast_scan_hits(entries))
    scanner_hits = find_comments_with_code(load_source_text(path))

    assert len(ast_hits) == len(scanner_hits) == 1
    assert ast_hits[0].end_offset == entries[0].span.end
    assert (
        ast_hits[0].start_line,
        ast_hits[0].end_line,
        ast_hits[0].start_col,
        ast_hits[0].end_col,
        ast_hits[0].start_offset,
        ast_hits[0].end_offset,
        ast_hits[0].text,
    ) == (
        scanner_hits[0].start_line,
        scanner_hits[0].end_line,
        scanner_hits[0].start_col,
        scanner_hits[0].end_col,
        scanner_hits[0].start_offset,
        scanner_hits[0].end_offset,
        scanner_hits[0].text,
    )
    hit = ast_hits[0]
    index = CommentStructureIndex(
        source_name,
        (
            comment_code_module._StructureSpan(
                hit.start_offset,
                hit.end_offset,
                "equation",
                "Main",
                ("BasePicture",),
            ),
        ),
    )
    report = analyze_comment_code_files(
        [path],
        "Program",
        module_paths_by_line=ast_index.module_paths_by_line,
        structure_index=index,
        ast_comments_by_source=ast_index.comments_by_source,
    )

    assert report.hits[0].equation_name == "Main"


def test_compressed_inline_comment_positions_match_decoded_source_contract() -> None:
    path = _FIXTURE_DIR / "CompressedInline.s"
    context = _context(path)
    report = analyze_comment_code(context)
    source_picture = comment_code_module._source_base_picture(context)
    paths = comment_code_module._target_source_paths(context)
    assert paths is not None
    fallback = analyze_comment_code_files(
        paths,
        context.base_picture.header.name,
        module_paths_by_line=comment_code_module._comment_module_paths(source_picture),
        structure_index=comment_code_module._comment_structure_index(source_picture),
    )

    assert report.hits == fallback.hits
    assert report.issues == fallback.issues
    assert len(report.hits) == 1
    hit = report.hits[0]
    assert (hit.start_line, hit.end_line, hit.start_col, hit.end_col) == (13, 13, 25, 53)
    assert (hit.equation_name, hit.module_path, hit.preview) == (
        "Main",
        ("BasePicture",),
        "Counter = Counter + 1;",
    )


def _ast_comment_entry(start: int) -> comment_code_module._AstComment:
    text = "(* x *)"
    span = SourceSpan(start=start, end=start + len(text), line=1, column=start + 1)
    comment = CodeComment(text=text, span=span)
    return comment_code_module._AstComment(comment, span, ("Program",), None, None, None)


def test_decoded_source_map_covers_compression_and_mapping_edges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_source(tmp_path, "Plain.s", _NO_COMMENT_SOURCE)
    entry = _ast_comment_entry(4)
    assert comment_code_module._decoded_source_map(path, (entry,)) is None

    def _raise_read(_path: Path) -> str:
        raise OSError("unreadable")

    monkeypatch.setattr(comment_code_module, "source_text_for_parse", _raise_read)
    assert comment_code_module._decoded_source_map(path, (entry,)) is None

    header_c = '"Syntax version 2.23, date: 2026-12-26-10:00:00.000 C"\n'

    def _read_header(_path: Path) -> str:
        return header_c

    def _identity_document(text: str) -> SourceDocument:
        return SourceDocument.identity(text)

    monkeypatch.setattr(comment_code_module, "source_text_for_parse", _read_header)
    monkeypatch.setattr(comment_code_module, "preprocess_source", _identity_document)
    assert comment_code_module._decoded_source_map(path, (entry,)) is None

    incomplete = SourceDocument("abcdef", "abc", (0, 1, 2))

    def _incomplete_document(_text: str) -> SourceDocument:
        return incomplete

    monkeypatch.setattr(comment_code_module, "preprocess_source", _incomplete_document)
    assert comment_code_module._decoded_source_map(path, (entry,)) is None

    decoded = SourceDocument("O" * 20, "a\r\nb\rc\nd", tuple(range(10, 18)))

    def _decoded_document(_text: str) -> SourceDocument:
        return decoded

    monkeypatch.setattr(comment_code_module, "preprocess_source", _decoded_document)
    mapping = comment_code_module._decoded_source_map(path, (_ast_comment_entry(11), _ast_comment_entry(14)))

    assert mapping is not None
    assert mapping.start_offsets == {11: 1, 14: 4}
    assert mapping.line_starts == (0, 3, 5, 7)


def test_comment_structure_index_keeps_public_construction() -> None:
    index = CommentStructureIndex(identifier_key("Program.s"), ())
    assert index.source_name == identifier_key("Program.s")
    assert index.for_comment(0, 1) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("(* ok *)", (1, 9)),
        ("(* a\nb *)", (2, 5)),
        ("(* a\r\nb *)", (2, 5)),
        ("(* a\rb *)", (2, 5)),
        ("(*\r", (2, 1)),
    ],
)
def test_comment_end_position_matches_scanner_line_and_column_rules(text: str, expected: tuple[int, int]) -> None:
    span = SourceSpan(start=0, end=len(text), line=1, column=1)

    assert comment_code_module._comment_end_position(span, text) == expected

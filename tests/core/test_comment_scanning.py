# pyright: reportPrivateUsage=false
"""Comment scanning hands one typed record to its hit factory."""

from __future__ import annotations

import pytest

from sattlint.utils._comment_scanning import CommentScanHit, scan_comments_with_code
from sattlint.utils.text_processing import (
    _advance_position,
    _comment_code_indicators,
    _consume_identifier,
    _is_identifier_start,
    find_comments_with_code,
)


def test_hit_factory_receives_one_record() -> None:
    records: list[CommentScanHit] = []

    def _factory(record: CommentScanHit) -> CommentScanHit:
        records.append(record)
        return record

    text = """
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    X = 1;
    (* X = 2; *)
ENDDEF (*BasePicture*);
""".strip()

    hits = scan_comments_with_code(
        text,
        advance_position=_advance_position,
        is_identifier_start=_is_identifier_start,
        consume_identifier=_consume_identifier,
        comment_code_indicators=_comment_code_indicators,
        hit_factory=_factory,
    )

    assert hits == records
    assert records[0].text.strip() == "X = 2;"


def _module_body(body: str) -> str:
    """One module definition whose module-code section holds ``body``."""
    return f"""
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
{body}
ENDDEF (*BasePicture*);
""".strip()


def test_a_module_code_section_records_the_comment_it_encloses() -> None:
    hits = find_comments_with_code(_module_body("(* X = 2; *)"))

    assert [hit.text.strip() for hit in hits] == ["X = 2;"]
    assert hits[0].indicators == ("assignment",)


@pytest.mark.parametrize(
    "text",
    [
        # A bare ``ModuleCode`` has no enclosing definition to name.
        "ModuleCode\n(* X = 2; *)",
        # An ``Invocation`` with no preceding candidate name has nothing to
        # remember, so the section it opens stays unnamed.
        "Invocation\nModuleCode\n(* X = 2; *)",
    ],
)
def test_section_keywords_outside_a_module_definition_open_no_code_section(text: str) -> None:
    assert find_comments_with_code(text) == []


def test_a_comment_inside_a_step_records_the_sequence_and_step_names() -> None:
    hits = find_comments_with_code(_module_body("SEQUENCE SeqA\nSEQSTEP StepOne\n(* X = 2; *)"))

    assert [hit.sequence_name for hit in hits] == ["SeqA"]
    assert [hit.step_name for hit in hits] == ["StepOne"]


@pytest.mark.parametrize(
    ("body", "expected_equation"),
    [
        ("EQUATIONBLOCK Main", "Main"),
        ("EQUATIONBLOCK ; X = 2;", None),
    ],
)
def test_a_non_identifier_after_an_equation_block_drops_the_pending_name(
    body: str,
    expected_equation: str | None,
) -> None:
    hits = find_comments_with_code(_module_body(f"{body}\n(* Y = 3; *)"))

    assert [hit.equation_name for hit in hits] == [expected_equation]


def test_a_trailing_escape_does_not_discard_an_earlier_hit() -> None:
    # The scanned text ends inside a string on a backslash escape. Scanning
    # stops there, but the comment already found keeps its record.
    text = _module_body("(* X = 2; *)") + '\n"unterminated\\'

    assert [hit.text.strip() for hit in find_comments_with_code(text)] == ["X = 2;"]


def test_a_non_module_definition_after_a_header_colon_clears_the_pending_header() -> None:
    text = "BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : Other\nModuleCode\n(* X = 2; *)"

    assert find_comments_with_code(text) == []

# pyright: reportPrivateUsage=false
"""Comment candidate extraction offers only snippets long enough to be code."""

from __future__ import annotations

from sattlint.utils.text_processing import _extract_code_candidates


def test_control_structure_lines_skip_blank_and_short_lines() -> None:
    text = "IF A THEN\n\nB\nENDIF"

    assert _extract_code_candidates(text) == [
        text,
        "IF A THEN",
        "ENDIF",
    ]


def test_short_semicolon_fragments_are_not_offered_to_the_grammar() -> None:
    text = "A=1; B = 22;"

    assert _extract_code_candidates(text) == [
        text,
        "B = 22;",
    ]

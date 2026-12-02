# pyright: reportPrivateUsage=false
"""Behaviour of the pure string result transformations and their merge helpers.

Each function here takes and returns an inference result, so the tests call the
transformation with a constructed result and assert the returned record: the
candidates, cursors, capacity, unknown flags, and overflow evidence.
"""

from __future__ import annotations

import pytest

from sattlint.analyzers._string_models import (
    _MAX_OVERFLOW_EXAMPLES,
    StringCandidate,
    StringInferenceResult,
    StringProvenanceSegment,
    StringSlotKey,
    _AbstractState,
    _IntResult,
)
from sattlint.analyzers._string_operations import (
    _apply_int_operator,
    _cut_string_result,
    _extract_string_result,
    _insert_string_result,
    _merge_adjacent_segments,
    _merge_int_results,
    _merge_overflow_examples,
    _merge_state_into,
    _merge_string_results,
    _put_blanks_result,
    _set_cursor_positions,
    _slice_segments,
    _substring_from_cursor,
    _transform_string_result,
)
from sattlint.config.string_capacities import STANDARD_STRING_CAPACITIES, StringCapacities
from sattlint.parser_api import ScalarDatatype

_CAPACITIES = StringCapacities(identstring=4, tagstring=30, string=40, linestring=80, maxstring=140)


def _key(name: str) -> StringSlotKey:
    return StringSlotKey(module_path=("root",), variable_name=name)


def _segment(text: str, *, kind: str = "literal", label: str | None = None) -> StringProvenanceSegment:
    return StringProvenanceSegment(text=text, source_kind=kind, source_label=label)


def _candidate(text: str, *, kind: str = "literal", label: str | None = None) -> StringCandidate:
    return StringCandidate(text=text, segments=(_segment(text, kind=kind, label=label),))


def _result(
    *texts: str,
    cursors: tuple[int, ...] = (),
    max_length: int | None = None,
    unknown_text: bool = False,
) -> StringInferenceResult:
    return StringInferenceResult(
        candidates=tuple(_candidate(text) for text in texts),
        cursor_positions=cursors,
        max_length=max_length,
        unknown_text=unknown_text,
    )


def test_merge_state_into_unions_strings_and_integers() -> None:
    shared = _key("shared")
    target = _AbstractState(
        string_values={shared: _result("left", max_length=4)},
        int_values={shared: _IntResult(values=(1,))},
    )
    source = _AbstractState(
        string_values={shared: _result("right", max_length=6), _key("fresh"): _result("new")},
        int_values={shared: _IntResult(values=(2,), unknown=True)},
    )

    _merge_state_into(target, source)

    assert target.string_values[shared].texts == ("left", "right")
    assert target.string_values[shared].max_length == 6
    assert target.string_values[_key("fresh")].texts == ("new",)
    assert target.int_values[shared] == _IntResult(values=(1, 2), unknown=True)


def test_merge_state_into_accepts_a_source_without_integer_values() -> None:
    target = _AbstractState()
    source = _AbstractState(string_values={_key("name"): _result("value", cursors=(6,), max_length=15)})

    _merge_state_into(target, source)

    assert target.string_values[_key("name")].texts == ("value",)
    assert target.string_values[_key("name")].cursor_positions == (6,)
    assert target.string_values[_key("name")].max_length == 15
    assert target.int_values == {}


@pytest.mark.parametrize(
    ("left_max", "right_max", "expected_max"),
    [
        (None, 12, 12),
        (12, None, 12),
        (12, 20, 20),
    ],
)
def test_merge_string_results_combines_candidates_cursors_and_limits(
    left_max: int | None,
    right_max: int | None,
    expected_max: int | None,
) -> None:
    left = _result("b", cursors=(3,), max_length=left_max)
    right = _result("a", "b", cursors=(2, 2), max_length=right_max)

    merged = _merge_string_results(left, right)

    assert merged.texts == ("a", "b")
    assert merged.cursor_positions == (2, 3)
    assert merged.max_length == expected_max
    assert merged.unknown_text is False


def test_merge_string_results_keeps_an_unknown_text_flag_from_either_side() -> None:
    left = _result("a", unknown_text=True)
    right = _result("b")

    merged = _merge_string_results(left, right)

    assert merged.texts == ("a", "b")
    assert merged.unknown_text is True


def test_merge_int_results_deduplicates_values_and_keeps_unknown() -> None:
    merged = _merge_int_results(_IntResult(values=(1, 1)), _IntResult(values=(2, 1), unknown=True))

    assert merged == _IntResult(values=(1, 2), unknown=True)


def test_apply_int_operator_rejects_an_unknown_operator() -> None:
    result = _apply_int_operator(_IntResult(values=(1,)), "*", _IntResult(values=(2,)))

    assert result == _IntResult(values=(), unknown=True)


def test_cut_string_result_without_a_known_target_is_unknown() -> None:
    result = _cut_string_result(StringInferenceResult(max_length=10), _IntResult(values=(3,)))

    assert result.candidates == ()
    assert result.cursor_positions == ()
    assert result.unknown_text is True
    assert result.unknown_cursor is True


def test_put_blanks_result_without_a_known_length_leaves_the_target_unknown() -> None:
    target = _result("abc", cursors=(4,), max_length=15)

    result = _put_blanks_result(
        target,
        _IntResult(unknown=True),
        capacities=STANDARD_STRING_CAPACITIES,
        target_datatype=ScalarDatatype.IDENTSTRING,
    )

    assert result.texts == ("abc",)
    assert result.cursor_positions == (4,)
    assert result.max_length == 15
    assert result.unknown_text is True
    assert result.unknown_cursor is True


def test_extract_string_result_without_a_known_source_is_unknown() -> None:
    result = _extract_string_result(
        StringInferenceResult(max_length=10),
        _IntResult(values=(2,)),
        capacities=STANDARD_STRING_CAPACITIES,
        target_result=StringInferenceResult(),
        target_datatype=ScalarDatatype.IDENTSTRING,
    )

    assert result.candidates == ()
    assert result.unknown_text is True
    assert result.unknown_cursor is True


def test_extract_string_result_records_a_target_overflow() -> None:
    source = _result("abcdef", cursors=(1,), max_length=10)

    result = _extract_string_result(
        source,
        _IntResult(values=(6,)),
        capacities=_CAPACITIES,
        target_result=StringInferenceResult(),
        target_datatype=ScalarDatatype.IDENTSTRING,
        operation_name="ExtractString",
    )

    assert result.candidates == ()
    assert result.max_length == 4
    assert result.overflow_operations == ("ExtractString",)
    assert result.overflow_examples == ("abcdef",)


def test_transform_string_result_records_a_target_overflow() -> None:
    source = _result("abc", cursors=(4,), max_length=5)

    result = _transform_string_result(
        source,
        str.upper,
        2,
        operation_name="NationalUpperCase",
        target_result=StringInferenceResult(),
    )

    assert result.candidates == ()
    assert result.max_length == 2
    assert result.overflow_operations == ("NationalUpperCase",)
    assert result.overflow_examples == ("ABC",)


def test_transform_string_result_replaces_segments_with_the_transformed_text() -> None:
    source = _result("abc", cursors=(4,), max_length=40)

    result = _transform_string_result(
        source,
        str.upper,
        40,
        operation_name="NationalUpperCase",
        target_result=StringInferenceResult(),
    )

    assert result.texts == ("ABC",)
    assert result.cursor_positions == (4,)
    assert [segment.source_label for candidate in result.candidates for segment in candidate.segments] == ["transform"]


def test_merge_overflow_examples_stops_at_the_limit() -> None:
    examples = tuple(f"example-{index}" for index in range(_MAX_OVERFLOW_EXAMPLES + 3))

    merged = _merge_overflow_examples(examples)

    assert merged == examples[:_MAX_OVERFLOW_EXAMPLES]


def test_merge_overflow_examples_skips_empty_and_repeated_values() -> None:
    merged = _merge_overflow_examples(("", "kept", "kept", "other"), ("other", "last"))

    assert merged == ("kept", "other", "last")


def test_substring_from_cursor_without_a_cursor_returns_nothing() -> None:
    assert _substring_from_cursor(_candidate("abc"), ()) == ("", ())


def test_slice_segments_skips_a_whole_leading_segment() -> None:
    segments = (_segment("ab", label="first"), _segment("cd", label="second"))

    assert _slice_segments(segments, 2, 3) == (_segment("c", label="second"),)


def test_slice_segments_stops_after_the_window() -> None:
    segments = (_segment("ab", label="first"), _segment("cd", label="second"))

    assert _slice_segments(segments, 0, 2) == (_segment("ab", label="first"),)


def test_slice_segments_ignores_an_empty_segment_inside_the_window() -> None:
    segments = (_segment("ab"), _segment(""), _segment("cd"))

    assert _slice_segments(segments, 0, 4) == (_segment("ab"), _segment("cd"))


def test_merge_adjacent_segments_drops_empty_text_and_merges_one_origin() -> None:
    segments = (_segment("ab"), _segment(""), _segment("cd"), _segment("ef", kind="builtin"))

    merged = _merge_adjacent_segments(segments)

    assert [segment.text for segment in merged] == ["abcd", "ef"]


def test_set_cursor_positions_without_a_declared_capacity_keeps_every_position() -> None:
    result = _set_cursor_positions(
        StringInferenceResult(candidates=(_candidate("abc"),), cursor_positions=(1,), max_length=None),
        _IntResult(values=(7, 2)),
    )

    assert result.cursor_positions == (2, 7)
    assert result.unknown_cursor is False


def test_insert_string_result_fills_a_gap_with_blanks() -> None:
    target = _result("ab", cursors=(5,), max_length=15)

    result = _insert_string_result(
        target,
        _result("XY", cursors=(1,), max_length=2),
        _IntResult(values=(2,)),
        capacities=STANDARD_STRING_CAPACITIES,
        target_datatype=ScalarDatatype.IDENTSTRING,
    )

    assert result.texts == ("ab  XY",)
    assert result.cursor_positions == (7,)

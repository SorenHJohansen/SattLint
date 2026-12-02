"""Behavior contracts for the shared validation span helpers and error type."""

from __future__ import annotations

import pytest

from sattlint.parser_api import SourceSpan, VarRef
from sattlint.validation.shared import (
    StructuralValidationError,
    ValidationNotice,
    ValidationWarning,
    ref_span,
    span_kwargs,
    warn_or_raise,
)

_SPAN = SourceSpan(start=10, end=14, line=3, column=7)


def test_span_kwargs_without_a_span_returns_no_position() -> None:
    assert span_kwargs(None) == {}


def test_span_kwargs_with_a_span_returns_its_position() -> None:
    assert span_kwargs(_SPAN) == {"line": 3, "column": 7}


def test_warn_or_raise_reports_the_notice_to_the_sink() -> None:
    notices: list[ValidationWarning] = []

    warn_or_raise("Unexpected module", warning_sink=notices.append, line=4, column=2, length=6)

    assert notices == [ValidationNotice(message="Unexpected module", line=4, column=2, length=6)]


def test_warn_or_raise_without_a_sink_raises_a_structural_error() -> None:
    with pytest.raises(StructuralValidationError) as excinfo:
        warn_or_raise("Unexpected module", line=4, column=2, length=6)

    error = excinfo.value
    assert str(error) == "Unexpected module"
    assert error.line == 4
    assert error.column == 2
    assert error.length == 6


def test_structural_error_without_a_position_has_unset_fields() -> None:
    error = StructuralValidationError("Unexpected module")

    assert str(error) == "Unexpected module"
    assert error.line is None
    assert error.column is None
    assert error.length is None


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        (VarRef(name="Flow", span=_SPAN), _SPAN),
        (VarRef(name="Flow"), None),
        ({"span": _SPAN}, _SPAN),
        ({"span": None}, None),
        ({"name": "Flow"}, None),
        ({"span": "line 3, column 7"}, None),
        ("Flow", None),
        (None, None),
    ],
)
def test_ref_span_returns_a_span_only_for_span_carrying_references(
    ref: dict[str, object] | VarRef | str | None,
    expected: SourceSpan | None,
) -> None:
    assert ref_span(ref) is expected

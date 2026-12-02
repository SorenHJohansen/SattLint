"""Rendering and coercion contracts for validation notices."""

from __future__ import annotations

from sattlint.models._validation_notice import ValidationNotice, coerce_validation_notice


def test_a_notice_renders_its_message() -> None:
    notice = ValidationNotice(message="SyntaxVersion is missing", line=3, column=1, length=4)

    assert str(notice) == "SyntaxVersion is missing"


def test_coercion_keeps_a_notice_and_wraps_a_plain_warning() -> None:
    notice = ValidationNotice(message="kept")

    assert coerce_validation_notice(notice) is notice
    assert coerce_validation_notice("wrapped") == ValidationNotice(message="wrapped")

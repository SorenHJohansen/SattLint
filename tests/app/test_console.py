"""Console status line sanitization.

A live status message is written straight to the terminal, so project text in
it must be neutralized before it reaches the cursor.
"""

from __future__ import annotations

import io

import pytest

from sattlint import console as console_module

pytestmark = pytest.mark.unit


class _TtyStream(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_live_status_line_neutralizes_ansi_escapes() -> None:
    file = _TtyStream()

    with console_module.live_status_line(file=file) as update:
        update("\x1b[31mred\x1b[0m")

    written = file.getvalue()
    assert "\x1b" not in written
    assert "?[31mred?[0m" in written


def test_live_status_line_neutralizes_c1_controls() -> None:
    file = _TtyStream()

    with console_module.live_status_line(file=file) as update:
        update("\x9b31mred")

    written = file.getvalue()
    assert "\x9b" not in written
    assert "?31mred" in written


def test_live_status_line_keeps_newlines_out_and_accepts_empty_text() -> None:
    file = _TtyStream()

    with console_module.live_status_line(file=file) as update:
        update("first\nsecond")
        update("")

    written = file.getvalue()
    assert "\n" not in written
    assert "first second" in written


class _BrokenTtyStream(io.StringIO):
    def isatty(self) -> bool:
        raise OSError("stream is closed")


def test_live_status_is_disabled_when_the_stream_cannot_be_inspected() -> None:
    assert console_module.live_status_enabled(file=_BrokenTtyStream()) is False

"""Terminal presentation helpers for streaming process output."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from typing import TextIO

from .utils.terminal_text import sanitize_terminal_text


def print_output(
    *objects: object,
    sep: str = " ",
    end: str = "\n",
    file: TextIO | None = None,
    flush: bool = False,
) -> None:
    """Generic output wrapper for app-facing text while preserving print() semantics.

    A console whose encoding cannot represent a character, such as a Windows
    cp1252 stream receiving a status glyph, gets a replacement character
    instead of a ``UnicodeEncodeError`` that aborts the command.
    """
    stream = sys.stdout if file is None else file
    text = sep.join(str(item) for item in objects) + end
    encoding = getattr(stream, "encoding", None)
    if encoding:
        try:
            text.encode(encoding)
        except (UnicodeEncodeError, LookupError):
            text = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
    stream.write(text)
    if flush:
        stream.flush()


class _LiveStatusLine:
    def __init__(self, *, file: TextIO | None = None) -> None:
        self._file = file if file is not None else sys.stdout
        self._enabled = bool(getattr(self._file, "isatty", lambda: False)())
        self._last_width = 0

    def update(self, message: str) -> None:
        if not self._enabled:
            return
        text = sanitize_terminal_text(str(message), keep_newlines=True, keep_tabs=True)
        text = " ".join(text.splitlines()).strip()
        width = max(self._last_width, len(text))
        print_output(f"\r{text.ljust(width)}", end="", file=self._file, flush=True)
        self._last_width = width

    def clear(self) -> None:
        if not self._enabled or self._last_width <= 0:
            return
        print_output(f"\r{' ' * self._last_width}\r", end="", file=self._file, flush=True)
        self._last_width = 0


def live_status_enabled(*, file: TextIO | None = None) -> bool:
    """Whether a live status line would write to a terminal."""
    stream = sys.stdout if file is None else file
    try:
        return bool(stream.isatty())
    except (OSError, ValueError):
        return False


@contextmanager
def live_status_line(*, file: TextIO | None = None):
    status_line = _LiveStatusLine(file=file)
    try:
        yield status_line.update
    finally:
        status_line.clear()

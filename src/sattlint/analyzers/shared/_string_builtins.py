"""Argument semantics shared by the string length engines.

``InsertString(String, String2, Length)`` copies at most ``Length`` leading
characters of ``String2`` and writes them into ``String`` where its cursor
sits. The third argument is a character count, not a cursor position: the
cursor is moved only by ``SetStringPos`` and the procedures that advance it.
The parser names the parameter ``Length`` and accepts ``StringLength(Source)``
there.

Both the literal length pass and the exact inference engine take the copied
count from here, so the two models cannot describe the same call differently.
"""

from __future__ import annotations


def insert_string_copied_length(requested_length: int, source_length: int) -> int:
    """Characters ``InsertString`` copies: the requested count, clamped to the source."""
    return max(min(requested_length, source_length), 0)


__all__ = ["insert_string_copied_length"]

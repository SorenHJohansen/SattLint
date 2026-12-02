"""Console output encoding behavior."""

from __future__ import annotations

import io

from sattlint.console import print_output


def test_print_output_preserves_print_semantics() -> None:
    stream = io.StringIO()

    print_output("a", 2, sep=":", end="!", file=stream, flush=True)

    assert stream.getvalue() == "a:2!"


def test_print_output_replaces_a_character_the_stream_cannot_encode() -> None:
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="cp1252", errors="strict", newline="")

    print_output("✔ done", file=stream)
    stream.flush()

    assert buffer.getvalue() == b"? done\n"

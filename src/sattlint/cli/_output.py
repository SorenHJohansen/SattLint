"""Structured output helpers for the headless CLI.

The CLI keeps machine-readable data on stdout and human diagnostics on stderr.
Every JSON document carries a ``schema_version`` so agents can pin the contract.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TextIO
from uuid import uuid4

from ..utils.terminal_text import sanitize_terminal_text
from ._payloads import ErrorPayload

SCHEMA_VERSION = 2


class CliError(Exception):
    """A user-facing CLI failure with a stable machine-readable code."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "cli_error",
        exit_code: int = 2,
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.exit_code = exit_code
        self.details = dict(details or {})


def error_payload(error: CliError) -> ErrorPayload:
    return {
        "schema_version": SCHEMA_VERSION,
        "command": "error",
        "error": {
            "code": error.code,
            "message": error.message,
            "details": dict(error.details),
        },
    }


def write_stream(stream: TextIO, text: str) -> None:
    """Write through a text stream without failing on a legacy code page.

    ``PYTHONIOENCODING=ascii`` and legacy Windows consoles raise
    ``UnicodeEncodeError`` on the first non-ASCII character, which would turn a
    complete result into an internal error. The fallback encodes the document
    as UTF-8 with backslash escapes and writes to the underlying buffer.
    """
    try:
        stream.write(text)
    except UnicodeEncodeError:
        buffer = getattr(stream, "buffer", None)
        if buffer is None:
            raise
        buffer.write(text.encode("utf-8", errors="backslashreplace"))
    stream.flush()


def encode_json_document(payload: Mapping[str, object]) -> str:
    """Serialize a standalone JSON document, one per stream."""
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def encode_json_record(payload: Mapping[str, object]) -> str:
    """Serialize one NDJSON record as a single line."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"


def _resolve_output_path(output: Path) -> Path:
    return output.expanduser().resolve()


def _temporary_sibling(resolved: Path) -> Path:
    """A unique temporary file beside the target, on the same filesystem."""
    return resolved.with_name(f"{resolved.name}.{os.getpid()}.{uuid4().hex}.tmp")


def _write_temp_text(temp_path: Path, text: str) -> None:
    """Create the temporary file exclusively and write the whole document."""
    with temp_path.open("x", encoding="utf-8", newline="") as handle:
        handle.write(text)


def _keep_target_mode(temp_path: Path, resolved: Path) -> None:
    """Give the temporary file an existing target's permission bits.

    ``Path.write_text`` kept the mode of a file it truncated. The atomic
    replace creates a new inode, so without this step a target written earlier
    with a narrow mode would come back with the process umask instead.
    """
    try:
        mode = stat.S_IMODE(resolved.stat().st_mode)
    except OSError:
        return
    os.chmod(temp_path, mode)


def _atomic_write_text(resolved: Path, text: str) -> None:
    """Publish a complete document through an atomic replace.

    A failure before the replace leaves the target as it was, or absent when
    there was none, so a pipeline never reads a partial document.
    """
    temp_path = _temporary_sibling(resolved)
    try:
        _write_temp_text(temp_path, text)
        _keep_target_mode(temp_path, resolved)
        os.replace(temp_path, resolved)
    except BaseException:
        # A generated iterator can raise anything, including KeyboardInterrupt.
        # Any exit before the replace must not leave the partial sibling behind.
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise


def _write_text(text: str, output: Path | None) -> None:
    if output is None:
        write_stream(sys.stdout, text)
        return
    try:
        resolved = _resolve_output_path(output)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(resolved, text)
    except OSError as exc:
        raise CliError(
            f"Could not write {output}: {exc}",
            code="output_write_failed",
            exit_code=2,
        ) from exc


def emit_json(payload: Mapping[str, object], *, output: Path | None = None) -> None:
    _write_text(encode_json_document(payload), output)


def emit_ndjson(records: Iterable[Mapping[str, object]], *, output: Path | None = None) -> None:
    """Write NDJSON records as they are produced.

    Each record is flushed before the next one is requested from the iterator,
    so a stdout consumer reads partial results while the run is still feeding
    them. A file target is written through a temporary sibling and replaced on
    success, so a failure leaves the previous document, or no document, rather
    than a truncated one.
    """
    if output is None:
        for record in records:
            write_stream(sys.stdout, encode_json_record(record))
        return

    resolved = _resolve_output_path(output)
    temp_path = _temporary_sibling(resolved)
    try:
        resolved.parent.mkdir(parents=True, exist_ok=True)
        with temp_path.open("x", encoding="utf-8", newline="") as handle:
            for record in records:
                handle.write(encode_json_record(record))
                handle.flush()
        _keep_target_mode(temp_path, resolved)
        os.replace(temp_path, resolved)
    except BaseException as exc:
        # Clean up for any failure, including an exception from the record
        # iterator or an interrupt, not only for an I/O error.
        with contextlib.suppress(OSError):
            temp_path.unlink()
        if not isinstance(exc, OSError):
            raise
        raise CliError(
            f"Could not write {resolved}: {exc}",
            code="output_write_failed",
            exit_code=2,
        ) from exc


def text_physical_lines(entries: Iterable[str]) -> list[str]:
    """Return every physical line of ``entries``, sanitized for a terminal.

    One entry may be a single line or a multi-line block such as an analyzer
    report. The entry is split on newlines before sanitizing, so a block keeps
    its intended line structure while a single physical line can never contain
    a control character. Tabs are kept for column alignment.
    """
    return [sanitize_terminal_text(line, keep_tabs=True) for entry in entries for line in str(entry).split("\n")]


def emit_text(lines: Iterable[str], *, output: Path | None = None) -> None:
    """Write human text, neutralizing control characters in every physical line.

    Each entry may be a single line or a multi-line block. Physical lines are
    sanitized before they are joined, so a block keeps its own line structure
    and a finding or target name cannot inject a control character or an extra
    break inside one physical line. Tabs are kept for column alignment.
    """
    text = "\n".join(text_physical_lines(lines))
    if text:
        text += "\n"
    _write_text(text, output)


def emit_error(error: CliError, *, output_format: str) -> None:
    if output_format in {"json", "ndjson", "sarif"}:
        write_stream(sys.stderr, encode_json_document(error_payload(error)))
        return
    write_stream(sys.stderr, f"sattlint: {sanitize_terminal_text(error.message, keep_tabs=True)}\n")
    # Detail values that are mappings or collections stay in the JSON envelope.
    # Printing them as Python reprs repeats the message in an unreadable form.
    for key, value in error.details.items():
        if isinstance(value, (dict, list, tuple, set, frozenset)):
            continue
        label = sanitize_terminal_text(str(key), keep_tabs=True)
        detail = sanitize_terminal_text(str(value), keep_tabs=True)
        write_stream(sys.stderr, f"  {label}: {detail}\n")


def output_path(value: str | None) -> Path | None:
    if value is None or not value.strip():
        return None
    return Path(value)


__all__ = [
    "SCHEMA_VERSION",
    "CliError",
    "emit_error",
    "emit_json",
    "emit_ndjson",
    "emit_text",
    "encode_json_document",
    "encode_json_record",
    "error_payload",
    "output_path",
    "text_physical_lines",
]

"""Original-source text extraction for the Change Review.

Source snippets are sliced from the *original* file text using ``SourceSpan``
character offsets, preserving exact SattLine source. Files are read lazily and
cached once per project version.

The text must be the text the parser read: ``SourceSpan`` offsets point into the
parse input, not into the decoded plain text. SattLine files come in three
on-disk flavors (byte-coded streams, marker-compressed text and plain
Windows-1252), so the provider reads through ``source_text_for_parse``. Reading
the raw bytes as Windows-1252 instead would fail on byte-coded files whose
stream holds bytes undefined in that encoding, and would silently shift every
offset for marker-compressed files.

Marker-compressed text is the one flavor where the parse text is not what a
reader wants to see: it keeps ``#`` markers so provenance offsets stay valid.
Presentation therefore uses a separate decoded text, mapped line for line onto
the parse text, while every offset still comes from the parse text. An excerpt
never slices the decoded text by an original offset.

A file is addressed by library and name, because two libraries may each contain
a ``DiluteLib.s``. A bare name still resolves when it is unique across the
project, which keeps single-library projects and fixtures simple.
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass
from pathlib import Path

from sattlint.parser_api import is_compressed, load_source_text, source_text_for_parse, split_source_lines
from sattlint.utils.casefolding import unit_key

#: ``(unit_key(library), unit_key(file_name))``. The empty library means the
#: caller did not know one.
SourceKey = tuple[str, str]

#: Appended to an excerpt whose decoded text cannot be mapped onto the parse
#: text. The stored text is still shown, so the reader sees the source instead
#: of a misleading partial excerpt.
DISPLAY_DECODING_UNAVAILABLE = "[decoded source unavailable: showing stored text]"

_LINE_BREAK_RE = re.compile(r"\r\n|\r|\n")


def _line_starts(text: str) -> tuple[int, ...]:
    """Return the character offset where every line starts, including line 1."""
    starts = [0]
    starts.extend(match.end() for match in _LINE_BREAK_RE.finditer(text))
    return tuple(starts)


@dataclass(frozen=True, slots=True)
class _DisplaySource:
    """How a file's text is rendered without moving any parse offset.

    ``decoded`` is false when the parse text is already the plain text, so span
    offsets are valid for display too. ``lines`` is empty when the file is
    compressed but its decoded text cannot be mapped line for line onto the
    parse text; the caller then shows the stored text instead.
    """

    decoded: bool
    lines: tuple[str, ...] = ()


def source_key(file_name: str, library: str | None) -> SourceKey:
    """Return the provider key for a source file."""
    return (unit_key(library or ""), unit_key(file_name))


class SourceTextProvider:
    def __init__(self, source_files: dict[SourceKey, Path]):
        self._source_files = dict(source_files)
        self._cache: dict[SourceKey, str] = {}
        self._lines_cache: dict[SourceKey, tuple[str, ...]] = {}
        self._line_starts_cache: dict[SourceKey, tuple[int, ...]] = {}
        self._display_cache: dict[SourceKey, _DisplaySource] = {}
        by_name: dict[str, list[SourceKey]] = {}
        for key in self._source_files:
            by_name.setdefault(key[1], []).append(key)
        self._unique_by_name = {name: keys[0] for name, keys in by_name.items() if len(keys) == 1}

    def _key(self, file_name: str, library: str | None) -> SourceKey | None:
        exact = source_key(file_name, library)
        if exact in self._source_files:
            return exact
        if library:
            return None
        return self._unique_by_name.get(unit_key(file_name))

    def file_path(self, file_name: str | None, *, library: str | None = None) -> Path | None:
        if file_name is None:
            return None
        key = self._key(file_name, library)
        if key is None:
            return None
        return self._source_files.get(key)

    def _text_for_key(self, key: SourceKey) -> str | None:
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        try:
            content = source_text_for_parse(self._source_files[key])
        except OSError:
            return None
        self._cache[key] = content
        return content

    def text(self, file_name: str | None, *, library: str | None = None) -> str | None:
        if file_name is None:
            return None
        key = self._key(file_name, library)
        if key is None:
            return None
        return self._text_for_key(key)

    def _display_source(self, key: SourceKey) -> _DisplaySource:
        """Return the decoded display shape of one file, computed once.

        Only marker-compressed files carry text the parser deliberately leaves
        as written, so every other file keeps span offsets for display.
        """
        cached = self._display_cache.get(key)
        if cached is not None:
            return cached
        parse_text = self._text_for_key(key)
        if parse_text is None or not is_compressed(parse_text):
            display = _DisplaySource(decoded=False)
        else:
            display = _DisplaySource(decoded=True, lines=self._decoded_lines(key, parse_text))
        self._display_cache[key] = display
        return display

    def _decoded_lines(self, key: SourceKey, parse_text: str) -> tuple[str, ...]:
        """Decoded lines, or ``()`` when they cannot be mapped onto the parse text."""
        try:
            decoded = load_source_text(self._source_files[key])
        except (OSError, ValueError):
            return ()
        decoded_lines = split_source_lines(decoded)
        if len(decoded_lines) != len(split_source_lines(parse_text)):
            # Line mapping is only safe while both texts have the same line
            # structure; otherwise an excerpt would name the wrong line.
            return ()
        return decoded_lines

    def _line_index_at(self, key: SourceKey, text: str, offset: int) -> int:
        starts = self._line_starts_cache.get(key)
        if starts is None:
            starts = _line_starts(text)
            self._line_starts_cache[key] = starts
        return max(0, bisect.bisect_right(starts, offset) - 1)

    def snippet(
        self,
        file_name: str | None,
        start: int | None,
        end: int | None,
        *,
        library: str | None = None,
    ) -> str | None:
        if file_name is None or start is None or end is None or end <= start:
            return None
        key = self._key(file_name, library)
        if key is None:
            return None
        text = self._text_for_key(key)
        if text is None or start < 0 or end > len(text):
            return None
        raw = text[start:end]
        display = self._display_source(key)
        if not display.decoded:
            return raw
        if not display.lines:
            return f"{raw}\n{DISPLAY_DECODING_UNAVAILABLE}"
        first_line = self._line_index_at(key, text, start)
        last_line = min(
            len(display.lines) - 1,
            max(first_line, self._line_index_at(key, text, end - 1)),
        )
        return "\n".join(display.lines[first_line : last_line + 1])

    def line_count(self, file_name: str | None, *, library: str | None = None) -> int | None:
        text = self.text(file_name, library=library)
        if text is None:
            return None
        if not text:
            return 0
        return len(split_source_lines(text))

    def lines(
        self,
        file_name: str | None,
        start_line: int,
        end_line: int,
        *,
        library: str | None = None,
    ) -> str | None:
        """Return display lines ``start_line``..``end_line`` inclusive."""
        if file_name is None:
            return None
        key = self._key(file_name, library)
        if key is None:
            return None
        all_lines = self._lines_cache.get(key)
        if all_lines is None:
            text = self._text_for_key(key)
            if text is None:
                return None
            all_lines = split_source_lines(text)
            self._lines_cache[key] = all_lines
        if not all_lines:  # pragma: no cover - split_source_lines always yields a line
            return ""
        start = max(1, start_line)
        end = min(len(all_lines), end_line)
        if start > end:
            return ""
        display = self._display_source(key)
        stored = "\n".join(all_lines[start - 1 : end])
        if not display.decoded:
            return stored
        if not display.lines:
            return f"{stored}\n{DISPLAY_DECODING_UNAVAILABLE}"
        return "\n".join(display.lines[start - 1 : end])

    def declaration_snippet(
        self,
        file_name: str | None,
        start: int | None,
        end: int | None,
        line: int | None,
        *,
        library: str | None = None,
    ) -> str | None:
        if file_name is None:
            return None
        snippet = self.snippet(file_name, start, end, library=library)
        if snippet is not None:
            return snippet
        if line is None:
            return None
        return self.lines(file_name, line, line, library=library)

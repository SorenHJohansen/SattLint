# pyright: reportPrivateUsage=false
"""Tests for the Change Review original-source provider.

The provider slices ``SourceSpan`` offsets out of the file text, so it must read
exactly the text the parser read. SattLine sources reach disk in three flavors
(byte-coded streams, marker-compressed text and plain Windows-1252), and only
the parse-faithful reader keeps offsets meaningful for all three.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sattlint.change_review import source as source_module
from sattlint.change_review.source import DISPLAY_DECODING_UNAVAILABLE, SourceTextProvider, source_key
from sattlint.parser_api import (
    SourceDocument,
    is_compressed,
    load_source_text,
    source_text_for_parse,
    split_source_lines,
)
from tests.helpers.source_encoding import COMPRESSED_SOURCE, COMPRESSED_SOURCE_DECODED, encode_coded_stream

pytestmark = pytest.mark.unit

_SOURCE = (
    '"SyntaxVersion"\r\n'
    '"Original file: ProviderFixture.s"\r\n'
    "\r\n"
    "PROGRAM ProviderFixture\r\n"
    "\r\n"
    "   (* Note on the Ø letter and the å sign *)\r\n"
    "\r\n"
    "   EQUATIONBLOCK B0 COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\r\n"
    "      Value = 1;\r\n"
    "\r\n"
    "ENDDEF (*BasePicture*);\r\n"
)


def _coded_text() -> str:
    return _SOURCE.replace("Ø", "O").replace("å", "a")


def test_provider_reads_plain_windows_1252_text(tmp_path: Path):
    source_path = tmp_path / "ProviderFixture.s"
    source_path.write_bytes(_SOURCE.encode("cp1252"))

    provider = SourceTextProvider({source_key("ProviderFixture.s", None): source_path})

    assert provider.text("ProviderFixture.s") == _SOURCE
    assert provider.snippet("ProviderFixture.s", 0, len('"SyntaxVersion"')) == '"SyntaxVersion"'


def test_provider_reads_byte_coded_source_as_the_parser_does(tmp_path: Path):
    source_path = tmp_path / "ProviderFixture.x"
    source_path.write_bytes(encode_coded_stream(_coded_text()))

    provider = SourceTextProvider({source_key("ProviderFixture.x", None): source_path})

    text = provider.text("ProviderFixture.x")
    assert text == source_text_for_parse(source_path)
    assert text is not None
    assert "Value = 1;" in text


def test_provider_keeps_offsets_aligned_with_the_parse_text(tmp_path: Path):
    source_path = tmp_path / "ProviderFixture.x"
    source_path.write_bytes(encode_coded_stream(_coded_text()))
    parse_text = source_text_for_parse(source_path)
    start = parse_text.index("Value = 1;")
    end = start + len("Value = 1;")

    provider = SourceTextProvider({source_key("ProviderFixture.x", None): source_path})

    assert provider.snippet("ProviderFixture.x", start, end) == "Value = 1;"
    assert provider.lines("ProviderFixture.x", 9, 9) == "      Value = 1;"


def test_provider_distinguishes_same_named_files_in_different_libraries(tmp_path: Path):
    first = tmp_path / "First" / "Shared.s"
    second = tmp_path / "Second" / "Shared.s"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text("first", encoding="cp1252")
    second.write_text("second", encoding="cp1252")
    provider = SourceTextProvider(
        {
            source_key("Shared.s", "FirstLib"): first,
            source_key("Shared.s", "SecondLib"): second,
        }
    )

    assert provider.text("Shared.s", library="FirstLib") == "first"
    assert provider.text("Shared.s", library="SecondLib") == "second"
    # The bare name is ambiguous, so it does not guess.
    assert provider.text("Shared.s") is None


def test_provider_returns_none_for_unreadable_file(tmp_path: Path):
    provider = SourceTextProvider({source_key("Missing.s", None): tmp_path / "Missing.s"})

    assert provider.text("Missing.s") is None
    assert provider.lines("Missing.s", 1, 1) is None
    display = provider._display_source(source_key("Missing.s", None))
    assert display.document is None
    assert display.decoded is False


def _identity_source_document(text: str) -> SourceDocument:
    return SourceDocument.identity(text)


def test_identity_compressed_document_keeps_the_stored_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _path, provider = _compressed_provider(tmp_path)
    parse_text = provider.text("CompressedFixture.s")
    assert parse_text is not None
    monkeypatch.setattr(source_module, "preprocess_source", _identity_source_document)

    assert provider.snippet("CompressedFixture.s", 0, 6) == parse_text[0:6]


def test_repeated_line_reads_decode_the_file_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source_path = tmp_path / "Repeated.s"
    source_path.write_bytes(_SOURCE.encode("windows-1252"))
    calls: list[Path] = []

    def _counting_read(path: Path) -> str:
        calls.append(path)
        return source_text_for_parse(path)

    monkeypatch.setattr("sattlint.change_review.source.source_text_for_parse", _counting_read)
    provider = SourceTextProvider({source_key("Repeated.s", None): source_path})

    first = provider.lines("Repeated.s", 8, 9)
    second = provider.lines("Repeated.s", 9, 9)

    assert first is not None and "EQUATIONBLOCK B0" in first
    assert second == "      Value = 1;"
    assert calls == [source_path]


def _provider(tmp_path: Path, text: str) -> SourceTextProvider:
    path = tmp_path / "Unit.s"
    path.write_bytes(text.encode("windows-1252"))
    return SourceTextProvider({source_key("Unit.s", None): path})


def test_lines_split_on_crlf_lf_and_lone_cr(tmp_path: Path) -> None:
    provider = _provider(tmp_path, "a\r\nb\rc\nd")

    assert provider.lines("Unit.s", 1, 1) == "a"
    assert provider.lines("Unit.s", 2, 2) == "b"
    assert provider.lines("Unit.s", 3, 3) == "c"
    assert provider.lines("Unit.s", 4, 4) == "d"
    assert provider.lines("Unit.s", 1, 4) == "a\nb\nc\nd"
    assert provider.line_count("Unit.s") == 4


def test_lines_keep_form_feed_inside_one_line(tmp_path: Path) -> None:
    provider = _provider(tmp_path, "a\x0cb\nc")

    assert provider.lines("Unit.s", 1, 1) == "a\x0cb"
    assert provider.lines("Unit.s", 2, 2) == "c"


def test_empty_and_out_of_range_snippets_return_none(tmp_path: Path) -> None:
    provider = _provider(tmp_path, "a\nb")

    assert provider.snippet("Unit.s", None, 2) is None
    assert provider.snippet("Unit.s", 0, None) is None
    assert provider.snippet("Unit.s", 1, 1) is None
    assert provider.snippet("Unit.s", 2, 1) is None
    assert provider.snippet("Unit.s", -1, 1) is None
    assert provider.snippet("Unit.s", 0, 10) is None


def _compressed_provider(tmp_path: Path) -> tuple[Path, SourceTextProvider]:
    path = tmp_path / "CompressedFixture.s"
    path.write_bytes(COMPRESSED_SOURCE.encode("windows-1252"))
    return path, SourceTextProvider({source_key("CompressedFixture.s", None): path})


def test_compressed_fixture_decodes_with_the_same_line_count(tmp_path: Path) -> None:
    path, provider = _compressed_provider(tmp_path)

    parse_text = provider.text("CompressedFixture.s")
    assert parse_text is not None
    assert is_compressed(parse_text)
    assert "#20" in parse_text
    display_text = load_source_text(path)

    assert len(split_source_lines(display_text)) == len(split_source_lines(parse_text))
    assert display_text == COMPRESSED_SOURCE_DECODED
    assert provider.line_count("CompressedFixture.s") == len(split_source_lines(parse_text))


def test_lines_show_decoded_text_for_a_compressed_source(tmp_path: Path) -> None:
    _path, provider = _compressed_provider(tmp_path)

    assert provider.lines("CompressedFixture.s", 10, 10) == "   EQUATIONBLOCK B0 COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :"
    assert provider.lines("CompressedFixture.s", 11, 11) == "      Value = 1;"
    whole = provider.lines("CompressedFixture.s", 1, 13)
    assert whole is not None
    assert "#" not in whole


def test_snippet_maps_a_compressed_span_onto_decoded_lines(tmp_path: Path) -> None:
    _path, provider = _compressed_provider(tmp_path)
    parse_text = provider.text("CompressedFixture.s")
    assert parse_text is not None
    start = parse_text.index("Value = 1;")
    end = start + len("Value = 1;")

    assert provider.snippet("CompressedFixture.s", start, end) == "      Value = 1;"


def _mismatched_source_document(_text: str) -> SourceDocument:
    return SourceDocument("abcdef", "ab\ncd", (0, 1, 2, 3, 4))


def test_lines_show_stored_text_when_decoded_lines_disagree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(source_module, "preprocess_source", _mismatched_source_document)
    _path, provider = _compressed_provider(tmp_path)

    stored = provider.lines("CompressedFixture.s", 10, 10)

    assert stored is not None
    assert stored.startswith("   #20 B0")
    assert stored.endswith(DISPLAY_DECODING_UNAVAILABLE)


def test_snippet_marks_an_unmappable_decoded_span(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(source_module, "preprocess_source", _mismatched_source_document)
    _path, provider = _compressed_provider(tmp_path)
    parse_text = provider.text("CompressedFixture.s")
    assert parse_text is not None
    start = parse_text.index("Value = 1;")

    snippet = provider.snippet("CompressedFixture.s", start, start + len("Value = 1;"))

    assert snippet is not None
    assert snippet.startswith("Value = 1;")
    assert snippet.endswith(DISPLAY_DECODING_UNAVAILABLE)


def test_lines_show_stored_text_when_decoding_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(_text: str) -> SourceDocument:
        raise ValueError("malformed compressed source")

    monkeypatch.setattr(source_module, "preprocess_source", _raise)
    _path, provider = _compressed_provider(tmp_path)

    stored = provider.lines("CompressedFixture.s", 11, 11)

    assert stored == f"      Value = 1;\n{DISPLAY_DECODING_UNAVAILABLE}"


def test_plain_source_rendering_does_not_need_the_decoder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(_text: str) -> SourceDocument:
        raise AssertionError("plain text must not be decoded twice")

    monkeypatch.setattr(source_module, "preprocess_source", _unexpected)
    provider = _provider(tmp_path, "Value = 1;\nNext = 2;")

    assert provider.lines("Unit.s", 1, 2) == "Value = 1;\nNext = 2;"
    assert provider.snippet("Unit.s", 0, len("Value = 1;")) == "Value = 1;"

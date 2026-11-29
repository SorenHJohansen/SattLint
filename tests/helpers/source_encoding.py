"""Builders for the on-disk source flavors a SattLine file can carry.

The parser reads plain Windows-1252 text, byte-coded streams, and
marker-compressed text. A test that needs a non-plain flavor builds it here so
the framing bytes live in one place.

The coded layout is the parser's documented framing: a five-byte header line,
then 100-byte blocks terminated by CRLF, where each stored byte is the plain
byte XOR a running key. The key keeps only seven bits, so coded fixtures stay
ASCII. A marker-compressed fixture replaces keywords with the scanner's
``#`` codes; markers are single tokens, so the decoded text keeps the original
line structure.
"""

from __future__ import annotations

_CODED_BLOCK_BYTES = 100
_CODED_HEADER = b"\x80 3.1\r\n"
_CODED_SYNC_BYTE = 0x01
#: Bit 7 of a stored byte carries no information: the decoder masks it off. The
#: writer uses it to keep a payload byte from being mistaken for a sync byte.
_CODED_BIT7 = 0x80
#: Padding past the final line terminator is dropped by the decoder. A space
#: never decodes back to a CR, so padding cannot extend the payload.
_CODED_PAD_CHARACTER = " "


def encode_coded_stream(text: str) -> bytes:
    """Encode *text* as a byte-coded SattLine stream."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
    if not lines.endswith("\r\n"):
        lines += "\r\n"

    payload = bytearray()
    key_index = 0
    for start in range(0, len(lines), _CODED_BLOCK_BYTES):
        chunk = lines[start : start + _CODED_BLOCK_BYTES]
        block = bytearray()
        for character in chunk:
            key = (7 * key_index + 8) % 128
            stored = (ord(character) & 0x7F) ^ key
            if stored == _CODED_SYNC_BYTE:
                stored |= _CODED_BIT7
            block.append(stored)
            key_index += 1
        block.extend(
            (ord(_CODED_PAD_CHARACTER) & 0x7F) ^ ((7 * index + 8) % 128)
            for index in range(key_index, key_index + (_CODED_BLOCK_BYTES - len(chunk)))
        )
        payload.extend(block)
        payload.extend(b"\r\n")
    return _CODED_HEADER + bytes(payload)


#: A marker-compressed source. ``#84`` is the marker for ``ModuleCode``, ``#20``
#: for ``EQUATIONBLOCK`` and ``#71`` for ``MODULEDEFINITION``. The header ends
#: with the ``C`` flag that marks the file compressed, which is authoritative.
COMPRESSED_SOURCE = (
    '"Syntax version 2.23, date: 2026-11-29-10:00:00.000 C"\n'
    '"Original file date: ---"\n'
    '"Program date: 2026-11-29-10:00:00.000, name: CompressedFixture"\n'
    "\n"
    "BasePicture Invocation\n"
    "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
    "    ) : #71 DateCode_ 1\n"
    "\n"
    "#84\n"
    "   #20 B0 COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      Value = 1;\n"
    "\n"
    "#85 (*BasePicture*);\n"
)

#: The same source decoded, line for line.
COMPRESSED_SOURCE_DECODED = (
    COMPRESSED_SOURCE.replace("#84", "ModuleCode")
    .replace("#20", "EQUATIONBLOCK")
    .replace("#71", "MODULEDEFINITION")
    .replace("#85", "ENDDEF")
)

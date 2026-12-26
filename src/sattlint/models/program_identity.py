"""Resolve the unit name a parsed base picture stands for."""

from __future__ import annotations

from sattlint.parser_api import BasePicture

from ..utils.casefolding import identifier_equal

#: The grammar keyword the parser stores in ``header.name`` for a picture.
_BASEPICTURE_KEYWORD = "basepicture"


def program_identity(bp: BasePicture) -> str:
    """Return the program name a base picture stands for.

    A loaded program carries its name in ``program_name``. A single-file parse
    leaves it unset and keeps the keyword ``BasePicture`` in ``header.name``;
    hand-built pictures may instead name the header directly.
    """
    if bp.program_name:
        return bp.program_name
    header_name = bp.header.name
    if header_name and not identifier_equal(header_name, _BASEPICTURE_KEYWORD):
        return header_name
    return bp.name or header_name


__all__ = ["program_identity"]

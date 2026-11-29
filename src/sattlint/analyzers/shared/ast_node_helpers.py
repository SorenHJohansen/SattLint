from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from sattlint.parser_api import IfStmt


def sequence_as_list(node: object) -> list[object]:
    """Return a list for a list or tuple value, or an empty list otherwise."""
    if isinstance(node, list | tuple):
        return list(cast(Sequence[object], node))
    return []


def if_branches(node: object) -> list[tuple[object, list[object]]]:
    if isinstance(node, IfStmt):
        return [(cast(object, cond), list(body)) for cond, body in node.branches]
    return []


def if_else_block(node: object) -> list[object] | None:
    if isinstance(node, IfStmt):
        return list(node.else_block) if node.else_block is not None else None
    return None

"""Compatibility shim: the statement traversal moved to :mod:`sattlint.core.string_inference`."""

from __future__ import annotations

from sattlint.core.string_inference.statement_sites import (
    BlockKind,
    StatementSite,
    if_branches,
    if_else_block,
    iter_nested_statement_sites,
    iter_statement_sites,
)

__all__ = [
    "BlockKind",
    "StatementSite",
    "if_branches",
    "if_else_block",
    "iter_nested_statement_sites",
    "iter_statement_sites",
]

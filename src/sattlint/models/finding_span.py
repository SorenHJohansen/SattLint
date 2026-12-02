"""A source position a finding can carry, shared by every issue model.

An analyzer report has two issue models: the framework :class:`Issue` and the
variable issue records. Both expose this value through the common finding
contract, so the finding extraction reads one position shape instead of probing
each issue type.
"""

from __future__ import annotations

from dataclasses import dataclass

from sattlint.parser_api import SourceSpan

__all__ = ["FindingSpan", "span_from_parser"]


@dataclass(frozen=True, slots=True)
class FindingSpan:
    """A one-based source position, with an optional end line.

    A finding that names no single source site, such as a verdict about a whole
    module, carries no span at all. That is deliberate: a missing position is
    honest, while a position guessed from a message is not.
    """

    line: int
    column: int | None = None
    end_line: int | None = None


def span_from_parser(span: SourceSpan | None) -> FindingSpan | None:
    """The finding span a parser source range starts at, or ``None``.

    The parser records the range's start line and column and its character
    offsets, not its last line, so ``end_line`` stays unset. A statement the
    parser left without a span yields no position rather than an inferred one.
    """
    if span is None:
        return None
    return FindingSpan(line=span.line, column=span.column)

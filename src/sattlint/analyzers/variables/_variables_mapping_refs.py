"""Helpers for extracting variable references from parameter mappings."""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from sattlint.parser_api import ParameterMapping, Variable, VarRef

type AliasLink = tuple[Variable, Variable, str]


class AliasLinks(list[AliasLink]):
    """Alias link list that stores each declaration link once per run."""

    def __init__(self) -> None:
        super().__init__()
        self._seen: set[tuple[int, int, str]] = set()

    def append(self, link: AliasLink) -> None:
        key = (id(link[0]), id(link[1]), link[2])
        if key in self._seen:
            return
        self._seen.add(key)
        super().append(link)

    def clear(self) -> None:
        super().clear()
        self._seen.clear()


def var_ref_text(value: object) -> str | None:
    if isinstance(value, VarRef):
        return value.name or None
    if isinstance(value, str):
        return value
    return None


def mapping_source_ref(pm: ParameterMapping) -> str | None:
    return var_ref_text(pm.source)


def mapping_target_ref(pm: ParameterMapping) -> str | None:
    return var_ref_text(pm.target)


def ordered_alias_links(links: Sequence[AliasLink]) -> Iterator[AliasLink]:
    """Yield alias links deepest first, so one pass reaches every ancestor.

    A link copies usage from its second variable (the mapped parameter) to its
    first (the mapping source). A link whose source is itself a mapped
    parameter must run after the links that fill that parameter; otherwise the
    outermost variable sees only the usage a shallower hop produced. Links that
    would revisit a variable in the same chain are skipped, which keeps
    recursive mappings finite.
    """

    indexed: list[AliasLink] = []
    by_parent: dict[int, list[AliasLink]] = {}
    seen_links: set[tuple[int, int, str]] = set()
    for link in links:
        # Repeated instances of one module type build the same declaration
        # link over and over. Copying its usage once is enough; duplicates only
        # repeat the whole usage merge.
        link_key = (id(link[0]), id(link[1]), link[2])
        if link_key in seen_links:
            continue
        seen_links.add(link_key)
        indexed.append(link)
        by_parent.setdefault(id(link[0]), []).append(link)

    settled: set[int] = set()
    visiting: set[int] = set()

    def _settle(variable: Variable) -> Iterator[AliasLink]:
        variable_id = id(variable)
        if variable_id in visiting or variable_id in settled:
            return
        visiting.add(variable_id)
        try:
            for link in by_parent.get(variable_id, ()):
                yield from _settle(link[1])
                yield link
        finally:
            visiting.discard(variable_id)
        settled.add(variable_id)

    for link in indexed:
        yield from _settle(link[0])


__all__ = [
    "AliasLink",
    "AliasLinks",
    "mapping_source_ref",
    "mapping_target_ref",
    "ordered_alias_links",
    "var_ref_text",
]

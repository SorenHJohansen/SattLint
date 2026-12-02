"""Shared builder for name-keyed module-type definition indexes.

Every analyzer that resolves a module-type instance needs the same first step:
bucket definitions by the language identity of their declared name. The
consumers differ only in which definitions they admit (the analyzed picture, the
project graph, or a caller-supplied candidate set) and whether a definition that
is present in more than one source is kept twice. Keeping that bucketing in one
place keeps the identity rule and the ordering identical everywhere.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from sattlint.parser_api import BasePicture, ModuleTypeDef

from ..utils.casefolding import identifier_key
from .common import dedupe_moduletype_defs

if TYPE_CHECKING:
    from ..models.project_graph import ProjectGraph


def build_moduletype_index(
    base_picture: BasePicture | None,
    graph: ProjectGraph | None,
    *,
    include_graph: bool = True,
    libraries: Iterable[str] | None = None,
    candidates: Iterable[ModuleTypeDef] | None = None,
    dedupe_artifacts: bool = True,
) -> dict[str, list[ModuleTypeDef]]:
    """Bucket module-type definitions by the language identity of their name.

    Candidates are collected in a fixed order: the analyzed picture's own
    definitions first, then the project graph's definitions in graph order.
    ``candidates`` replaces that collection when a consumer needs a different
    source, such as walking every picture in the graph instead of the graph's
    flat definition map. ``libraries`` keeps only definitions declared by one of
    the named libraries. Buckets and their entries keep candidate order, so the
    first entry for a name is the same definition a consumer saw before.

    ``dedupe_artifacts`` drops repeated definitions that share a name, library,
    and file. Two definitions with the same name but a different library or file
    remain separate entries, and names that differ only by Unicode case folding
    (``Straße`` and ``STRASSE``) remain separate keys.
    """
    collected: list[ModuleTypeDef]
    if candidates is None:
        collected = []
        if base_picture is not None:
            collected.extend(base_picture.moduletype_defs)
        if include_graph and graph is not None:
            collected.extend(graph.moduletype_defs.values())
    else:
        collected = list(candidates)

    if libraries is not None:
        library_keys = {identifier_key(library) for library in libraries}
        collected = [
            moduletype for moduletype in collected if identifier_key(moduletype.origin_lib or "") in library_keys
        ]

    if dedupe_artifacts:
        collected = dedupe_moduletype_defs(collected)

    index: dict[str, list[ModuleTypeDef]] = {}
    for moduletype in collected:
        index.setdefault(identifier_key(moduletype.name), []).append(moduletype)
    return index


__all__ = ["build_moduletype_index"]

"""Shared traversal of every module code block in a base picture."""

from __future__ import annotations

from collections.abc import Iterator
from collections.abc import Sequence as SequenceABC
from dataclasses import dataclass

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleCode,
    ModuleTypeDef,
    SingleModule,
)

from ._walk_utils import NestedModule, iter_nested_modules
from .target_origin import TargetOriginFilter


@dataclass(frozen=True, slots=True)
class ModuleCodeEntry:
    """One module code block, its module path, and the owning module type.

    The owning module type is ``None`` for the root and for ordinary nested
    modules. It is the target-origin node a filter decides on, and it stays
    attached to the nested modules of that type as well so a filtered walk can
    keep or drop the whole typedef subtree in one decision.
    """

    module_path: tuple[str, ...]
    modulecode: ModuleCode | None
    owning_moduletype: ModuleTypeDef | None = None


def build_modulecode_index(base_picture: BasePicture) -> tuple[ModuleCodeEntry, ...]:
    """Build every module code entry in ``iter_modulecodes`` order."""

    root_path = (base_picture.header.name,)
    entries = [ModuleCodeEntry(root_path, base_picture.modulecode)]
    entries.extend(_iter_nested_entries(base_picture.submodules, root_path, None))

    for moduletype in base_picture.moduletype_defs or ():
        path = (*root_path, f"TypeDef:{moduletype.name}")
        entries.append(ModuleCodeEntry(path, moduletype.modulecode, moduletype))
        entries.extend(_iter_nested_entries(moduletype.submodules, path, moduletype))

    return tuple(entries)


def iter_modulecode_entries(
    entries: SequenceABC[ModuleCodeEntry],
    *,
    moduletype_filter: TargetOriginFilter | None = None,
) -> Iterator[ModuleCodeEntry]:
    """Yield cached entries with the same order and module-type filter as ``iter_modulecodes``."""

    for entry in entries:
        owning_moduletype = entry.owning_moduletype
        if owning_moduletype is not None and moduletype_filter is not None and not moduletype_filter(owning_moduletype):
            continue
        yield entry


def iter_modulecodes(
    base_picture: BasePicture,
    *,
    moduletype_filter: TargetOriginFilter | None = None,
) -> Iterator[tuple[list[str], ModuleCode | None]]:
    """Yield (module_path, modulecode) for the root, nested modules, and target-origin moduletype defs."""

    for entry in iter_modulecode_entries(
        build_modulecode_index(base_picture),
        moduletype_filter=moduletype_filter,
    ):
        yield list(entry.module_path), entry.modulecode


def _iter_nested_entries(
    modules: SequenceABC[NestedModule] | None,
    module_path: tuple[str, ...],
    owning_moduletype: ModuleTypeDef | None,
) -> Iterator[ModuleCodeEntry]:
    for module, child_path in iter_nested_modules(modules, parent_path=module_path):
        if isinstance(module, SingleModule):
            yield ModuleCodeEntry(tuple(child_path), module.modulecode, owning_moduletype)
        elif isinstance(module, FrameModule):
            yield ModuleCodeEntry(tuple(child_path), getattr(module, "modulecode", None), owning_moduletype)


__all__ = [
    "ModuleCodeEntry",
    "build_modulecode_index",
    "iter_modulecode_entries",
    "iter_modulecodes",
]

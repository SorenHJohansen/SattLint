"""Map semantic changes to the SattLine sections that own their source."""

from __future__ import annotations

from dataclasses import dataclass

from ..utils.casefolding import identifier_key
from ._code_model import ModuleModel, RecordFieldOwner
from ._project_view import ReviewDefinition
from .loader import VersionSnapshot, version_definitions_by_key
from .semantic_diff import ChangeChange, ChangeKind
from .source import source_key

type ReviewGroupPath = tuple[str, ...]


@dataclass(frozen=True)
class ReviewChangeGroup:
    path: ReviewGroupPath
    symbol: str | None = None
    projected_only: bool = False


def _key(path: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(identifier_key(part) for part in path)


def _submodules(path: tuple[str, ...]) -> ReviewGroupPath:
    return tuple(part for name in path for part in ("Submodules", name))


class _VersionStructure:
    def __init__(self, version: VersionSnapshot) -> None:
        self._modules = {_key(module.module_path): module for module in version.code_model.modules}
        # Declarations are indexed both at their instance paths and relative
        # to their enclosing module type. Resolve both to the same owner.
        self._type_relative_modules: dict[tuple[str, ...], ModuleModel] = {}
        for path, module in self._modules.items():
            for depth in range(1, len(path)):
                ancestor = self._modules.get(path[:depth])
                if ancestor is not None and ancestor.type_definition is not None:
                    relative = (identifier_key(ancestor.type_definition), *path[depth:])
                    self._type_relative_modules.setdefault(relative, module)
        self._types = {identifier_key(name): name for name in version.code_model.type_definitions}
        self._definitions = {
            identifier_key(definition.canonical_path): definition
            for definition in version_definitions_by_key(version).values()
        }
        self._record_fields = version.code_model.record_fields
        self._module_groups: dict[tuple[str, ...], ReviewGroupPath] = {}
        self.fields = {field.key for field in self._record_fields.values()}
        self._declarations: set[tuple[tuple[str, ...], str, str]] | None = None
        self._submodules: set[tuple[str, ...]] | None = None

    @property
    def declarations(self) -> set[tuple[tuple[str, ...], str, str]]:
        if self._declarations is None:
            self._declarations = {
                self.declaration_key(definition)
                for definition in self._definitions.values()
                if definition.field_path is None
            }
        return self._declarations

    @property
    def submodules(self) -> set[tuple[str, ...]]:
        if self._submodules is None:
            self._submodules = {_key(self.submodule_groups(path)) for path in self._modules if len(path) > 1}
        return self._submodules

    def definition(self, symbol: str) -> ReviewDefinition | None:
        return self._definitions.get(identifier_key(symbol))

    def record_field(self, definition: ReviewDefinition) -> RecordFieldOwner | None:
        if definition.field_path is None or definition.source_file is None or definition.declaration_span is None:
            return None
        source = source_key(definition.source_file, definition.source_library)
        return self._record_fields.get((source, definition.declaration_span.start))

    def module_groups(self, path: tuple[str, ...]) -> ReviewGroupPath:
        if path not in self._module_groups:
            self._module_groups[path] = self._find_module_groups(path)
        return self._module_groups[path]

    def _find_module_groups(self, path: tuple[str, ...]) -> ReviewGroupPath:
        if not path:
            return ("Other changes",)
        keys = _key(path)
        for depth in range(len(path), 0, -1):
            module = self._modules.get(keys[:depth]) or self._type_relative_modules.get(keys[:depth])
            if module is not None and module.type_definition is not None:
                owner = ("Module types", f"Module type {module.type_definition}")
                return (*owner, *_submodules(path[depth:]))
        if keys[0] in self._types and keys[:1] not in self._modules:
            owner = ("Module types", f"Module type {self._types[keys[0]]}")
        else:
            owner = ("Base picture",)
        return (*owner, *_submodules(path[1:]))

    def submodule_groups(self, path: tuple[str, ...]) -> ReviewGroupPath:
        return (*self.module_groups(path[:-1]), "Submodules", path[-1])

    def declaration_key(self, definition: ReviewDefinition) -> tuple[tuple[str, ...], str, str]:
        owner = self.module_groups(definition.declaration_module_path)
        name = _declared_name(definition)
        return (_key(owner), definition.kind, identifier_key(name))

    def module_name(self, path: tuple[str, ...]) -> str | None:
        module = self._modules.get(_key(path))
        if module is not None:
            return module.name
        return path[-1] if path else None


def _declared_name(definition: ReviewDefinition) -> str:
    owner = ".".join(definition.declaration_module_path)
    return definition.canonical_path[len(owner) + 1 :] if owner else definition.canonical_path


def group_changes(
    official: VersionSnapshot, draft: VersionSnapshot, changes: tuple[ChangeChange, ...]
) -> tuple[ReviewChangeGroup, ...]:
    """Keep the original change numbering while identifying each change's owner."""
    if not changes:
        return ()
    before, after = _VersionStructure(official), _VersionStructure(draft)
    record_libraries: dict[str, set[str]] = {}
    authored_fields = {
        field.owner.key for version in (official, draft) for field in version.code_model.declared_record_fields
    }
    for library, record, _field in before.fields | after.fields | authored_fields:
        record_libraries.setdefault(record, set()).add(library)

    def record_group(field: RecordFieldOwner, *, projected_only: bool = False) -> ReviewChangeGroup:
        label = f"Record {field.record}"
        if len(record_libraries[identifier_key(field.record)]) > 1 and field.library:
            label += f" ({field.library})"
        return ReviewChangeGroup(("Records", label), symbol=field.field, projected_only=projected_only)

    groups: list[ReviewChangeGroup] = []
    for change in changes:
        if change.record_field is not None:
            groups.append(record_group(change.record_field))
            continue
        removed = change.kind is ChangeKind.REMOVED
        preferred, other = (before, after) if removed else (after, before)
        membership_change = change.kind in {ChangeKind.ADDED, ChangeKind.REMOVED}
        definition_change = change.kind is ChangeKind.DECLARATION_CHANGED or (
            membership_change and change.detail.startswith("Symbol ")
        )
        if definition_change:
            definition = preferred.definition(change.symbol)
            if definition is not None:
                field = preferred.record_field(definition)
                previous = other.definition(change.symbol)
                previous_field = other.record_field(previous) if previous is not None else None
                if field is not None and (
                    (previous_field is not None and field.key == previous_field.key) or field.key not in other.fields
                ):
                    groups.append(record_group(field, projected_only=field.key in authored_fields))
                    continue
                section = "Module parameters" if definition.kind == "parameter" else "Local variables"
                groups.append(
                    ReviewChangeGroup(
                        (*preferred.module_groups(change.module_path), section),
                        symbol=_declared_name(definition),
                        projected_only=definition.field_path is not None
                        or (membership_change and preferred.declaration_key(definition) in other.declarations),
                    )
                )
                continue
        module_membership = membership_change and change.detail in {"Module added", "Module removed"}
        if len(change.module_path) > 1 and (change.kind is ChangeKind.CONNECTION_CHANGED or module_membership):
            path = preferred.submodule_groups(change.module_path)
            groups.append(
                ReviewChangeGroup(
                    path,
                    symbol=change.module_path[-1],
                    projected_only=module_membership and _key(path) in other.submodules,
                )
            )
            continue
        owner = preferred.module_groups(change.module_path)
        if change.kind is ChangeKind.GRAPH_OBJECT_CHANGED:
            path = (*owner, "GraphObjects")
        elif change.block_name is not None:
            block = "Sequence" if change.block_kind == "sequence" else "Equation block"
            path = (*owner, "ModuleCode", f"{block} {change.block_name}")
        elif change.sequence_name is not None:
            path = (*owner, "ModuleCode", f"Sequence {change.sequence_name}")
        elif change.kind in {ChangeKind.CALL_CHANGED, ChangeKind.DEPENDENCY_CHANGED}:
            path = (*owner, "ModuleCode", "Calls and dependencies")
        else:
            path = owner
        groups.append(ReviewChangeGroup(path, symbol=preferred.module_name(change.module_path)))
    return tuple(groups)

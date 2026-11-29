"""Internal semantic snapshot model types and query helpers.

The model types (``SymbolDefinition``, ``SymbolReference``,
``ReferenceOccurrence``, and the frozen ``SemanticSnapshot`` base) and the
query facade live together here: they form one cohesive snapshot model with a
single import boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sattlint.parser_api import BasePicture, ModuleTypeDef, SourceSpan

from ..models.project_graph import ProjectGraph
from ..resolution import CanonicalPathKey, CanonicalSymbolTable, TypeGraph
from ..utils.casefolding import identifier_key
from ._semantic_helpers import (
    SourceFileKey,
    cf,
    identifier_contains_column,
    reference_file_key,
)
from .call_signatures import CallSignatureOccurrence

__all__ = [
    "ReferenceOccurrence",
    "SemanticSnapshot",
    "SymbolDefinition",
    "SymbolReference",
]


@dataclass(frozen=True, slots=True)
class SymbolDefinition:
    canonical_path: str
    kind: str
    datatype: str | None
    declaration_module_path: tuple[str, ...]
    display_module_path: tuple[str, ...]
    field_path: str | None = None
    source_file: str | None = None
    source_library: str | None = None
    declaration_span: SourceSpan | None = None
    initializer: str | None = None
    modifiers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SymbolReference:
    canonical_path: str
    source_file: str | None
    source_library: str | None
    line: int
    column: int
    length: int
    text: str


@dataclass(frozen=True, slots=True)
class _ReferenceOccurrence:
    line: int
    column: int
    text: str
    source_file: str | None
    source_library: str | None
    segment_texts: tuple[str, ...]
    definition_keys: tuple[tuple[str, ...], ...]

    def matches(self, line: int, column: int) -> bool:
        return self.line == line and identifier_contains_column(self.column, self.text, column)

    def definition_key_for_column(self, column: int) -> tuple[str, ...]:
        current_column = self.column
        for segment_text, definition_key in zip(self.segment_texts, self.definition_keys, strict=False):
            segment_end = current_column + len(segment_text) - 1
            if current_column <= column <= segment_end:
                return definition_key
            current_column = segment_end + 2
        return self.definition_keys[-1]

    def reference_for_definition_key(self, definition_key: tuple[str, ...]) -> SymbolReference | None:
        current_column = self.column
        for segment_text, candidate_key in zip(self.segment_texts, self.definition_keys, strict=False):
            if candidate_key == definition_key:
                return SymbolReference(
                    canonical_path=".".join(definition_key),
                    source_file=self.source_file,
                    source_library=self.source_library,
                    line=self.line,
                    column=current_column,
                    length=len(segment_text),
                    text=segment_text,
                )
            current_column += len(segment_text) + 1
        return None


ReferenceOccurrence = _ReferenceOccurrence

DefinitionKey = CanonicalPathKey
ReferencesByFile = dict[SourceFileKey, tuple[ReferenceOccurrence, ...]]
ReferencesByDefinitionKey = dict[DefinitionKey, tuple[SymbolReference, ...]]


def _moduletype_index_factory() -> dict[str, list[ModuleTypeDef]]:
    return {}


def _references_by_definition_key_factory() -> ReferencesByDefinitionKey:
    return {}


def _references_by_source_factory() -> ReferencesByFile:
    return {}


def _symbol_definition_map_factory() -> dict[DefinitionKey, SymbolDefinition]:
    return {}


@dataclass(frozen=True, slots=True)
class SemanticSnapshot:
    """Frozen query facade over semantic indexes.

    The container itself is immutable, but nested helper structures such as
    `symbol_table` and `type_graph` are build artifacts that callers should
    treat as read-only after construction.
    """

    workspace_root: Path
    entry_file: Path
    base_picture: BasePicture
    project_graph: ProjectGraph
    symbol_table: CanonicalSymbolTable
    type_graph: TypeGraph
    definitions: tuple[SymbolDefinition, ...]
    call_signatures: tuple[CallSignatureOccurrence, ...] = ()
    _definitions_by_key: dict[DefinitionKey, SymbolDefinition] = field(
        default_factory=_symbol_definition_map_factory,
        repr=False,
        compare=False,
    )
    _moduletype_index: dict[str, list[ModuleTypeDef]] = field(
        default_factory=_moduletype_index_factory,
        repr=False,
        compare=False,
    )
    _references_by_source: ReferencesByFile = field(
        default_factory=_references_by_source_factory,
        repr=False,
        compare=False,
    )
    _references_by_definition_key: ReferencesByDefinitionKey = field(
        default_factory=_references_by_definition_key_factory,
        repr=False,
        compare=False,
    )

    @property
    def _references_by_file(self) -> dict[str, tuple[ReferenceOccurrence, ...]]:
        """Basename view of the reference index, merged across libraries.

        The authoritative index is library-qualified; this merge keeps the
        per-file consumers working where a single file is walked at a time.
        """
        merged: dict[str, list[ReferenceOccurrence]] = {}
        for (_library, name), occurrences in self._references_by_source.items():
            merged.setdefault(name, []).extend(occurrences)
        return {name: tuple(items) for name, items in merged.items()}

    def list_symbols(
        self, query: str = "", *, roots_only: bool = False, limit: int | None = None
    ) -> list[SymbolDefinition]:
        needle = identifier_key(query.strip()) if query.strip() else ""
        matches: list[SymbolDefinition] = []
        for definition in self.definitions:
            if roots_only and definition.field_path is not None:
                continue
            if needle and needle not in identifier_key(definition.canonical_path):
                continue
            matches.append(definition)
        if limit is not None:
            return matches[:limit]
        return matches

    def find_definitions(self, query: str, *, limit: int | None = None) -> list[SymbolDefinition]:
        raw = query.strip()
        if not raw:
            return []

        segments = tuple(segment for segment in raw.split(".") if segment)
        key = tuple(cf(segment) for segment in segments)

        direct = self._definitions_by_key.get(key)
        if direct is not None:
            return [direct]

        matches: list[tuple[int, int, SymbolDefinition]] = []
        for definition in self.definitions:
            definition_key = tuple(cf(segment) for segment in definition.canonical_path.split("."))
            if segments and definition_key[-len(key) :] == key:
                matches.append((len(key), len(definition_key), definition))
            elif len(key) == 1 and definition_key[-1] == key[0]:
                matches.append((1, len(definition_key), definition))

        matches.sort(key=lambda item: (-item[0], item[1], item[2].canonical_path.casefold()))
        results = [item[2] for item in matches]
        if limit is not None:
            return results[:limit]
        return results

    def find_definitions_at(
        self,
        source_file: Path | str,
        line: int,
        column: int,
        *,
        source_library: str | None = None,
    ) -> list[SymbolDefinition]:
        library_key = (
            identifier_key(source_library) if source_library is not None else self._library_key_for_source(source_file)
        )
        file_key = reference_file_key(source_file, library_key)
        if file_key is None:
            return []

        # The index is library-qualified, so a lookup can only reach occurrences
        # recorded for the queried library. Occurrences recorded without a known
        # library share one unqualified bucket, which is checked as a fallback.
        occurrences = [
            *self._references_by_source.get(file_key, ()),
            *(() if file_key[0] is None else self._references_by_source.get((None, file_key[1]), ())),
        ]

        matches: list[SymbolDefinition] = []
        seen: set[tuple[str, ...]] = set()
        for occurrence in occurrences:
            if not occurrence.matches(line, column):
                continue
            definition_key = occurrence.definition_key_for_column(column)
            definition = self._definitions_by_key.get(definition_key)
            root_definition_key = occurrence.definition_keys[0]
            if definition is None and definition_key != root_definition_key:
                definition = self._definitions_by_key.get(root_definition_key)
                definition_key = root_definition_key
            if definition is None or definition_key in seen:
                continue
            seen.add(definition_key)
            matches.append(definition)
        return matches

    def find_references_to(
        self,
        query: str | SymbolDefinition,
        *,
        limit: int | None = None,
    ) -> list[SymbolReference]:
        if isinstance(query, SymbolDefinition):
            definition_key = tuple(cf(segment) for segment in query.canonical_path.split("."))
        else:
            definitions = self.find_definitions(query, limit=1)
            if not definitions:
                return []
            definition_key = tuple(cf(segment) for segment in definitions[0].canonical_path.split("."))

        references = list(self._references_by_definition_key.get(definition_key, ()))
        if limit is not None:
            return references[:limit]
        return references

    def find_references_at(
        self,
        source_file: Path | str,
        line: int,
        column: int,
        *,
        source_library: str | None = None,
        limit: int | None = None,
    ) -> list[SymbolReference]:
        definitions = self.find_definitions_at(source_file, line, column, source_library=source_library)
        if not definitions:
            return []

        matches: list[SymbolReference] = []
        seen: set[tuple[str, str | None, str | None, int, int, int]] = set()
        for definition in definitions:
            for reference in self.find_references_to(definition):
                key = (
                    identifier_key(reference.canonical_path),
                    identifier_key(reference.source_file) if reference.source_file is not None else None,
                    identifier_key(reference.source_library) if reference.source_library is not None else None,
                    reference.line,
                    reference.column,
                    reference.length,
                )
                if key in seen:
                    continue
                seen.add(key)
                matches.append(reference)
                if limit is not None and len(matches) >= limit:
                    return matches
        return matches

    def to_snapshot_dict(self) -> dict[str, Any]:
        """Serialize symbol resolution state for invariant verification."""
        return {
            "entry_file": str(self.entry_file),
            "workspace_root": str(self.workspace_root),
            "definitions": [
                {
                    "canonical_path": d.canonical_path,
                    "kind": d.kind,
                    "datatype": d.datatype,
                    "declaration_module_path": list(d.declaration_module_path),
                    "display_module_path": list(d.display_module_path),
                    "field_path": d.field_path,
                    "source_file": d.source_file,
                    "source_library": d.source_library,
                }
                for d in self.definitions
            ],
            "call_signatures": [
                {
                    "name": c.name,
                    "call_kind": c.call_kind,
                    "module_path": list(c.module_path),
                    "source_file": c.source_file,
                    "source_library": c.source_library,
                }
                for c in self.call_signatures
            ],
        }

    def _library_key_for_source(self, source_path: Path | str) -> str:
        """The declared library for a source file, falling back to its directory.

        The loader records the library a program was loaded from, which can
        differ from the directory that holds the file. Prefer that declaration
        so a query and an occurrence agree about library identity.
        """
        source = Path(str(source_path))
        resolved = source.resolve()
        for known_path, library in self.project_graph.source_file_libraries.items():
            if known_path.resolve() == resolved:
                return identifier_key(library)
        return identifier_key(source.parent.name)

    def find_call_signatures(
        self,
        query: str = "",
        *,
        source_path: Path | str | None = None,
        limit: int | None = None,
    ) -> list[CallSignatureOccurrence]:
        needle = identifier_key(query.strip()) if query.strip() else ""
        library_key = None if source_path is None else self._library_key_for_source(source_path)
        file_key = reference_file_key(source_path, library_key) if source_path is not None else None

        matches: list[CallSignatureOccurrence] = []
        for occurrence in self.call_signatures:
            if needle and identifier_key(occurrence.name) != needle:
                continue
            if file_key is not None:
                occurrence_key = reference_file_key(occurrence.source_file, occurrence.source_library)
                if occurrence_key != file_key and occurrence_key != (None, file_key[1]):
                    continue
            matches.append(occurrence)
        if limit is not None:
            return matches[:limit]
        return matches

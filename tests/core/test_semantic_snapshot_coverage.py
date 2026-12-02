# pyright: reportPrivateUsage=false
"""Query-facade behavior for semantic snapshots.

The tests build small explicit indexes so every lookup rule (exact path,
suffix match, column ownership, file/library filters, limits, and dedupe)
can assert the record it returns.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sattlint.core._semantic_snapshot import (
    ReferenceOccurrence,
    SemanticSnapshot,
    SymbolDefinition,
    SymbolReference,
)
from sattlint.core.call_signatures import CallSignatureOccurrence, resolve_call_signature
from sattlint.core.semantic import load_source_snapshot
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import parse_source_text
from sattlint.resolution import CanonicalSymbolTable, TypeGraph
from sattlint.utils.casefolding import identifier_key
from tests.helpers.app_menus_support import VALID_SINGLE_FILE


def _definition(
    canonical_path: str,
    *,
    kind: str = "local",
    field_path: str | None = None,
) -> SymbolDefinition:
    segments = canonical_path.split(".")
    return SymbolDefinition(
        canonical_path=canonical_path,
        kind=kind,
        datatype="integer",
        declaration_module_path=tuple(segments[:-1]),
        display_module_path=tuple(segments[:-1]),
        field_path=field_path,
    )


def _key(canonical_path: str) -> tuple[str, ...]:
    return tuple(identifier_key(segment) for segment in canonical_path.split("."))


def _loaded(tmp_path: Path) -> SemanticSnapshot:
    entry_file = tmp_path / "Lib" / "Invocation.s"
    return load_source_snapshot(entry_file, VALID_SINGLE_FILE, workspace_root=tmp_path)


def _reference(
    canonical_path: str,
    *,
    line: int = 1,
    column: int = 1,
    length: int | None = None,
    source_file: str | None = "Invocation.s",
    source_library: str | None = "Lib",
) -> SymbolReference:
    return SymbolReference(
        canonical_path=canonical_path,
        source_file=source_file,
        source_library=source_library,
        line=line,
        column=column,
        length=len(canonical_path) if length is None else length,
        text=canonical_path,
    )


def test_list_symbols_filters_by_name_and_roots_only(tmp_path: Path) -> None:
    base = _loaded(tmp_path)
    root = _definition("Root.Alpha")
    leaf = _definition("Root.Alpha.Leaf", kind="field", field_path="Leaf")
    other = _definition("Root.Beta")
    snapshot = replace(base, definitions=(root, leaf, other))

    assert snapshot.list_symbols() == [root, leaf, other]
    assert snapshot.list_symbols("  ALPHA ") == [root, leaf]
    assert snapshot.list_symbols("missing") == []
    assert snapshot.list_symbols(roots_only=True) == [root, other]
    assert snapshot.list_symbols("alpha", limit=1) == [root]
    assert snapshot.list_symbols(limit=0) == []


def test_find_definitions_prefers_the_exact_path_then_ranks_suffix_matches(tmp_path: Path) -> None:
    base = _loaded(tmp_path)
    exact = _definition("Root.Alpha")
    longer = _definition("Other.Root.Alpha")
    nested = _definition("Root.Alpha.Leaf", kind="field", field_path="Leaf")
    snapshot = replace(
        base,
        definitions=(exact, longer, nested),
        _definitions_by_key={_key("Root.Alpha"): exact},
    )

    # The direct key hit wins over any suffix matches.
    assert snapshot.find_definitions("Root.Alpha") == [exact]
    # A suffix match reaches definitions in other modules, shortest path first.
    assert snapshot.find_definitions("Other.Root.Alpha") == [longer]
    assert snapshot.find_definitions("Alpha") == [exact, longer]
    assert snapshot.find_definitions("alpha", limit=1) == [exact]
    assert [item.canonical_path for item in snapshot.find_definitions("Leaf")] == ["Root.Alpha.Leaf"]


@pytest.mark.parametrize("query", ["", "   ", "."])
def test_find_definitions_ignores_an_empty_query(tmp_path: Path, query: str) -> None:
    assert _loaded(tmp_path).find_definitions(query) == []


def _occurrence_snapshot(tmp_path: Path) -> tuple[SemanticSnapshot, SymbolDefinition, SymbolDefinition]:
    base = _loaded(tmp_path)
    root = _definition("Rec")
    leaf = _definition("Rec.Leaf", kind="field", field_path="Leaf")
    root_key = _key("Rec")
    leaf_key = _key("Rec.Leaf")
    ghost_key = _key("Rec.Ghost")
    occurrences = (
        # Multi-segment reference; the dot column falls through to the leaf key.
        ReferenceOccurrence(
            line=3,
            column=5,
            text="Rec.Leaf",
            source_file="Main.s",
            source_library="Lib",
            segment_texts=("Rec", "Leaf"),
            definition_keys=(root_key, leaf_key),
        ),
        # The exact field key is unknown, so the lookup settles on the root key.
        ReferenceOccurrence(
            line=10,
            column=5,
            text="Rec.Ghost",
            source_file="Main.s",
            source_library="Lib",
            segment_texts=("Rec", "Ghost"),
            definition_keys=(root_key, ghost_key),
        ),
        # Neither key is defined; the location resolves to nothing.
        ReferenceOccurrence(
            line=20,
            column=5,
            text="Lost",
            source_file="Main.s",
            source_library="Lib",
            segment_texts=("Lost",),
            definition_keys=(_key("Lost"),),
        ),
        # Two occurrences at one location must not duplicate the definition.
        ReferenceOccurrence(
            line=30,
            column=5,
            text="Rec",
            source_file="Main.s",
            source_library="Lib",
            segment_texts=("Rec",),
            definition_keys=(root_key,),
        ),
        ReferenceOccurrence(
            line=30,
            column=5,
            text="Rec",
            source_file="Main.s",
            source_library="Lib",
            segment_texts=("Rec",),
            definition_keys=(root_key,),
        ),
    )
    snapshot = replace(
        base,
        definitions=(root, leaf),
        _definitions_by_key={root_key: root, leaf_key: leaf},
        _references_by_source={(identifier_key("Lib"), identifier_key("Main.s")): occurrences},
    )
    return snapshot, root, leaf


def test_find_definitions_at_resolves_the_segment_under_the_column(tmp_path: Path) -> None:
    snapshot, root, leaf = _occurrence_snapshot(tmp_path)
    source = tmp_path / "Lib" / "Main.s"

    assert snapshot.find_definitions_at(source, 3, 5) == [root]
    assert snapshot.find_definitions_at(source, 3, 9) == [leaf]
    # The separator column is not inside a segment, so the last segment wins.
    assert snapshot.find_definitions_at(source, 3, 8) == [leaf]


def test_find_definitions_at_skips_mismatched_and_unknown_occurrences(tmp_path: Path) -> None:
    snapshot, root, _leaf = _occurrence_snapshot(tmp_path)
    source = tmp_path / "Lib" / "Main.s"

    assert snapshot.find_definitions_at(source, 4, 5) == []
    # The written field has no definition; its root variable answers instead.
    assert snapshot.find_definitions_at(source, 10, 9) == [root]
    assert snapshot.find_definitions_at(source, 20, 5) == []
    assert snapshot.find_definitions_at(source, 30, 5) == [root]


def _call_occurrence(
    name: str,
    *,
    source_file: str = "A.s",
    source_library: str = "Lib1",
) -> CallSignatureOccurrence:
    signature = resolve_call_signature(name)
    assert signature is not None
    return CallSignatureOccurrence(
        name=name,
        call_kind="function",
        module_path=("Root",),
        source_file=source_file,
        source_library=source_library,
        signature=signature,
    )


def test_find_call_signatures_filters_by_name_file_and_limit(tmp_path: Path) -> None:
    base = _loaded(tmp_path)
    abs_call = _call_occurrence("ABS")
    sin_call = _call_occurrence("SIN", source_file="B.s", source_library="Lib2")
    snapshot = replace(base, call_signatures=(abs_call, sin_call))

    assert snapshot.find_call_signatures("abs") == [abs_call]
    assert snapshot.find_call_signatures("missing") == []
    assert snapshot.find_call_signatures(limit=1) == [abs_call]
    assert snapshot.find_call_signatures(source_path=tmp_path / "Lib1" / "A.s") == [abs_call]
    assert snapshot.find_call_signatures(source_path=tmp_path / "Lib2" / "B.s") == [sin_call]


def test_find_references_to_accepts_a_definition_or_a_query(tmp_path: Path) -> None:
    base = _loaded(tmp_path)
    definition = _definition("Root.Alpha")
    first = _reference("Root.Alpha", line=2)
    second = _reference("Root.Alpha", line=4, column=9)
    key = _key("Root.Alpha")
    snapshot = replace(
        base,
        definitions=(definition,),
        _definitions_by_key={key: definition},
        _references_by_definition_key={key: (first, second)},
    )

    assert snapshot.find_references_to(definition) == [first, second]
    assert snapshot.find_references_to("Root.Alpha") == [first, second]
    assert snapshot.find_references_to("missing") == []
    assert snapshot.find_references_to(definition, limit=1) == [first]


def test_find_references_at_dedupes_shared_references_and_honours_limit(tmp_path: Path) -> None:
    base = _loaded(tmp_path)
    root = _definition("Rec")
    other = _definition("Rec.Other")
    shared = _reference("Rec", line=7, column=5, length=3)
    distinct = _reference("Rec.Other", line=8, column=5, length=5)
    occurrences = (
        ReferenceOccurrence(
            line=7,
            column=5,
            text="Rec",
            source_file="Main.s",
            source_library="Lib",
            segment_texts=("Rec",),
            definition_keys=(_key("Rec"),),
        ),
        ReferenceOccurrence(
            line=7,
            column=5,
            text="Rec",
            source_file="Main.s",
            source_library="Lib",
            segment_texts=("Rec",),
            definition_keys=(_key("Rec.Other"),),
        ),
        ReferenceOccurrence(
            line=8,
            column=5,
            text="Rec.Other",
            source_file="Main.s",
            source_library="Lib",
            segment_texts=("Rec.Other",),
            definition_keys=(_key("Rec.Other"),),
        ),
    )
    snapshot = replace(
        base,
        definitions=(root, other),
        _definitions_by_key={_key("Rec"): root, _key("Rec.Other"): other},
        _references_by_source={(identifier_key("Lib"), identifier_key("Main.s")): occurrences},
        _references_by_definition_key={
            _key("Rec"): (shared, distinct),
            _key("Rec.Other"): (shared,),
        },
    )
    source = tmp_path / "Lib" / "Main.s"

    assert snapshot.find_references_at(source, 7, 5) == [shared, distinct]
    assert snapshot.find_references_at(source, 8, 5) == [shared]
    assert snapshot.find_references_at(source, 7, 5, limit=1) == [shared]
    assert snapshot.find_references_at(source, 99, 5) == []


def test_snapshot_without_prebuilt_indexes_answers_every_query(tmp_path: Path) -> None:
    base_picture = parse_source_text(VALID_SINGLE_FILE)
    snapshot = SemanticSnapshot(
        workspace_root=tmp_path,
        entry_file=tmp_path / "Invocation.s",
        base_picture=base_picture,
        project_graph=ProjectGraph(),
        symbol_table=CanonicalSymbolTable(),
        type_graph=TypeGraph.from_basepicture(base_picture),
        definitions=(),
    )
    source = tmp_path / "Lib" / "Invocation.s"

    assert snapshot._references_by_file == {}
    assert snapshot.list_symbols() == []
    assert snapshot.find_definitions("Invocation") == []
    assert snapshot.find_definitions_at(source, 1, 1) == []
    assert snapshot.find_references_to("Invocation") == []
    assert snapshot.find_references_at(source, 1, 1) == []
    assert snapshot.find_call_signatures() == []


def test_reference_occurrence_maps_columns_back_to_segments() -> None:
    occurrence = ReferenceOccurrence(
        line=1,
        column=1,
        text="Rec.Leaf",
        source_file="Main.s",
        source_library="Lib",
        segment_texts=("Rec", "Leaf"),
        definition_keys=(("rec",), ("rec", "leaf")),
    )

    assert occurrence.definition_key_for_column(1) == ("rec",)
    assert occurrence.definition_key_for_column(4) == ("rec", "leaf")
    assert occurrence.definition_key_for_column(5) == ("rec", "leaf")

    reference = occurrence.reference_for_definition_key(("rec", "leaf"))
    assert reference is not None
    assert (reference.column, reference.length, reference.text) == (5, 4, "Leaf")
    assert occurrence.reference_for_definition_key(("missing",)) is None

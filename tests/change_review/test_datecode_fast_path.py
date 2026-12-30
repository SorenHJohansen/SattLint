"""Datecode-backed declaration reuse and fallback tests for Change Review."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from sattlint.change_review import (
    ChangeChange,
    ChangeKind,
    ReviewWorkCounts,
    VersionSnapshot,
    compute_semantic_diff,
    generate_change_review,
    review_work,
)
from sattlint.change_review import _declaration_revisions as revision_facts_module
from sattlint.change_review import loader as loader_module
from sattlint.change_review import semantic_diff as semantic_diff_module
from sattlint.change_review._code_model import ModuleModel
from sattlint.change_review._declaration_revisions import DeclarationRevisionIndex
from sattlint.change_review._project_view import ProjectVersionView, ReviewDefinition
from sattlint.change_review.loader import clear_review_cache
from sattlint.parser_api import (
    DatecodeConflictState,
    DatecodePresence,
    DeclarationKind,
    DeclarationRevision,
    DeclarationRevisionInventory,
    RevisionComparisonStatus,
    RevisionFallbackReason,
    RevisionUnitContext,
    SattLineProgram,
    SattLineProject,
    UnitKind,
    compare_declaration_revisions,
    parse_source_text,
)
from sattlint.utils.casefolding import identifier_key
from tests.helpers.change_review_support import (
    CONNECTION_PROGRAM,
    DRAFT_PROGRAM,
    FORMATTED_PROGRAM,
    FUNCTION_BLOCK_DRAFT,
    FUNCTION_BLOCK_OFFICIAL,
    OFFICIAL_PROGRAM,
    RECORD_FIELD_PROGRAM,
    build_cfg,
    load_pair,
    write_project,
)

pytestmark = pytest.mark.unit

GRAPH_PROGRAM = OFFICIAL_PROGRAM.replace(
    "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\nModuleCode\n",
    "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "GraphObjects :\n"
    "   RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n"
    "      OutlineColour : Colour0 = 5\n"
    "ModuleCode\n",
)

MODULE_TYPE_GRAPH_PROGRAM = RECORD_FIELD_PROGRAM.replace(
    "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n   ModuleCode\n",
    "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "   GraphObjects :\n"
    "      RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n"
    "         OutlineColour : Colour0 = 5\n"
    "   ModuleCode\n",
)

PARENT_BODY_PROGRAM = FUNCTION_BLOCK_OFFICIAL.replace(
    "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n\nENDDEF (*BasePicture*);",
    "ModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
    "ModuleCode\n"
    "   EQUATIONBLOCK Root COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      StartCmd = False;\n\n"
    "ENDDEF (*BasePicture*);",
)


@pytest.fixture(autouse=True)
def _clear_review_caches() -> Iterator[None]:
    clear_review_cache()
    yield
    clear_review_cache()


def _semantic_diff(
    official: VersionSnapshot,
    draft: VersionSnapshot,
) -> tuple[list[ChangeChange], ReviewWorkCounts]:
    with review_work.measure_review_work() as counts:
        changes = compute_semantic_diff(official, draft)
    return changes, counts


def _without_revision_facts(snapshot: VersionSnapshot) -> VersionSnapshot:
    definitions = tuple(replace(definition, declaration_revision=None) for definition in snapshot.definitions)
    definitions_by_key: dict[tuple[str, ...], ReviewDefinition] = {}
    for definition in definitions:
        key = tuple(identifier_key(segment) for segment in definition.canonical_path.split("."))
        definitions_by_key.setdefault(key, definition)
    return replace(
        snapshot,
        definitions=definitions,
        definitions_by_key=definitions_by_key,
        declaration_revisions=DeclarationRevisionIndex(),
    )


def _module_by_path(snapshot: VersionSnapshot, path: tuple[str, ...]) -> ModuleModel:
    return next(module for module in snapshot.code_model.modules if module.module_path == path)


def _revision(snapshot: VersionSnapshot, kind: DeclarationKind) -> DeclarationRevision:
    return next(revision for revision in snapshot.declaration_revisions.revisions if revision.kind is kind)


def _tamper_revision(revision: DeclarationRevision, attribute: str, value: object) -> DeclarationRevision:
    match attribute:
        case "datecode_presence":
            assert isinstance(value, DatecodePresence)
            return replace(revision, datecode_presence=value)
        case "datecode_conflict":
            assert isinstance(value, DatecodeConflictState)
            return replace(revision, datecode_conflict=value)
        case "duplicate":
            assert isinstance(value, bool)
            return replace(revision, duplicate=value)
        case "range_complete":
            assert isinstance(value, bool)
            return replace(revision, range_complete=value)
        case _:
            raise AssertionError(attribute)


def test_matching_datecodes_skip_definition_and_module_comparisons(tmp_path: Path) -> None:
    official, draft, _cfg = load_pair(tmp_path, OFFICIAL_PROGRAM, OFFICIAL_PROGRAM)

    changes, counts = _semantic_diff(official, draft)

    assert changes == []
    assert counts.declarations_skipped_by_matching_datecode == 3


def test_matching_datecodes_skip_graph_object_comparison(tmp_path: Path) -> None:
    official, draft, _cfg = load_pair(tmp_path, GRAPH_PROGRAM, GRAPH_PROGRAM)

    changes, counts = _semantic_diff(official, draft)

    assert changes == []
    assert counts.declarations_skipped_by_matching_datecode == 3
    assert len(_module_by_path(official, ("Demo",)).graph_objects) > 0


def test_matching_datecodes_skip_module_type_graph_object_comparison(tmp_path: Path) -> None:
    official, draft, _cfg = load_pair(tmp_path, MODULE_TYPE_GRAPH_PROGRAM, MODULE_TYPE_GRAPH_PROGRAM)
    official_modules = [module for module in official.code_model.modules if module.type_definition == "HolderType"]

    changes, counts = _semantic_diff(official, draft)

    assert changes == []
    assert counts.declarations_skipped_by_matching_datecode == 7
    assert len(official_modules) == 1
    assert len(official_modules[0].graph_objects) > 0


def test_matching_datecode_result_matches_the_full_semantic_comparison(tmp_path: Path) -> None:
    official, draft, _cfg = load_pair(tmp_path, FUNCTION_BLOCK_OFFICIAL, FUNCTION_BLOCK_DRAFT)

    fast_changes, fast_counts = _semantic_diff(official, draft)
    full_changes, full_counts = _semantic_diff(
        _without_revision_facts(official),
        _without_revision_facts(draft),
    )

    assert fast_changes == full_changes
    assert fast_counts.declarations_skipped_by_matching_datecode > 0
    assert full_counts.declarations_skipped_by_matching_datecode == 0


def test_datecode_only_bump_is_not_reported(tmp_path: Path) -> None:
    draft_text = OFFICIAL_PROGRAM.replace("DateCode_ 1", "DateCode_ 2", 1)
    official, draft, _cfg = load_pair(tmp_path, OFFICIAL_PROGRAM, draft_text)

    changes, counts = _semantic_diff(official, draft)

    assert changes == []
    assert counts.declarations_skipped_by_matching_datecode == 0


def test_changed_declaration_with_new_datecode_is_still_reviewed(tmp_path: Path) -> None:
    draft_text = OFFICIAL_PROGRAM.replace("DateCode_ 1", "DateCode_ 2", 1).replace(
        "   Flow: integer := 0;",
        "   Flow: integer := 1;",
    )
    official, draft, _cfg = load_pair(tmp_path, OFFICIAL_PROGRAM, draft_text)

    changes, counts = _semantic_diff(official, draft)

    declared = [change for change in changes if change.kind is ChangeKind.DECLARATION_CHANGED]
    assert [change.symbol for change in declared] == ["Demo.Flow"]
    assert counts.declarations_skipped_by_matching_datecode == 0


def test_comment_and_formatting_changes_with_new_datecode_are_not_skipped(tmp_path: Path) -> None:
    comment_anchor = "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    comment_official = OFFICIAL_PROGRAM.replace(
        comment_anchor,
        f"{comment_anchor}      (* old note *)\n",
    )
    comment_draft = OFFICIAL_PROGRAM.replace(
        comment_anchor,
        f"{comment_anchor}      (* new note *)\n",
    ).replace("DateCode_ 1", "DateCode_ 2", 1)
    comment_pair = load_pair(tmp_path / "comment", comment_official, comment_draft)

    comment_changes, comment_counts = _semantic_diff(comment_pair[0], comment_pair[1])
    formatting_pair = load_pair(tmp_path / "formatting", OFFICIAL_PROGRAM, FORMATTED_PROGRAM)
    formatting_changes, formatting_counts = _semantic_diff(formatting_pair[0], formatting_pair[1])

    assert comment_changes == []
    assert comment_counts.declarations_skipped_by_matching_datecode == 0
    assert formatting_changes == []
    assert formatting_counts.declarations_skipped_by_matching_datecode == 0


def test_child_declaration_change_runs_even_when_parent_datecode_matches(tmp_path: Path) -> None:
    official, draft, _cfg = load_pair(tmp_path, FUNCTION_BLOCK_OFFICIAL, FUNCTION_BLOCK_DRAFT)

    changes, counts = _semantic_diff(official, draft)

    assert [(change.kind, change.symbol) for change in changes] == [
        (ChangeKind.EXPRESSION_CHANGED, "Demo.Pump"),
    ]
    assert counts.declarations_skipped_by_matching_datecode > 0
    assert _revision(official, DeclarationKind.BASE_PICTURE).datecode == 1
    assert _revision(draft, DeclarationKind.BASE_PICTURE).datecode == 1
    assert _revision(official, DeclarationKind.MODULE_TYPE).datecode == 1
    assert _revision(draft, DeclarationKind.MODULE_TYPE).datecode == 2


def test_parent_declaration_change_runs_even_when_child_datecode_matches(tmp_path: Path) -> None:
    parent_draft = PARENT_BODY_PROGRAM.replace(
        "    ) : MODULEDEFINITION DateCode_ 1",
        "    ) : MODULEDEFINITION DateCode_ 2",
        1,
    ).replace("      StartCmd = False;", "      StartCmd = True;")
    official, draft, _cfg = load_pair(tmp_path, PARENT_BODY_PROGRAM, parent_draft)

    changes, counts = _semantic_diff(official, draft)

    assert [(change.kind, change.symbol) for change in changes] == [
        (ChangeKind.EXPRESSION_CHANGED, "Demo"),
    ]
    assert counts.declarations_skipped_by_matching_datecode > 0
    assert _revision(official, DeclarationKind.MODULE_TYPE).datecode == 1
    assert _revision(draft, DeclarationKind.MODULE_TYPE).datecode == 1


def test_missing_datecodes_use_the_semantic_comparison(tmp_path: Path) -> None:
    absent_official = OFFICIAL_PROGRAM.replace(" : MODULEDEFINITION DateCode_ 1", " : MODULEDEFINITION", 1)
    absent_draft = absent_official.replace("ValveOpen = Flow > 0;", "ValveOpen = Flow > 5;")
    changed_pair = load_pair(tmp_path / "changed", absent_official, absent_draft)

    changed, changed_counts = _semantic_diff(changed_pair[0], changed_pair[1])

    assert [change.kind for change in changed] == [ChangeKind.EXPRESSION_CHANGED]
    assert changed_counts.declarations_skipped_by_matching_datecode == 0
    absent_revision = _revision(changed_pair[0], DeclarationKind.BASE_PICTURE)
    assert absent_revision.datecode_presence is DatecodePresence.ABSENT

    one_sided_pair = load_pair(tmp_path / "one-sided", OFFICIAL_PROGRAM, absent_official)
    unchanged, unchanged_counts = _semantic_diff(one_sided_pair[0], one_sided_pair[1])

    assert unchanged == []
    assert unchanged_counts.declarations_skipped_by_matching_datecode == 0


@pytest.mark.parametrize(
    ("inserted_datecode", "expected_conflict", "expected_reason"),
    [
        ("1", DatecodeConflictState.NONE, RevisionFallbackReason.DUPLICATE),
        ("7", DatecodeConflictState.CONFLICT, RevisionFallbackReason.CONFLICT),
    ],
)
def test_duplicate_and_conflicting_declarations_are_not_trusted(
    tmp_path: Path,
    inserted_datecode: str,
    expected_conflict: DatecodeConflictState,
    expected_reason: RevisionFallbackReason,
) -> None:
    source = RECORD_FIELD_PROGRAM.replace(
        "TYPEDEFINITIONS\n   HolderType",
        f"TYPEDEFINITIONS\n"
        f"   RecType = RECORD DateCode_ {inserted_datecode}\n"
        '      Flag "state flag": boolean OpSave := True;\n'
        "   ENDDEF (*RecType*);\n"
        "TYPEDEFINITIONS\n   HolderType",
    )
    official, _draft, _cfg = load_pair(tmp_path, source, source)

    record_revisions = [
        revision for revision in official.declaration_revisions.revisions if revision.kind is DeclarationKind.RECORD
    ]

    assert len(record_revisions) == 2
    assert all(revision.duplicate for revision in record_revisions)
    assert all(revision.datecode_conflict is expected_conflict for revision in record_revisions)
    for revision in record_revisions:
        comparison = compare_declaration_revisions(revision, revision)
        assert comparison.status is RevisionComparisonStatus.FALLBACK
        assert comparison.reason is expected_reason
        assert not semantic_diff_module._declaration_revisions_unchanged(revision, revision)


@pytest.mark.parametrize(
    ("attribute", "value"),
    [
        ("datecode_presence", DatecodePresence.ABSENT),
        ("datecode_conflict", DatecodeConflictState.CONFLICT),
        ("duplicate", True),
        ("range_complete", False),
    ],
)
def test_untrusted_revision_facts_keep_the_semantic_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    attribute: str,
    value: object,
) -> None:
    real_project_revisions = revision_facts_module.project_declaration_revisions

    def _tampered_project_revisions(
        project: SattLineProject,
        unit: str | SattLineProgram,
        *,
        source_text: str | None = None,
        unit_kind: UnitKind = UnitKind.UNKNOWN,
        context: RevisionUnitContext | None = None,
    ) -> DeclarationRevisionInventory:
        inventory = real_project_revisions(
            project,
            unit,
            source_text=source_text,
            unit_kind=unit_kind,
            context=context,
        )
        revisions = tuple(
            _tamper_revision(revision, attribute, value) if revision.kind is DeclarationKind.BASE_PICTURE else revision
            for revision in inventory.revisions
        )
        return replace(inventory, revisions=revisions)

    monkeypatch.setattr(revision_facts_module, "project_declaration_revisions", _tampered_project_revisions)
    draft_text = OFFICIAL_PROGRAM.replace("ValveOpen = Flow > 0;", "ValveOpen = Flow > 5;")
    official, draft, _cfg = load_pair(tmp_path, OFFICIAL_PROGRAM, draft_text)

    changes, counts = _semantic_diff(official, draft)

    assert [change.kind for change in changes] == [ChangeKind.EXPRESSION_CHANGED]
    assert counts.declarations_skipped_by_matching_datecode == 0


def test_revision_index_ignores_invalid_or_foreign_ranges(tmp_path: Path) -> None:
    official, _draft, _cfg = load_pair(tmp_path, OFFICIAL_PROGRAM, OFFICIAL_PROGRAM)
    revision = _revision(official, DeclarationKind.BASE_PICTURE)
    without_range = DeclarationRevisionIndex(revisions=(replace(revision, full_range=None),))
    index = DeclarationRevisionIndex(revisions=official.declaration_revisions.revisions)

    assert (
        without_range.owning_revision(source_file="Demo.x", source_library="programs", span=revision.full_range) is None
    )
    assert index.owning_revision(source_file="Demo.x", source_library="programs", span=None) is None
    assert index.owning_revision(source_file=None, source_library=None, span=revision.full_range) is None
    assert index.owning_revision(source_file="Demo.x", source_library="programs", span=revision.full_range) is revision


def test_revision_index_prefers_the_innermost_range_regardless_of_order(tmp_path: Path) -> None:
    official, _draft, _cfg = load_pair(tmp_path, FUNCTION_BLOCK_OFFICIAL, FUNCTION_BLOCK_OFFICIAL)
    module_type = _revision(official, DeclarationKind.MODULE_TYPE)
    reversed_index = DeclarationRevisionIndex(revisions=tuple(reversed(official.declaration_revisions.revisions)))

    assert (
        reversed_index.owning_revision(
            source_file="Demo.x",
            source_library="programs",
            span=module_type.full_range,
        )
        is module_type
    )


def test_view_without_source_proof_has_no_revision_facts(tmp_path: Path) -> None:
    view = ProjectVersionView.from_picture(
        parse_source_text(OFFICIAL_PROGRAM),
        entry_file=tmp_path / "Demo.x",
        workspace_root=tmp_path,
        include_dependency_modules=True,
    )

    assert view.declaration_revisions.revisions == ()
    assert all(definition.declaration_revision is None for definition in view.definitions)


def test_datecode_only_changes_preserve_statement_and_module_semantic_keys(tmp_path: Path) -> None:
    draft_text = OFFICIAL_PROGRAM.replace("DateCode_ 1", "DateCode_ 2", 1)
    official, draft, _cfg = load_pair(tmp_path, OFFICIAL_PROGRAM, draft_text)
    official_module = _module_by_path(official, ("Demo",))
    draft_module = _module_by_path(draft, ("Demo",))

    assert len(official_module.statements) > 0
    assert [(statement.key, statement.fingerprint) for statement in official_module.statements] == [
        (statement.key, statement.fingerprint) for statement in draft_module.statements
    ]
    assert semantic_diff_module._module_semantic_key(official_module) == semantic_diff_module._module_semantic_key(
        draft_module
    )


def test_datecode_only_changes_preserve_connection_signatures(tmp_path: Path) -> None:
    draft_text = CONNECTION_PROGRAM.replace("DateCode_ 1", "DateCode_ 2", 1)
    official, draft, _cfg = load_pair(tmp_path, CONNECTION_PROGRAM, draft_text)

    for path in (("Demo",), ("Demo", "FillValve")):
        official_module = _module_by_path(official, path)
        draft_module = _module_by_path(draft, path)
        assert [
            semantic_diff_module._connection_signature(connection) for connection in official_module.connections
        ] == [semantic_diff_module._connection_signature(connection) for connection in draft_module.connections]
    assert len(_module_by_path(official, ("Demo", "FillValve")).connections) > 0


def test_datecode_only_changes_preserve_record_field_fingerprints(tmp_path: Path) -> None:
    draft_text = RECORD_FIELD_PROGRAM.replace("RecType = RECORD DateCode_ 1", "RecType = RECORD DateCode_ 2", 1)
    official, draft, _cfg = load_pair(tmp_path, RECORD_FIELD_PROGRAM, draft_text)

    assert len(official.code_model.declared_record_fields) > 0
    assert [(field.owner.key, field.fingerprint) for field in official.code_model.declared_record_fields] == [
        (field.owner.key, field.fingerprint) for field in draft.code_model.declared_record_fields
    ]
    assert semantic_diff_module._diff_record_fields(official, draft) == []


def test_datecode_only_changes_preserve_graph_object_fingerprints(tmp_path: Path) -> None:
    draft_text = GRAPH_PROGRAM.replace("DateCode_ 1", "DateCode_ 2", 1)
    official, draft, _cfg = load_pair(tmp_path, GRAPH_PROGRAM, draft_text)
    official_module = _module_by_path(official, ("Demo",))
    draft_module = _module_by_path(draft, ("Demo",))

    assert len(official_module.graph_objects) > 0
    assert [(graph_object.name, graph_object.fingerprint) for graph_object in official_module.graph_objects] == [
        (graph_object.name, graph_object.fingerprint) for graph_object in draft_module.graph_objects
    ]
    assert semantic_diff_module._diff_graph_objects(official_module, draft_module, None) == []


def test_warm_review_cache_reuses_and_invalidates_datecode_facts(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    program_dir = Path(str(cfg["program_dir"]))
    write_project(
        program_dir,
        name="Demo",
        official_text=OFFICIAL_PROGRAM,
        draft_text=OFFICIAL_PROGRAM,
    )

    first = generate_change_review(cfg, "Demo", output_dir=tmp_path / "first")
    second = generate_change_review(cfg, "Demo", output_dir=tmp_path / "second")

    assert first.work_counts.declarations_skipped_by_matching_datecode == 3
    assert second.work_counts.review_loads == 0
    assert second.work_counts.review_cache_hits == 2
    assert second.work_counts.declarations_skipped_by_matching_datecode == 3
    before_preflight = next(iter(loader_module._PREFLIGHT_CACHE.values())).manifest

    (program_dir / "Demo.s").write_text(
        OFFICIAL_PROGRAM.replace("DateCode_ 1", "DateCode_ 2", 1),
        encoding="utf-8",
    )
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    after_preflight = next(iter(loader_module._PREFLIGHT_CACHE.values())).manifest
    assert after_preflight != before_preflight

    third = generate_change_review(cfg, "Demo", output_dir=tmp_path / "third")

    assert third.work_counts.review_loads == 1
    assert third.work_counts.review_cache_hits == 1
    assert third.work_counts.review_cache_misses == 1
    assert third.work_counts.declarations_skipped_by_matching_datecode == 0
    assert not third.review.changes


def test_datecode_bump_does_not_change_draft_review_artifact_changes(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    write_project(
        Path(str(cfg["program_dir"])),
        name="Demo",
        official_text=OFFICIAL_PROGRAM,
        draft_text=DRAFT_PROGRAM,
    )

    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    assert result.work_counts.declarations_skipped_by_matching_datecode == 0
    assert len(result.review.changes) == 1
    assert "Flow > 5" in str(result.review.changes[0].draft)

# pyright: reportPrivateUsage=false
"""Behavior tests for the Change Review serializers and the semantic code model.

The serializers are asserted on rendered fragments and decoded payload fields,
never on whole snapshots, so a formatting change fails only the test that owns
that formatting rule. The code-model tests build small AST pictures directly so
every structural branch (forks, nested SFC nodes, connection-only instances)
has a deterministic input.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import cast

import pytest
from sattline_parser.ast import (
    Assignment,
    BasePicture,
    CodeComment,
    CodeItem,
    Equation,
    MappingSource,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    Sequence,
    SFCAlternative,
    SFCCodeBlocks,
    SFCFork,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SingleModule,
    SourceSpan,
    Variable,
    VarRef,
)

from sattlint.change_review._ast_normalize import normalize_ast_value
from sattlint.change_review._code_model import (
    CodeModel,
    StatementModel,
    _collect_connections,
    _collect_statements,
    _group_blocks,
    _node_scope_keys,
    _resolve_var_ref,
    build_code_model,
)
from sattlint.change_review._project_view import ProjectVersionView
from sattlint.change_review.facts import BlockContext, ChangeSemanticContext, SymbolFact
from sattlint.change_review.review import (
    ChangeReview,
    ReviewContextBlock,
    ReviewMetadata,
    ReviewSizeStats,
)
from sattlint.change_review.semantic_diff import ChangeChange, ChangeKind, SourceLocation
from sattlint.change_review.serialization.html_serializer import review_to_html
from sattlint.change_review.serialization.json_serializer import review_to_json
from sattlint.change_review.serialization.markdown_serializer import _code_block, review_to_markdown
from sattlint.change_review.structure import ReviewChangeGroup

pytestmark = pytest.mark.unit


def _stats() -> ReviewSizeStats:
    return ReviewSizeStats(
        total_project_source_size=4000,
        selected_source_size=1000,
        metadata_size=100,
        artifact_size=1500,
        source_reduction_percent=75.0,
        semantic_change_count=2,
        relevant_block_count=3,
        relevant_variable_count=4,
        contextual_block_count=1,
    )


def _review(
    *,
    changes: tuple[ChangeChange, ...] = (),
    context: tuple[ReviewContextBlock, ...] = (),
    variables: tuple[SymbolFact, ...] = (),
) -> ChangeReview:
    return ChangeReview(
        metadata=ReviewMetadata(
            project="Demo",
            official_revision="official-1",
            draft_revision="draft-2",
            generated_at="2026-12-02T08:00:00+00:00",
        ),
        changes=changes,
        context=context,
        variable_definitions=variables,
        size_stats=_stats(),
    )


def test_many_symbol_changes_are_listed_compactly_with_review_numbers():
    changes = tuple(
        ChangeChange(
            symbol=f"Demo.Value{index}",
            module_path=("Demo",),
            kind=ChangeKind.REMOVED,
            detail="Symbol removed",
            official="integer",
            location=SourceLocation(file="Demo.x", line=index + 1, column=1),
        )
        for index in range(20)
    )

    added = replace(_change(symbol="Demo.New", kind=ChangeKind.ADDED, draft="boolean"), detail="Symbol added")
    markdown = review_to_markdown(_review(changes=(*changes, added)))

    assert "### Added and removed symbols" in markdown
    assert "- Change 20: **Symbol removed** — `Demo.Value19` — integer (Demo.x:20)" in markdown
    assert "- Change 21: **Symbol added** — `Demo.New` — boolean\n" in markdown
    assert "### Change 20" not in markdown


def _change(
    *,
    symbol: str = "ValveOpen",
    kind: ChangeKind = ChangeKind.EXPRESSION_CHANGED,
    official: object | None = None,
    draft: object | None = None,
    location: SourceLocation | None = None,
    draft_location: SourceLocation | None = None,
    containing_symbol: str | None = None,
    statement_context: str | None = None,
    semantic_context: ChangeSemanticContext | None = None,
) -> ChangeChange:
    return ChangeChange(
        symbol=symbol,
        module_path=("Demo",),
        kind=kind,
        detail="the assigned expression differs",
        official=official,
        draft=draft,
        location=location,
        draft_location=draft_location,
        containing_symbol=containing_symbol,
        statement_context=statement_context,
        semantic_context=semantic_context,
    )


def _context_block(
    *,
    symbol: str = "Demo (equation Main)",
    module_path: tuple[str, ...] = ("Demo",),
    kind: str = "equation",
    name: str = "Main",
    role: str = "related",
    reasons: tuple[str, ...] = (),
    reads: tuple[str, ...] = (),
    writes: tuple[str, ...] = (),
    file: str | None = None,
    line_start: int | None = None,
    line_end: int | None = None,
    official_source: str | None = None,
    draft_source: str | None = None,
    source: str | None = None,
    sequence_name: str | None = None,
    previous_state: str | None = None,
    next_state: str | None = None,
) -> ReviewContextBlock:
    return ReviewContextBlock(
        symbol=symbol,
        module_path=module_path,
        kind=kind,
        name=name,
        role=role,
        reasons=reasons,
        reads=reads,
        writes=writes,
        file=file,
        line_start=line_start,
        line_end=line_end,
        official_source=official_source,
        draft_source=draft_source,
        source=source,
        sequence_name=sequence_name,
        previous_state=previous_state,
        next_state=next_state,
    )


def _fact(
    *,
    symbol: str = "Demo.Flow",
    role: str = "read",
    reason: str = "read by Demo (equation Main)",
    kind: str | None = None,
    datatype: str | None = None,
    declared_by: str | None = None,
    written_by: tuple[str, ...] = (),
    read_by: tuple[str, ...] = (),
    declaration_source: str | None = None,
    official_definition_source: str | None = None,
    draft_definition_source: str | None = None,
) -> SymbolFact:
    return SymbolFact(
        symbol=symbol,
        name=symbol.rsplit(".", 1)[-1],
        role=role,
        reason=reason,
        priority=90,
        kind=kind,
        datatype=datatype,
        declared_by=declared_by,
        written_by=written_by,
        read_by=read_by,
        declaration_source=declaration_source,
        official_definition_source=official_definition_source,
        draft_definition_source=draft_definition_source,
    )


# --- Markdown: code blocks and change entries ---------------------------------


def test_code_block_without_source_renders_an_explicit_placeholder() -> None:
    assert _code_block(None) == "_(no source selected)_"


def test_code_block_wraps_source_in_a_fence_and_trims_trailing_newlines() -> None:
    assert _code_block("Value = 1;\n") == "\n```\nValue = 1;\n```\n"


def test_html_diff_escapes_untrusted_source_and_shows_unified_lines() -> None:
    html = review_to_html(
        _review(
            changes=(
                _change(
                    symbol="<script>alert(1)</script>'\"",
                    official="A = 1;\nX = <img src=x onerror=alert(1)>;",
                    draft="A = 1;\nX = 2;",
                ),
            )
        )
    )

    assert "<script>" not in html
    assert "<img" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "data-symbol='&lt;script&gt;alert(1)&lt;/script&gt;&#x27;&quot;'" in html
    assert '<span class="remove">-X = &lt;img src=x onerror=alert(1)&gt;;</span>' in html
    assert '<span class="add">+X = 2;</span>' in html
    assert '<span class=""> A = 1;</span>' in html
    assert "<details open data-change" in html


def test_html_omits_derived_changes_without_renumbering_direct_changes() -> None:
    review = replace(
        _review(
            changes=(
                _change(kind=ChangeKind.CALL_CHANGED, draft="NewCall"),
                _change(kind=ChangeKind.ADDED, draft="New = 1;"),
                _change(kind=ChangeKind.DEPENDENCY_CHANGED, official="OldDependency"),
            ),
            context=(_context_block(source="Unchanged = 1;"),),
        ),
        change_groups=tuple(ReviewChangeGroup((label,)) for label in ("Calls", "Local variables", "Dependencies")),
    )

    html = review_to_html(review)

    assert "<h2>Changes (1)</h2>" in html
    assert "<summary>Local variables (1)</summary>" in html
    assert "<summary>Change 2 · Added" in html
    assert '<span class="add">+New = 1;</span>' in html
    assert "<legend>Change types to show</legend>" in html
    assert "<input type='checkbox' value='added' checked>" in html
    for omitted in (
        "NewCall",
        "OldDependency",
        "Unchanged = 1;",
        "<summary>Calls",
        "<summary>Dependencies",
        "value='call_changed'",
        "value='dependency_changed'",
    ):
        assert omitted not in html


def test_html_with_no_direct_changes_has_no_empty_groups() -> None:
    review = replace(
        _review(changes=(_change(kind=ChangeKind.DEPENDENCY_CHANGED),)),
        change_groups=(ReviewChangeGroup(("Calls and dependencies",)),),
    )

    html = review_to_html(review)

    assert "<h2>Changes (0)</h2>" in html
    assert "No direct changes." in html
    assert "<details" not in html
    assert "<form" not in html


def test_html_shows_a_step_added_to_a_shared_sequence_only_once() -> None:
    change = replace(
        _change(symbol="Demo.First", kind=ChangeKind.S88_CHANGED, draft="Idle"),
        detail="Step 'Idle' added to sequence 'Main'",
    )
    group = ReviewChangeGroup(("Module types", "Module type Control", "ModuleCode", "Sequence Main"))
    review = replace(
        _review(changes=(change, replace(change, symbol="Demo.Second"))),
        change_groups=(group, group),
    )

    html = review_to_html(review)

    assert "<h2>Changes (1)</h2>" in html
    assert "Sequence structure changed" in html
    assert "Demo.First" in html
    assert "Demo.Second" not in html


def test_html_collapses_large_symbol_lists_without_losing_entries() -> None:
    changes = tuple(
        replace(
            _change(symbol=f"Demo.Value{index}", kind=ChangeKind.REMOVED, official="integer"), detail="Symbol removed"
        )
        for index in range(20)
    )

    html = review_to_html(_review(changes=changes))

    assert "Added and removed symbols (20)" in html
    assert "<details data-group><summary>Added and removed symbols" in html
    assert "<li class='remove' data-change data-kind='removed' data-symbol='Demo.Value19'>" in html
    assert "- Change 20 · Demo.Value19" in html
    assert "<summary>Change 20 · Removed" not in html


@pytest.mark.parametrize(
    ("previous_state", "next_state", "containing_state", "expected", "absent"),
    [
        ("Idle", None, None, ("**Previous state:** `Idle`",), ("**Next state:**", "**State:**")),
        (None, "Fill", None, ("**Next state:** `Fill`",), ("**Previous state:**", "**State:**")),
        (None, None, "Running", ("**State:** `Running`",), ("**Previous state:**", "**Next state:**")),
        (
            "Idle",
            "Fill",
            "Running",
            ("**Previous state:** `Idle`", "**Next state:** `Fill`", "**State:** `Running`"),
            (),
        ),
    ],
)
def test_direct_context_renders_sequence_and_state_transitions(
    previous_state: str | None,
    next_state: str | None,
    containing_state: str | None,
    expected: tuple[str, ...],
    absent: tuple[str, ...],
) -> None:
    change = _change(
        semantic_context=ChangeSemanticContext(
            sequence_name="MainSeq",
            previous_state=previous_state,
            next_state=next_state,
            containing_state=containing_state,
        )
    )

    markdown = review_to_markdown(_review(changes=(change,)))

    assert "#### Direct semantic context" in markdown
    assert "**Sequence:** `MainSeq`" in markdown
    for fragment in expected:
        assert fragment in markdown
    for fragment in absent:
        assert fragment not in markdown


def test_related_blocks_render_each_reason_in_source_order() -> None:
    change = _change(
        semantic_context=ChangeSemanticContext(
            related_blocks=(
                BlockContext(
                    module_path=("Demo", "Pump"),
                    kind="equation",
                    name="Watch",
                    role="related",
                    reasons=("reads `Flow`", "assigned in the draft"),
                    reads=(),
                    writes=(),
                ),
                BlockContext(
                    module_path=("Demo",),
                    kind="sequence",
                    name="Main",
                    role="related",
                    reasons=("contains the change",),
                    reads=(),
                    writes=(),
                ),
            )
        )
    )

    markdown = review_to_markdown(_review(changes=(change,)))

    assert "#### Related blocks/sequences" in markdown
    first = "- `Demo.Pump` — equation `Watch` — reads `Flow`; assigned in the draft"
    second = "- `Demo` — sequence `Main` — contains the change"
    assert first in markdown
    assert second in markdown
    assert markdown.index(first) < markdown.index(second)


def test_change_entry_reports_context_and_containing_symbol_without_source() -> None:
    change = _change(containing_symbol="Demo.Pump", statement_context="equation Main")

    markdown = review_to_markdown(_review(changes=(change,)))

    assert "### Change 1 — ValveOpen" in markdown
    assert "**Expression changed** — the assigned expression differs" in markdown
    assert "*Context: equation Main*" in markdown
    assert "*Contained in: `Demo.Pump`*" in markdown
    assert "#### Official" not in markdown
    assert "#### Draft" not in markdown


@pytest.mark.parametrize(
    ("official", "draft", "present", "absent"),
    [
        ("ValveOpen = Flow > 0;", None, "#### Official", "#### Draft"),
        (None, "ValveOpen = Flow > 5;", "#### Draft", "#### Official"),
    ],
)
def test_change_entry_renders_only_the_version_that_exists(
    official: str | None,
    draft: str | None,
    present: str,
    absent: str,
) -> None:
    change = _change(official=official, draft=draft)

    markdown = review_to_markdown(_review(changes=(change,)))

    assert present in markdown
    assert absent not in markdown


# --- Markdown: relevant blocks ------------------------------------------------


@pytest.mark.parametrize(
    ("make_block", "expected", "absent"),
    [
        (lambda: _context_block(), (), ("Relevant because:", "- **Reads:**", "- **Writes:**")),
        (lambda: _context_block(reads=("Flow",)), ("- **Reads:** `Flow`",), ("- **Writes:**",)),
        (lambda: _context_block(writes=("ValveOpen",)), ("- **Writes:** `ValveOpen`",), ("- **Reads:**",)),
        (
            lambda: _context_block(reads=("Flow",), writes=("ValveOpen",)),
            ("- **Reads:** `Flow`", "- **Writes:** `ValveOpen`"),
            (),
        ),
        (lambda: _context_block(sequence_name="MainSeq"), ("- **Sequence:** `MainSeq`",), ("- **Previous state:**",)),
        (
            lambda: _context_block(sequence_name="MainSeq", previous_state="Idle"),
            ("- **Previous state:** `Idle`",),
            ("- **Next state:**",),
        ),
        (
            lambda: _context_block(sequence_name="MainSeq", next_state="Fill"),
            ("- **Next state:** `Fill`",),
            ("- **Previous state:**",),
        ),
        (
            lambda: _context_block(sequence_name="MainSeq", previous_state="Idle", next_state="Fill"),
            ("- **Previous state:** `Idle`", "- **Next state:** `Fill`"),
            (),
        ),
        (
            lambda: _context_block(official_source="ValveOpen = Flow > 0;"),
            ("#### Official",),
            ("#### Draft",),
        ),
        (
            lambda: _context_block(draft_source="ValveOpen = Flow > 5;"),
            ("#### Draft",),
            ("#### Official",),
        ),
        (
            lambda: _context_block(source="ValveOpen = Flow > 1;"),
            ("\n```\nValveOpen = Flow > 1;\n```\n",),
            ("#### Official",),
        ),
    ],
)
def test_relevant_block_renders_only_the_fields_it_has(
    make_block: Callable[[], ReviewContextBlock],
    expected: tuple[str, ...],
    absent: tuple[str, ...],
) -> None:
    markdown = review_to_markdown(_review(context=(make_block(),)))

    assert "## Relevant Blocks / Sequences" in markdown
    assert "### Demo (equation Main) (related)" in markdown
    for fragment in expected:
        assert fragment in markdown
    for fragment in absent:
        assert fragment not in markdown


def test_relevant_block_lists_every_reason() -> None:
    block = _context_block(
        reasons=("reads `Flow`", "written in the draft"),
        sequence_name="MainSeq",
    )

    markdown = review_to_markdown(_review(context=(block,)))

    assert "Relevant because:" in markdown
    assert "- reads `Flow`" in markdown
    assert "- written in the draft" in markdown


# --- Markdown: relevant variables ---------------------------------------------


def test_variable_definition_source_falls_back_to_the_draft_only() -> None:
    fact = _fact(
        declaration_source="Flow: integer;",
        draft_definition_source="Flow = 5;",
    )

    markdown = review_to_markdown(_review(variables=(fact,)))

    assert "Declaration:" in markdown
    assert "Definition (assignment):" in markdown
    assert "**Draft:**" in markdown
    assert "**Official:**" not in markdown
    assert "Flow = 5;" in markdown


@pytest.mark.parametrize("draft", ("Flow = 1;", "Flow = 2;"))
def test_markdown_assignment_sources_omit_an_unchanged_draft(draft: str) -> None:
    fact = _fact(official_definition_source="Flow = 1;", draft_definition_source=draft)

    markdown = review_to_markdown(_review(variables=(fact,)))

    assert "**Official:**" in markdown and "Flow = 1;" in markdown
    assert ("**Draft:**" in markdown) == (draft != "Flow = 1;")


def test_markdown_shows_direct_reads_writes_and_containing_block_without_a_sequence() -> None:
    block = BlockContext(
        module_path=("Demo",),
        kind="equation",
        name="Main",
        role="changed",
        reasons=(),
        reads=(),
        writes=(),
    )
    change = _change(
        semantic_context=ChangeSemanticContext(
            reads=(_fact(symbol="Demo.Flow", datatype="integer"),),
            produces=(_fact(symbol="Demo.Result"),),
            containing_block=block,
        )
    )

    markdown = review_to_markdown(_review(changes=(change,)))

    assert "**Direct reads:**\n\n- `Demo.Flow` (Type: integer)" in markdown
    assert "**Direct writes:**\n\n- `Demo.Result`" in markdown
    assert "#### Containing block/sequence\n\n`Demo` — equation `Main`" in markdown


def test_variable_semantic_information_lists_type_kind_and_declarer() -> None:
    fact = _fact(
        datatype="integer",
        kind="local",
        declared_by="Demo.Pump",
        written_by=("Demo (equation Main)",),
        read_by=("Demo (equation Watch)",),
    )

    markdown = review_to_markdown(_review(variables=(fact,)))

    assert "Semantic information:" in markdown
    assert "- **Type:** integer" in markdown
    assert "- **Kind:** local" in markdown
    assert "- **Declared by:** `Demo.Pump`" in markdown
    assert "- **Written in:** `Demo (equation Main)`" in markdown
    assert "- **Read in:** `Demo (equation Watch)`" in markdown


def test_variable_semantic_information_omits_missing_fields() -> None:
    only_declarer = _fact(declared_by="Demo.Pump", reason="read by Demo (equation Main)")
    only_type = _fact(datatype="integer", reason="read by Demo (equation Main)")

    markdown = review_to_markdown(_review(variables=(only_declarer, only_type)))

    assert "- **Declared by:** `Demo.Pump`" in markdown
    assert "- **Type:** integer" in markdown
    assert "- **Kind:**" not in markdown


def test_variable_without_declaration_or_semantics_renders_only_reasons() -> None:
    fact = _fact(reason="read by Demo (equation Main); produced by Demo (equation Watch)")

    markdown = review_to_markdown(_review(variables=(fact,)))

    assert "Relevant because:" in markdown
    assert "- read by Demo (equation Main)" in markdown
    assert "- produced by Demo (equation Watch)" in markdown
    assert "Declaration:" not in markdown
    assert "Definition (assignment):" not in markdown
    assert "Semantic information:" not in markdown


# --- JSON: payload projection -------------------------------------------------


class _Colour(Enum):
    RED = "red"


class _Opaque:
    def __str__(self) -> str:
        return "opaque-value"


@dataclass(frozen=True)
class _Nested:
    count: int


@dataclass(frozen=True)
class _Payload:
    colour: _Colour
    path: Path
    items: list[object]
    mapping: dict[object, object]
    nested: _Nested
    opaque: _Opaque
    hidden: int = field(default=7, repr=False)


def test_json_converts_nested_payload_values_and_drops_non_repr_fields() -> None:
    review = _review(
        changes=(
            _change(
                official=_Payload(
                    colour=_Colour.RED,
                    path=Path("/tmp/demo.x"),
                    items=[_Colour.RED, 3, ("tail",)],
                    mapping={"key": _Colour.RED, 1: _Nested(count=2)},
                    nested=_Nested(count=5),
                    opaque=_Opaque(),
                )
            ),
        )
    )

    payload = json.loads(review_to_json(review))
    official = payload["changes"][0]["official"]

    assert official == {
        "colour": "red",
        "path": str(Path("/tmp/demo.x")),
        "items": ["red", 3, ["tail"]],
        "mapping": {"key": "red", "1": {"count": 2}},
        "nested": {"count": 5},
        "opaque": "opaque-value",
    }
    assert "hidden" not in official


def test_json_omits_empty_locations_and_projects_present_ones() -> None:
    absent = _change()
    present = _change(
        location=SourceLocation(file="Demo.x", line=12, column=3),
        draft_location=SourceLocation(file="Demo.s", line=14, column=5),
    )

    payload = json.loads(review_to_json(_review(changes=(absent, present))))
    absent_payload, present_payload = payload["changes"]

    assert absent_payload["location"] == {}
    assert absent_payload["draft_location"] == {}
    assert present_payload["location"] == {"file": "Demo.x", "line": 12, "column": 3}
    assert present_payload["draft_location"] == {"file": "Demo.s", "line": 14, "column": 5}


def test_json_projects_metadata_and_size_statistics() -> None:
    payload = json.loads(review_to_json(_review()))

    assert payload["metadata"] == {
        "project": "Demo",
        "official_revision": "official-1",
        "draft_revision": "draft-2",
        "generated_at": "2026-12-02T08:00:00+00:00",
    }
    assert payload["size_stats"] == {
        "total_project_source_size": 4000,
        "selected_source_size": 1000,
        "metadata_size": 100,
        "artifact_size": 1500,
        "source_reduction_percent": 75.0,
        "semantic_change_count": 2,
        "relevant_block_count": 3,
        "relevant_variable_count": 4,
        "contextual_block_count": 1,
    }
    assert payload["changes"] == []
    assert payload["context"] == []
    assert payload["variable_definitions"] == []


def test_json_projects_the_complete_change_record() -> None:
    change = _change(
        official="ValveOpen = Flow > 0;",
        draft="ValveOpen = Flow > 5;",
        containing_symbol="Demo (equation Main)",
        statement_context="equation Main",
        semantic_context=ChangeSemanticContext(
            reads=(_fact(symbol="Demo.Flow"),),
            produces=(_fact(symbol="Demo.ValveOpen", role="produced"),),
            callees=(_fact(symbol="GetTime", role="dependency"),),
            containing_object="Demo",
            sequence_name="MainSeq",
            previous_state="Idle",
            next_state="Fill",
            containing_block=BlockContext(
                module_path=("Demo", "Pump"),
                kind="equation",
                name="Main",
                role="changed",
                reasons=("contains the change",),
                reads=(),
                writes=(),
            ),
            related_blocks=(
                BlockContext(
                    module_path=("Demo",),
                    kind="sequence",
                    name="MainSeq",
                    role="related",
                    reasons=("reads the result",),
                    reads=("ValveOpen",),
                    writes=(),
                ),
            ),
        ),
    )

    payload = json.loads(review_to_json(_review(changes=(change,))))
    record = payload["changes"][0]

    assert set(record) == {
        "symbol",
        "module_path",
        "kind",
        "detail",
        "official",
        "draft",
        "location",
        "draft_location",
        "containing_symbol",
        "statement_context",
        "semantic_context",
    }
    assert record["module_path"] == ["Demo"]
    assert record["kind"] == "expression_changed"
    assert record["official"] == "ValveOpen = Flow > 0;"
    assert record["draft"] == "ValveOpen = Flow > 5;"
    assert record["containing_symbol"] == "Demo (equation Main)"
    assert record["statement_context"] == "equation Main"
    assert record["semantic_context"] == {
        "direct_reads": ["Demo.Flow"],
        "direct_writes": ["Demo.ValveOpen"],
        "callees": ["GetTime"],
        "containing_object": "Demo",
        "sequence_name": "MainSeq",
        "previous_state": "Idle",
        "next_state": "Fill",
        "containing_block": {
            "symbol": "Demo.Pump (equation Main)",
            "role": "changed",
            "reasons": ["contains the change"],
        },
        "related_blocks": [
            {
                "symbol": "Demo (sequence MainSeq)",
                "role": "related",
                "reasons": ["reads the result"],
            }
        ],
    }


def test_json_projects_context_blocks_and_variable_definitions() -> None:
    block = _context_block(
        reasons=("contains the change",),
        reads=("Flow",),
        writes=("ValveOpen",),
        file="Demo.s",
        line_start=12,
        line_end=14,
        official_source="ValveOpen = Flow > 0;",
        draft_source="ValveOpen = Flow > 5;",
        sequence_name="MainSeq",
        previous_state="Idle",
        next_state="Fill",
    )
    fact = _fact(
        kind="local",
        datatype="integer",
        declared_by="Demo",
        written_by=("Demo (equation Main)",),
        read_by=("Demo (equation Watch)",),
        declaration_source="Flow: integer;",
        official_definition_source="Flow = 0;",
        draft_definition_source="Flow = 1;",
    )

    payload = json.loads(review_to_json(_review(context=(block,), variables=(fact,))))

    assert set(payload["context"][0]) == {
        "symbol",
        "module_path",
        "kind",
        "name",
        "role",
        "reasons",
        "reads",
        "writes",
        "file",
        "line_start",
        "line_end",
        "official_file",
        "official_line_start",
        "official_line_end",
        "draft_file",
        "draft_line_start",
        "draft_line_end",
        "official_source",
        "draft_source",
        "source",
        "sequence_name",
        "previous_state",
        "next_state",
    }
    context_payload = payload["context"][0]
    assert context_payload["module_path"] == ["Demo"]
    assert context_payload["kind"] == "equation"
    assert context_payload["reasons"] == ["contains the change"]
    assert context_payload["reads"] == ["Flow"]
    assert context_payload["official_source"] == "ValveOpen = Flow > 0;"
    assert context_payload["sequence_name"] == "MainSeq"

    definition = payload["variable_definitions"][0]
    assert set(definition) == {
        "symbol",
        "name",
        "role",
        "reason",
        "kind",
        "datatype",
        "declared_by",
        "written_by",
        "read_by",
        "declaration_source",
        "official_definition_source",
        "draft_definition_source",
    }
    assert definition["name"] == "Flow"
    assert definition["written_by"] == ["Demo (equation Main)"]
    assert definition["read_by"] == ["Demo (equation Watch)"]
    assert definition["draft_definition_source"] == "Flow = 1;"


# --- Code model: SFC structure ------------------------------------------------


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def _step(name: str, *, fork: SFCFork | None = None, assignment: Assignment | None = None) -> SFCStep:
    enter: list[CodeItem] = [] if assignment is None else [assignment]
    return SFCStep(kind="step", name=name, code=SFCCodeBlocks(enter=enter), fork=fork)


def _sfc_picture() -> BasePicture:
    sequence = Sequence(
        name="MainSeq",
        type="SEQUENCE",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[
            CodeComment(text="presentation only"),
            _step("Start", fork=SFCFork(targets=("Next",), has_break=True)),
            SFCTransition(name="Go", condition=True, fork=SFCFork(targets=("Done",))),
            SFCAlternative(branches=[[_step("AltStep")]]),
            SFCParallel(branches=[[_step("ParStep")]]),
            SFCSubsequence(
                name="Sub",
                body=[_step("SubStep", assignment=Assignment(target=VarRef(name="Nested"), value=1))],
            ),
            SFCTransitionSub(
                name="TransSub",
                body=[_step("TransSubStep", assignment=Assignment(target=VarRef(name="Nested"), value=2))],
            ),
            SFCSubsequence(name="EmptySub", body=[]),
            SFCTransitionSub(name="EmptyTransSub", body=[]),
        ],
    )
    return BasePicture(
        header=_header("Root"),
        modulecode=ModuleCode(sequences=[sequence], equationblocks=[]),
        moduledef=ModuleDef(),
    )


def _model(tmp_path: Path, picture: BasePicture) -> CodeModel:
    view = ProjectVersionView.from_picture(
        picture,
        entry_file=tmp_path / "Root.s",
        workspace_root=tmp_path,
        include_dependency_modules=True,
    )
    return build_code_model(view)


def test_sequence_structure_and_steps_include_nested_and_empty_nodes(tmp_path: Path) -> None:
    model = _model(tmp_path, _sfc_picture())
    module = model.modules_by_path[("Root",)]

    assert module.sequence_structure == {
        "MainSeq": (
            ("step", "Start"),
            ("transition", "Go"),
            ("alternative", None),
            ("parallel", None),
            ("subsequence", "Sub"),
            ("transition-sub", "TransSub"),
            ("subsequence", "EmptySub"),
            ("transition-sub", "EmptyTransSub"),
        )
    }
    assert module.sequence_steps == (
        ("MainSeq", "Start"),
        ("MainSeq", "AltStep"),
        ("MainSeq", "ParStep"),
        ("MainSeq", "SubStep"),
        ("MainSeq", "TransSubStep"),
    )


def test_step_and_transition_forks_are_recorded_as_their_own_statements(tmp_path: Path) -> None:
    model = _model(tmp_path, _sfc_picture())
    module = model.modules_by_path[("Root",)]
    forks = [statement for statement in module.statements if statement.node_type == "fork"]

    assert [fork.key for fork in forks] == [
        ("sequence", "MainSeq", "fork", "step", "Start"),
        ("sequence", "MainSeq", "fork", "transition", 1),
    ]
    assert forks[0].fingerprint == normalize_ast_value(SFCFork(targets=("NEXT",), has_break=True))
    assert forks[1].fingerprint == normalize_ast_value(SFCFork(targets=("DONE",), has_break=False))


# --- Code model: modules, blocks, and indexes ---------------------------------


def _equation_picture(*, origin_file: str | None = None, origin_lib: str | None = None) -> BasePicture:
    shared_beta = Assignment(
        target=VarRef(name="Shared", span=SourceSpan(start=10, end=16, line=4, column=6)),
        value=1,
        span=SourceSpan(start=10, end=20, line=4, column=6),
    )
    return BasePicture(
        header=_header("Root"),
        localvariables=[Variable(name="Shared", datatype="integer"), Variable(name="Result", datatype="integer")],
        modulecode=ModuleCode(
            sequences=[],
            equationblocks=[
                Equation(name="Beta", code=[shared_beta]),
                Equation(
                    name="Alpha",
                    code=[
                        Assignment(
                            target=VarRef(name="Shared", span=SourceSpan(start=40, end=46, line=8, column=6)),
                            value=1,
                            span=SourceSpan(start=40, end=50, line=8, column=6),
                        ),
                        Assignment(
                            target=VarRef(name="Result", span=SourceSpan(start=60, end=66, line=9, column=6)),
                            value=VarRef(name="Shared", span=SourceSpan(start=70, end=76, line=9, column=16)),
                            span=SourceSpan(start=60, end=80, line=9, column=6),
                        ),
                    ],
                ),
            ],
        ),
        moduledef=ModuleDef(),
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def test_block_indexes_use_module_paths_and_stable_block_order(tmp_path: Path) -> None:
    model = _model(tmp_path, _equation_picture())
    module = model.modules_by_path[("Root",)]

    assert [block.identity for block in module.blocks] == [
        (("Root",), "equation", "Alpha"),
        (("Root",), "equation", "Beta"),
    ]
    assert list(model.blocks_by_key) == [
        (("Root",), "equation", "Alpha"),
        (("Root",), "equation", "Beta"),
    ]
    assert model.producers_by_key[("ROOT", "SHARED")] == (("Root",),)
    assert set(model.blocks_touching_key[("ROOT", "SHARED")]) == {
        (("Root",), "equation", "Alpha"),
        (("Root",), "equation", "Beta"),
    }
    assert model.blocks_by_key[(("Root",), "equation", "Alpha")].reads_keys == frozenset({("ROOT", "SHARED")})
    assert model.blocks_by_key[(("Root",), "equation", "Alpha")].writes_keys == frozenset(
        {("ROOT", "SHARED"), ("ROOT", "RESULT")}
    )


def test_identical_statements_in_different_blocks_share_a_fingerprint(tmp_path: Path) -> None:
    model = _model(tmp_path, _equation_picture())

    alpha = model.blocks_by_key[(("Root",), "equation", "Alpha")]
    beta = model.blocks_by_key[(("Root",), "equation", "Beta")]

    assert alpha.statements[0].fingerprint == beta.statements[0].fingerprint
    assert alpha.statements[0].span != beta.statements[0].span


def test_single_module_submodules_are_recorded_recursively(tmp_path: Path) -> None:
    picture = BasePicture(
        header=_header("Root"),
        submodules=[
            SingleModule(
                header=_header("Unit"),
                submodules=[SingleModule(header=_header("Inner"), modulecode=ModuleCode())],
                modulecode=ModuleCode(),
            )
        ],
        modulecode=None,
        moduledef=None,
    )

    model = _model(tmp_path, picture)

    assert [module.module_path for module in model.modules] == [
        ("Root",),
        ("Root", "Unit"),
        ("Root", "Unit", "Inner"),
    ]
    assert [module.kind for module in model.modules] == ["BP", "SM", "SM"]


def _typed_picture(*typedefs: ModuleTypeDef) -> BasePicture:
    return BasePicture(
        header=_header("Root"),
        moduletype_defs=list(typedefs),
        submodules=[
            ModuleTypeInstance(header=_header("Valve"), moduletype_name="Shared", parametermappings=[]),
        ],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
        origin_lib="RootLib",
    )


def _moduletype(name: str, *, origin_file: str, origin_lib: str) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[],
        localvariables=[],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(),
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def test_same_named_type_resolves_to_the_single_root_definition(tmp_path: Path) -> None:
    picture = _typed_picture(
        _moduletype("Shared", origin_file="Dependency.s", origin_lib="DependencyLib"),
        _moduletype("Shared", origin_file="Root.s", origin_lib="RootLib"),
    )
    view = ProjectVersionView.from_picture(
        picture,
        entry_file=tmp_path / "Root.s",
        workspace_root=tmp_path,
        include_dependency_modules=False,
    )

    model = build_code_model(view, include_dependency_modules=False)
    instance = model.modules_by_path[("Root", "Valve")]

    assert instance.kind == "MT"
    assert (instance.origin_file, instance.origin_library) == ("Root.s", "RootLib")


def test_type_defined_only_outside_the_root_origin_stays_connection_only(tmp_path: Path) -> None:
    picture = _typed_picture(
        _moduletype("Shared", origin_file="First.s", origin_lib="FirstLib"),
        _moduletype("Shared", origin_file="Second.s", origin_lib="SecondLib"),
    )
    view = ProjectVersionView.from_picture(
        picture,
        entry_file=tmp_path / "Root.s",
        workspace_root=tmp_path,
        include_dependency_modules=False,
    )

    model = build_code_model(view, include_dependency_modules=False)
    instance = model.modules_by_path[("Root", "Valve")]

    assert instance.kind == "MT"
    assert instance.statements == ()
    assert instance.blocks == ()


# --- Code model: helper boundaries --------------------------------------------


def test_reference_without_a_span_resolves_to_no_definition_keys() -> None:
    reference = VarRef(name="Flow")

    assert _resolve_var_ref(reference, scope_keys={"flow": ("demo", "flow")}) == frozenset()


def test_reference_without_a_string_name_falls_back_to_the_occurrence_index() -> None:
    reference = VarRef(
        name=cast("str", None),
        span=SourceSpan(start=0, end=4, line=3, column=2),
    )

    keys = _resolve_var_ref(reference, scope_keys={"flow": ("demo", "flow")})

    assert keys == frozenset()


def test_scope_keys_skip_declared_variables_without_a_name() -> None:
    moduletype = ModuleTypeDef(
        name="ValveType",
        moduleparameters=[Variable(name="", datatype="integer")],
        localvariables=[Variable(name="Level", datatype="integer")],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(),
    )

    assert _node_scope_keys(moduletype, ("Root", "Valve")) == {"LEVEL": ("VALVETYPE", "LEVEL")}


def test_parameter_mapping_without_a_target_is_skipped() -> None:
    module = SingleModule(
        header=_header("Unit"),
        parametermappings=[
            ParameterMapping(
                target=VarRef(name=""),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=VarRef(name="Cmd"),
            ),
            ParameterMapping(
                target=VarRef(name="Open"),
                source_type=MappingSource.VALUE,
                is_duration=True,
                is_source_global=True,
                source_literal=1,
            ),
        ],
    )

    connections = _collect_connections(module, source_file="Demo.s", source_library="DemoLib")

    assert [connection.target for connection in connections] == ["Open"]
    assert connections[0].source_type == "value"
    assert connections[0].source_name is None
    assert connections[0].source_literal == 1
    assert connections[0].is_global is True
    assert connections[0].is_duration is True
    assert connections[0].span is None
    assert (connections[0].source_file, connections[0].source_library) == ("Demo.s", "DemoLib")


def test_group_blocks_ignores_statements_outside_equation_blocks_and_sequences() -> None:
    statements = (
        StatementModel(key=(), node_type="statement", fingerprint=b"", span=None, source_file=None),
        StatementModel(
            key=("module", "Unit"),
            node_type="statement",
            fingerprint=b"",
            span=None,
            source_file=None,
        ),
    )

    assert _group_blocks(("Demo",), statements, None, None) == ()


def test_statements_without_a_source_file_skip_reference_resolution() -> None:
    code = ModuleCode(
        equationblocks=[Equation(name="Main", code=[Assignment(target=VarRef(name="X"), value=VarRef(name="Y"))])]
    )

    statements, ref_sites, files = _collect_statements(
        code,
        source_file=None,
        source_library=None,
        scope_keys={"X": ("DEMO", "X")},
    )

    assert len(statements) == 1
    assert statements[0].referenced_keys == ()
    assert statements[0].produced_keys == ()
    assert ref_sites == frozenset()
    assert files == frozenset()


def test_spanless_references_still_record_the_source_file_but_no_sites() -> None:
    code = ModuleCode(
        equationblocks=[Equation(name="Main", code=[Assignment(target=VarRef(name="X"), value=VarRef(name="Y"))])]
    )

    statements, ref_sites, files = _collect_statements(
        code,
        source_file="Demo.s",
        source_library=None,
        scope_keys={"X": ("DEMO", "X")},
    )

    assert len(statements) == 1
    assert statements[0].key == ("equation", "Main", 0)
    assert statements[0].referenced_keys == ()
    assert statements[0].produced_keys == ()
    assert ref_sites == frozenset()
    assert files == frozenset({"Demo.s"})


def test_markdown_neutralizes_inline_html_in_metadata_and_symbols() -> None:
    review = _review()
    malicious = replace(
        review,
        metadata=replace(
            review.metadata,
            project="<img src=x onerror=alert(1)>.slproj",
            official_revision="<script>alert(1)</script>",
        ),
    )

    markdown = review_to_markdown(malicious)

    assert "<img" not in markdown
    assert "<script" not in markdown
    assert "&lt;img" in markdown
    assert "&lt;script&gt;" in markdown


def test_markdown_neutralizes_inline_html_in_statement_context_and_symbol_suffix() -> None:
    changes = tuple(
        replace(
            _change(
                symbol=f"Demo.Value{index}",
                kind=ChangeKind.ADDED,
                draft="<img src=x onerror=alert(1)>",
                draft_location=SourceLocation(file="<script>alert(1)</script>.x", line=index + 1, column=1),
            ),
            detail="Symbol added",
        )
        for index in range(20)
    )
    context = _change(statement_context="<img src=x onerror=alert(1)>")

    markdown = review_to_markdown(_review(changes=(*changes, context)))

    assert "<img" not in markdown
    assert "<script" not in markdown
    assert "*Context: &lt;img src=x onerror=alert(1)&gt;*" in markdown
    assert "&lt;img src=x onerror=alert(1)&gt;" in markdown
    assert "&lt;script&gt;alert(1)&lt;/script&gt;.x" in markdown


def test_html_report_csp_forbids_base_and_form_targets() -> None:
    html = review_to_html(_review())

    assert "base-uri 'none'" in html
    assert "form-action 'none'" in html

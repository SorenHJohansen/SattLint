# pyright: reportPrivateUsage=false
"""Edge-behavior coverage for the semantic diff and the review assembly.

The semantic diff and the review builder both read a model that is wider than
what one project file exercises. These tests drive the remaining contracts:

* step membership, connection mappings, calls, dependencies, and module
  add/remove records produced by real project pairs;
* statement contexts for nested sequence paths (subsequence, transition-sub,
  alternative branches) and for statements outside any reviewable block;
* review assembly for blocks that only exist on one side, blocks without a
  source file, and definition sources that are missing or already attached.

Where the public diff cannot produce a model shape (a span without a line, a
statement without a provider file), the owning helper is called directly with a
concrete model input and the returned value is asserted. Replacement-run
alignment is additionally exercised for statement shapes the current parser
does not emit, because the fallback arms exist for a parser that adds one.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from sattlint.change_review import (
    ChangeKind,
    VersionSnapshot,
    build_change_review,
    compute_relevance,
    compute_semantic_diff,
)
from sattlint.change_review._ast_normalize import AstFragment
from sattlint.change_review._code_model import (
    BlockModel,
    CodeModel,
    ConnectionModel,
    ModuleModel,
    RecordFieldOwner,
    StatementModel,
)
from sattlint.change_review._project_view import ReviewDefinition
from sattlint.change_review.facts import (
    BlockContext,
    RelevanceResult,
    SymbolFact,
)
from sattlint.change_review.review import (
    _attach_variable_sources,
    _block_source,
    _context_block_for,
    _definition_source_map,
    _end_line_for_span,
    _variable_declaration_source,
)
from sattlint.change_review.semantic_diff import (
    ChangeChange,
    _align_replacement_run,
    _block_identity,
    _classify_statement_change,
    _connection_text,
    _DefinitionDiff,
    _dependency_display_name,
    _statement_context_label,
    _statement_identity,
    _structural_context,
    _to_location,
)
from sattlint.change_review.source import SourceTextProvider, source_key
from sattlint.change_review.structure import group_changes
from sattlint.parser_api import ExpressionKind, SourceSpan, StatementKind
from tests.helpers.change_review_support import (
    CONNECTION_PROGRAM,
    FUNCTION_BLOCK_OFFICIAL,
    OFFICIAL_PROGRAM,
    SEQUENCE_OFFICIAL,
    load_pair,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# Model builders
# ---------------------------------------------------------------------------


def _version(
    *,
    definitions: tuple[ReviewDefinition, ...] = (),
    modules: tuple[ModuleModel, ...] = (),
    blocks: tuple[BlockModel, ...] = (),
    label: str = "draft",
    total_source_size: int = 0,
) -> VersionSnapshot:
    return VersionSnapshot(
        label=label,
        definitions=definitions,
        code_model=CodeModel(
            modules=modules,
            modules_by_path={module.module_path: module for module in modules},
            producers_by_key={},
            blocks_by_key={block.identity: block for block in blocks},
            blocks_touching_key={},
        ),
        entry_file=Path("/workspace/Demo.s"),
        workspace_root=Path("/workspace"),
        source_files={},
        total_source_size=total_source_size,
        program_name="Demo",
    )


def test_records_with_the_same_name_are_grouped_by_declaring_library() -> None:
    before = _version(label="official")
    draft = _version()
    records = {
        (source_key(f"{library}.s", library), 0): RecordFieldOwner("Reading", "Value", library)
        for library in ("First", "Second")
    }
    draft = replace(draft, code_model=replace(draft.code_model, record_fields=records))
    changes = tuple(
        ChangeChange(
            symbol="Reading.Value",
            module_path=(),
            kind=ChangeKind.ADDED,
            detail="Record field added",
            record_field=field,
        )
        for field in records.values()
    )

    groups = group_changes(before, draft, changes)

    assert [group.path for group in groups] == [
        ("Records", "Record Reading (First)"),
        ("Records", "Record Reading (Second)"),
    ]


def test_change_without_a_module_has_a_visible_group() -> None:
    change = ChangeChange(
        symbol="Global", module_path=(), kind=ChangeKind.DECLARATION_CHANGED, detail="Declaration changed"
    )

    (group,) = group_changes(_version(label="official"), _version(), (change,))

    assert group.path == ("Other changes",)
    assert not group.projected_only


def test_change_without_a_code_block_keeps_its_module_group() -> None:
    change = ChangeChange(
        symbol="Demo.Inner", module_path=("Demo", "Inner"), kind=ChangeKind.IMPLEMENTATION_CHANGED, detail="Changed"
    )

    (group,) = group_changes(_version(label="official"), _version(), (change,))

    assert group.path == ("Base picture", "Submodules", "Inner")
    assert group.symbol == "Inner"


def _definition(
    canonical_path: str,
    *,
    kind: str = "local",
    datatype: str | None = "integer",
    declaration_span: SourceSpan | None = None,
    source_file: str | None = "Demo.s",
) -> ReviewDefinition:
    module_path = tuple(canonical_path.split(".")[:-1])
    return ReviewDefinition(
        canonical_path=canonical_path,
        kind=kind,
        datatype=datatype,
        declaration_module_path=module_path,
        display_module_path=module_path,
        source_file=source_file,
        declaration_span=declaration_span,
    )


def _statement(
    key: tuple[str | int, ...],
    *,
    fingerprint: AstFragment = b"",
    span: SourceSpan | None = None,
    source_file: str | None = "Demo.s",
    produced_keys: tuple[tuple[str, ...], ...] = (),
    node_type: str = "statement",
    shape: tuple[object, ...] = (),
) -> StatementModel:
    return StatementModel(
        key=key,
        node_type=node_type,
        fingerprint=fingerprint,
        span=span,
        source_file=source_file,
        produced_keys=produced_keys,
        shape=shape,
    )


def _module_model(structure: dict[str, tuple[tuple[str, str | None], ...]] | None = None) -> ModuleModel:
    return ModuleModel(
        module_path=("Demo",),
        kind="BP",
        name="Demo",
        origin_file="Demo.s",
        origin_library=None,
        statements=(),
        blocks=(),
        dependency_keys=frozenset(),
        declaration_span=None,
        sequence_structure=structure or {},
        code_source_id=1,
    )


def _block(
    *,
    kind: str = "equation",
    name: str = "Main",
    statements: tuple[StatementModel, ...] = (),
    line_start: int | None = 2,
    last_span: SourceSpan | None = None,
    source_file: str | None = "Demo.s",
    declaration_span: SourceSpan | None = None,
) -> BlockModel:
    return BlockModel(
        module_path=("Demo",),
        kind=kind,
        name=name,
        statements=statements,
        reads_keys=frozenset(),
        writes_keys=frozenset(),
        line_start=line_start,
        last_span=last_span,
        source_file=source_file,
        declaration_span=declaration_span,
    )


def _provider(tmp_path: Path, text: str = "line one\nline two\nline three\n") -> SourceTextProvider:
    path = tmp_path / "Demo.s"
    path.write_bytes(text.encode("windows-1252"))
    return SourceTextProvider({source_key("Demo.s", None): path})


def _span(start: int, end: int, line: int, column: int = 1) -> SourceSpan:
    return SourceSpan(start=start, end=end, line=line, column=column)


def _diff(official: VersionSnapshot, draft: VersionSnapshot):
    return compute_semantic_diff(official, draft)


def _diff_with_snippets(official: VersionSnapshot, draft: VersionSnapshot):
    provider = SourceTextProvider({**official.source_files, **draft.source_files})

    def snippet_fn(source_file: str | None, source_library: str | None, span: object) -> str | None:
        start = getattr(span, "start", None)
        end = getattr(span, "end", None)
        if not isinstance(start, int) or not isinstance(end, int):
            return None
        return provider.snippet(source_file, start, end, library=source_library)

    return compute_semantic_diff(official, draft, snippet_fn=snippet_fn)


# ---------------------------------------------------------------------------
# Statement context labels
# ---------------------------------------------------------------------------


def test_statement_context_label_is_none_outside_a_reviewable_block():
    assert _statement_context_label(()) is None
    assert _statement_context_label(("connection", "Open")) is None


SUBSEQUENCE_PROGRAM = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   StartCmd: boolean := False;
   Status: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE MainSeq (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Idle
         ENTERCODE
            Status = 0;
      SEQTRANSITION TrStart WAIT_FOR StartCmd
      SUBSEQTRANSITION TrSub
         SEQTRANSITION TrSubGo WAIT_FOR StartCmd
         SEQSTEP SubStep
            ENTERCODE
               Status = 7;
      ENDSUBSEQTRANSITION
      SUBSEQUENCE WorkPhase
         SEQSTEP WorkEntry
            ENTERCODE
               Status = 2;
         SEQTRANSITION TrWorkLoop WAIT_FOR True
      ENDSUBSEQUENCE
   ENDSEQUENCE
ENDDEF (*BasePicture*);
"""

SUBSEQUENCE_DRAFT = (
    SUBSEQUENCE_PROGRAM.replace(
        "    ) : MODULEDEFINITION DateCode_ 1",
        "    ) : MODULEDEFINITION DateCode_ 2",
    )
    .replace("Status = 7;", "Status = 8;")
    .replace("Status = 2;", "Status = 3;")
)


def test_nested_subsequence_and_transition_sub_paths_are_named(tmp_path: Path):
    official, draft, _cfg = load_pair(tmp_path, SUBSEQUENCE_PROGRAM, SUBSEQUENCE_DRAFT)

    changes = _diff(official, draft)

    contexts = {change.statement_context for change in changes}
    assert "sequence MainSeq > transition sub TrSub > step SubStep (enter)" in contexts
    assert "sequence MainSeq > subsequence WorkPhase > step WorkEntry (enter)" in contexts
    assert all(change.kind is ChangeKind.EXPRESSION_CHANGED for change in changes)


ALTERNATIVE_PROGRAM = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   StartCmd: boolean := False;
   Status: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE MainSeq (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Idle
         ENTERCODE
            Status = 0;
      SEQTRANSITION TrGo WAIT_FOR StartCmd
      ALTERNATIVESEQ
         SEQTRANSITION TrA WAIT_FOR StartCmd
      ALTERNATIVEBRANCH
         SEQTRANSITION TrB1 WAIT_FOR StartCmd
         SEQTRANSITION TrB2 WAIT_FOR Status > 1
         SEQTRANSITION TrB3 WAIT_FOR True
         SEQSTEP PathB
            ENTERCODE
               Status = 2;
      ENDALTERNATIVE
   ENDSEQUENCE
ENDDEF (*BasePicture*);
"""


def test_branch_transition_beyond_top_level_nodes_has_no_state_context(tmp_path: Path):
    draft_text = ALTERNATIVE_PROGRAM.replace(
        "    ) : MODULEDEFINITION DateCode_ 1",
        "    ) : MODULEDEFINITION DateCode_ 2",
    ).replace(
        "SEQTRANSITION TrB3 WAIT_FOR True",
        "SEQTRANSITION TrB3 WAIT_FOR NOT StartCmd",
    )
    official, draft, _cfg = load_pair(tmp_path, ALTERNATIVE_PROGRAM, draft_text)

    changes = _diff(official, draft)

    assert len(changes) == 1
    change = changes[0]
    assert change.kind is ChangeKind.TRANSITION_CHANGED
    assert change.statement_context == "sequence MainSeq > branch #1 > transition"
    assert change.sequence_name == "MainSeq"
    assert change.previous_state is None
    assert change.next_state is None


@pytest.mark.parametrize(
    ("key", "structure", "expected"),
    [
        (("sequence", "MainSeq"), {}, ("MainSeq", None, None, None)),
        (
            ("sequence", "MainSeq", "transition", "first"),
            {"MainSeq": (("step", "Idle"),)},
            ("MainSeq", None, None, None),
        ),
        (
            ("sequence", "MainSeq", "transition", 4),
            {"MainSeq": (("step", "Idle"), ("transition", "Go"))},
            ("MainSeq", None, None, None),
        ),
        (
            ("sequence", "MainSeq", "transition", 1),
            {"MainSeq": (("step", "Idle"), ("transition", "Go"), ("step", "Done"))},
            ("MainSeq", "Idle", "Done", None),
        ),
    ],
)
def test_structural_context_reads_only_known_step_and_transition_positions(
    key: tuple[str | int, ...],
    structure: dict[str, tuple[tuple[str, str | None], ...]],
    expected: tuple[str | None, str | None, str | None, str | None],
):
    assert _structural_context(_statement(key), _module_model(structure)) == expected


# ---------------------------------------------------------------------------
# Locations, declarations, and block identity
# ---------------------------------------------------------------------------


def test_location_without_a_span_keeps_the_file_but_no_position():
    location = _to_location("Demo.s", None)

    assert location is not None
    assert location.file == "Demo.s"
    assert location.line is None
    assert location.column is None


def test_added_kindless_symbol_reports_kind_and_no_location():
    definition = _definition("Demo.Kindless", kind="moduletype", datatype=None, declaration_span=None)
    changes = _DefinitionDiff(_version(label="official"), _version(definitions=(definition,))).changes()

    assert len(changes) == 1
    added = changes[0]
    assert added.kind is ChangeKind.ADDED
    assert added.draft == "moduletype"
    assert added.location is not None
    assert added.location.line is None
    assert added.containing_symbol is None


def test_replacement_run_pairs_statements_without_a_classifiable_shape():
    official = [_statement(("equation", "Main", 0), fingerprint=b"")]
    draft = [_statement(("equation", "Main", 0), fingerprint=b"")]

    paired, removed, added = _align_replacement_run(official, draft)

    assert paired == [(official[0], draft[0])]
    assert removed == []
    assert added == []


def test_replacement_run_pairs_unknown_parser_nodes_of_one_type():
    fingerprint = b"custom-node"
    official = [_statement(("equation", "Main", 0), fingerprint=fingerprint)]
    draft = [_statement(("equation", "Main", 0), fingerprint=fingerprint)]

    paired, removed, added = _align_replacement_run(official, draft)

    assert paired == [(official[0], draft[0])]
    assert removed == []
    assert added == []


def _assignment_fingerprint(target_node: str) -> AstFragment:
    return f"assignment-{target_node}".encode()


def _assignment_shape(target_node: str) -> tuple[object, ...]:
    return ("assignment", ("dc", target_node, ()), ("value", "int"))


def test_replacement_run_keeps_assignments_with_unknown_targets_apart():
    official = [
        _statement(
            ("equation", "Main", 0),
            fingerprint=_assignment_fingerprint("IndexedTarget"),
            shape=_assignment_shape("IndexedTarget"),
        )
    ]
    draft = [
        _statement(
            ("equation", "Main", 0),
            fingerprint=_assignment_fingerprint("MemberTarget"),
            shape=_assignment_shape("MemberTarget"),
        )
    ]

    paired, removed, added = _align_replacement_run(official, draft)

    assert paired == []
    assert removed == official
    assert added == draft


def _call_statement_fingerprint(call_node: str) -> AstFragment:
    return f"call-stmt-{call_node}".encode()


def _call_statement_shape(call_node: str) -> tuple[object, ...]:
    return ("callstmt", ("call", call_node, 0))


def test_replacement_run_keeps_call_statements_with_unknown_calls_apart():
    official = [
        _statement(
            ("equation", "Main", 0),
            fingerprint=_call_statement_fingerprint("ProcCall"),
            shape=_call_statement_shape("ProcCall"),
        )
    ]
    draft = [
        _statement(
            ("equation", "Main", 0),
            fingerprint=_call_statement_fingerprint("MethodCall"),
            shape=_call_statement_shape("MethodCall"),
        )
    ]

    paired, removed, added = _align_replacement_run(official, draft)

    assert paired == []
    assert removed == official
    assert added == draft


def test_statement_identity_covers_assignments_calls_and_fallbacks() -> None:
    assignment = _statement(("equation", "Main", 0), shape=("assignment", ("varref", "Flow"), ("value", "int")))
    assignment_shape = _statement(("equation", "Main", 0), shape=("assignment", "not-a-target", ("value", "int")))
    call = _statement(("equation", "Main", 0), shape=("callstmt", ("call", "Tick", 0)))
    call_without_tuple = _statement(("equation", "Main", 0), shape=("callstmt", "not-a-call"))
    conditional = _statement(("equation", "Main", 0), shape=("if", ("tuple", ())))
    unknown = _statement(("equation", "Main", 0), shape=("dc", "CustomNode", ()))
    other = _statement(("equation", "Main", 0), shape=("value", "int"))

    assert _statement_identity(assignment) == ("assignment", "FLOW")
    assert _statement_identity(assignment_shape) == ("assignment-shape", "not-a-target")
    assert _statement_identity(call) == ("call", "TICK")
    assert _statement_identity(call_without_tuple) == ("shape", ("callstmt", "not-a-call"))
    assert _statement_identity(conditional) == ("if", "if")
    assert _statement_identity(unknown) == ("dc", "CustomNode")
    assert _statement_identity(other) == ("shape", ("value", "int"))


def test_statement_without_a_block_key_has_no_block_identity():
    assert _block_identity(_statement(())) == (None, None)
    assert _block_identity(_statement(("equation", "Main", 0))) == ("equation", "Main")


# ---------------------------------------------------------------------------
# Connections
# ---------------------------------------------------------------------------


def test_connection_added_and_removed_records_name_the_mapping(tmp_path: Path):
    without_mapping = CONNECTION_PROGRAM.replace(") : ValveType (\n      Open => StartCmd);", ") : ValveType;")
    official, draft, _cfg = load_pair(tmp_path, CONNECTION_PROGRAM, without_mapping)

    removed = [change for change in _diff(official, draft) if change.kind is ChangeKind.CONNECTION_CHANGED]
    assert [change.detail for change in removed] == ["Connection 'Open' removed"]
    assert removed[0].official == "Open => StartCmd"
    assert removed[0].draft is None

    official_reverse, draft_reverse, _cfg = load_pair(tmp_path, without_mapping, CONNECTION_PROGRAM)
    added = [
        change for change in _diff(official_reverse, draft_reverse) if change.kind is ChangeKind.CONNECTION_CHANGED
    ]
    assert [change.detail for change in added] == ["Connection 'Open' added"]
    assert added[0].draft == "Open => StartCmd"
    assert added[0].official is None


@pytest.mark.parametrize(
    ("official_source", "draft_source", "official_text", "draft_text"),
    [
        ("Open => True", "Open => False", "Open => TRUE", "Open => FALSE"),
        ("Open => 1", "Open => 2", "Open => 1", "Open => 2"),
        ('Open => "one"', 'Open => "two"', 'Open => "one"', 'Open => "two"'),
        ("Open => StartCmd", "Open => GLOBAL StartCmd", "Open => StartCmd", "Open => GLOBAL StartCmd"),
        ("Open => GLOBAL True", "Open => GLOBAL False", "Open => GLOBAL", "Open => GLOBAL"),
    ],
)
def test_connection_source_text_covers_literal_and_global_forms(
    official_source: str,
    draft_source: str,
    official_text: str,
    draft_text: str,
    tmp_path: Path,
):
    official, draft, _cfg = load_pair(
        tmp_path,
        CONNECTION_PROGRAM.replace("Open => StartCmd", official_source),
        CONNECTION_PROGRAM.replace("Open => StartCmd", draft_source),
    )

    changes = [change for change in _diff(official, draft) if change.kind is ChangeKind.CONNECTION_CHANGED]

    assert len(changes) == 1
    assert changes[0].official == official_text
    assert changes[0].draft == draft_text


def test_connection_without_a_source_renders_an_explicit_none():
    connection = ConnectionModel(
        target="Open",
        source_type="value",
        source_name=None,
        source_literal=None,
        is_global=False,
        is_duration=False,
        span=None,
        source_file=None,
        source_library=None,
    )

    assert _connection_text(connection) == "Open => <none>"


# ---------------------------------------------------------------------------
# Steps, modules, calls, dependencies
# ---------------------------------------------------------------------------


def test_removed_step_is_reported_as_a_step_removal(tmp_path: Path):
    without_fill = SEQUENCE_OFFICIAL.replace(
        "    ) : MODULEDEFINITION DateCode_ 1",
        "    ) : MODULEDEFINITION DateCode_ 2",
    ).replace(
        "      SEQTRANSITION TrGo WAIT_FOR StartCmd\n      SEQSTEP Fill\n         ENTERCODE\n            Status = 1;\n",
        "      SEQTRANSITION TrGo WAIT_FOR StartCmd\n",
    )
    official, draft, _cfg = load_pair(tmp_path, SEQUENCE_OFFICIAL, without_fill)

    changes = _diff(official, draft)
    steps = [change for change in changes if change.kind is ChangeKind.S88_CHANGED]

    assert [change.detail for change in steps] == ["Step 'Fill' removed from sequence 'MainSeq'"]
    assert steps[0].official == "Fill"
    assert steps[0].draft is None


def test_removed_module_keeps_the_connection_of_the_surviving_module(tmp_path: Path):
    with_second_pump = FUNCTION_BLOCK_OFFICIAL.replace(
        "      Speed => SpeedRef);",
        "      Speed => SpeedRef);\n"
        "   Pump2 Invocation\n"
        "      ( 0.5 , 0.0 , 0.0 , 0.5 , 0.5\n"
        "       ) : PumpType (\n"
        "      Speed => SpeedRef);",
    )
    official, draft, _cfg = load_pair(tmp_path, with_second_pump, FUNCTION_BLOCK_OFFICIAL)

    changes = _diff(official, draft)

    removed = [change for change in changes if change.detail == "Module removed"]
    assert [change.module_path for change in removed] == [("Demo", "Pump2")]
    assert removed[0].symbol == "Demo.Pump2"
    assert not [change for change in changes if change.detail == "Module added"]


def test_added_call_is_reported_for_the_calling_module(tmp_path: Path):
    with_call = OFFICIAL_PROGRAM.replace(
        "    ) : MODULEDEFINITION DateCode_ 1",
        "    ) : MODULEDEFINITION DateCode_ 2",
    ).replace("      Flow = 0;", "      Flow = 0;\n      Flow = GetTime();")
    official, draft, _cfg = load_pair(tmp_path, OFFICIAL_PROGRAM, with_call)

    calls = [change for change in _diff(official, draft) if change.kind is ChangeKind.CALL_CHANGED]

    assert [change.detail for change in calls] == ["Call to 'GETTIME' added"]
    assert calls[0].draft == "GETTIME"
    assert calls[0].official is None


def test_statement_removed_and_added_for_a_replaced_call_statement(tmp_path: Path):
    official_text = OFFICIAL_PROGRAM.replace(
        "    ) : MODULEDEFINITION DateCode_ 1",
        "    ) : MODULEDEFINITION DateCode_ 2",
    ).replace("      Flow = 0;", "      Flow = 0;\n      abs(Flow);")
    draft_text = official_text.replace(
        "    ) : MODULEDEFINITION DateCode_ 2",
        "    ) : MODULEDEFINITION DateCode_ 3",
    ).replace("      abs(Flow);", "      cos(Flow);")
    official, draft, _cfg = load_pair(tmp_path, official_text, draft_text)

    changes = _diff_with_snippets(official, draft)

    added = [change for change in changes if change.kind is ChangeKind.ADDED]
    removed = [change for change in changes if change.kind is ChangeKind.REMOVED]
    assert [change.draft for change in added] == ["cos(Flow);"]
    assert [change.official for change in removed] == ["abs(Flow);"]


CALL_SHARING_PROGRAM = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   CalcType = MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      Sink: real := 0.0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Calc COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      Sink = abs(Sink);
   ENDDEF (*CalcType*);

SUBMODULES
   A Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : CalcType;
   B Invocation
      ( 0.5 , 0.0 , 0.0 , 0.5 , 0.5
       ) : CalcType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""


def test_call_changes_are_reported_once_for_instances_sharing_one_type(tmp_path: Path):
    official, draft, _cfg = load_pair(
        tmp_path,
        CALL_SHARING_PROGRAM,
        CALL_SHARING_PROGRAM.replace(
            "   CalcType = MODULEDEFINITION DateCode_ 1",
            "   CalcType = MODULEDEFINITION DateCode_ 2",
        ).replace("abs(Sink)", "cos(Sink)"),
    )

    changes = _diff(official, draft)
    call_changes = [change for change in changes if change.kind is ChangeKind.CALL_CHANGED]

    assert [(change.symbol, change.detail) for change in call_changes] == [
        ("Demo.A", "Call to 'COS' added"),
        ("Demo.A", "Call to 'ABS' removed"),
    ]
    assert not [change for change in changes if change.module_path == ("Demo", "B")]


def test_dependency_display_name_falls_back_to_the_canonical_key():
    known = _definition("Demo.Known")

    names = {("DEMO", "KNOWN"): known.canonical_path}
    assert _dependency_display_name(("DEMO", "KNOWN"), names) == "Demo.Known"
    assert _dependency_display_name(("DEMO", "MISSING"), names) == "DEMO.MISSING"


def test_nested_symbol_additions_and_removals_are_summarized_without_hiding_independent_changes():
    official = _version(
        definitions=(
            _definition("Demo.Old", kind="record"),
            _definition("Demo.Old.Field"),
            _definition("Demo.Old.Field.Child"),
            _definition("Demo.Unchanged"),
        ),
        label="official",
    )
    draft = _version(
        definitions=(
            _definition("Demo.New", kind="record"),
            _definition("Demo.New.Field"),
            _definition("Demo.Other"),
            _definition("Demo.Unchanged"),
        ),
    )

    changes = _DefinitionDiff(official, draft).changes()

    assert [(change.symbol, change.detail) for change in changes] == [
        ("Demo.New", "Symbol added (1 nested symbols)"),
        ("Demo.Other", "Symbol added"),
        ("Demo.Old", "Symbol removed (2 nested symbols)"),
    ]


def test_symbol_only_changes_do_not_expand_unrelated_call_context():
    official = _version(definitions=(_definition("Demo.Old"),), label="official")
    draft = _version(definitions=(_definition("Demo.New"),))
    changes = _DefinitionDiff(official, draft).changes()

    relevance = compute_relevance(official, draft, changes)

    assert relevance.change_contexts == ()
    assert relevance.relevant_blocks == ()


def test_empty_versions_produce_no_changes():
    assert _diff(_version(label="official"), _version()) == []


def test_a_version_diffed_against_itself_reports_no_changes(tmp_path: Path):
    version, _draft, _cfg = load_pair(tmp_path, OFFICIAL_PROGRAM, OFFICIAL_PROGRAM)

    assert _diff(version, version) == []


# ---------------------------------------------------------------------------
# Review: block sources
# ---------------------------------------------------------------------------


def test_block_without_source_file_has_no_source(tmp_path: Path):
    block = _block(source_file=None)

    assert _block_source(_provider(tmp_path), block) == (None, None, None, None)


def test_block_source_uses_the_statement_extents_when_anchors_are_missing(tmp_path: Path):
    statements = (
        _statement(("equation", "Main", 0), span=_span(0, 11, 1)),
        _statement(("equation", "Main", 1), span=_span(13, 17, 2)),
    )
    block = _block(statements=statements, line_start=None, last_span=None)

    source, file_name, line_start, line_end = _block_source(_provider(tmp_path), block)

    assert (file_name, line_start, line_end) == ("Demo.s", 1, 2)
    assert source is not None
    assert source.splitlines() == ["line one", "line two"]


def test_block_without_statements_or_anchor_has_no_source(tmp_path: Path):
    block = _block(line_start=None)

    assert _block_source(_provider(tmp_path), block) == (None, "Demo.s", None, None)


def test_block_without_a_last_span_ends_on_its_first_line(tmp_path: Path):
    block = _block(statements=(), line_start=3, last_span=None)

    source, _file_name, line_start, line_end = _block_source(_provider(tmp_path), block)

    assert (line_start, line_end) == (3, 3)
    assert source == "line three"


@dataclass(frozen=True)
class _SpanWithoutLine:
    """A span-like object the review treats as position-less."""

    start: int
    end: int
    line: None = None
    column: None = None


def test_block_with_a_position_less_last_span_ends_on_its_first_line(tmp_path: Path):
    block = _block(
        statements=(_statement(("equation", "Main", 0), span=_span(0, 11, 1)),),
        line_start=1,
        last_span=_SpanWithoutLine(start=0, end=11),  # pyright: ignore[reportArgumentType]
    )

    _source, _file_name, line_start, line_end = _block_source(_provider(tmp_path), block)

    assert (line_start, line_end) == (1, 1)


def test_end_line_for_span_of_a_missing_file_returns_the_span_line(tmp_path: Path):
    provider = _provider(tmp_path)

    assert _end_line_for_span(provider, "Missing.s", 4, 0, 3) == 4


# ---------------------------------------------------------------------------
# Review: parser declaration spans
# ---------------------------------------------------------------------------


def test_block_source_uses_the_parser_declaration_span(tmp_path: Path) -> None:
    block = _block(
        line_start=3,
        last_span=None,
        declaration_span=SourceSpan(start=0, end=17, line=1, column=1),
    )

    source, file_name, line_start, line_end = _block_source(_provider(tmp_path), block)

    assert (file_name, line_start, line_end) == ("Demo.s", 1, 2)
    assert source == "line one\nline two"


def test_block_source_without_declaration_span_uses_statement_extents(tmp_path: Path) -> None:
    block = _block(
        statements=(_statement(("equation", "Main", 0), span=SourceSpan(start=0, end=8, line=1, column=1)),),
        line_start=None,
        last_span=None,
    )

    source, file_name, line_start, line_end = _block_source(_provider(tmp_path), block)

    assert (file_name, line_start, line_end) == ("Demo.s", 1, 1)
    assert source == "line one"


# ---------------------------------------------------------------------------
# Review: definition and declaration sources
# ---------------------------------------------------------------------------


def test_definition_source_map_skips_statements_it_cannot_slice(tmp_path: Path):
    provider = _provider(tmp_path)
    statements = (
        _statement(("equation", "Main", 0), span=None, produced_keys=(("demo", "no_span"),)),
        _statement(
            ("equation", "Main", 1),
            span=_span(0, 8, 1),
            source_file=None,
            produced_keys=(("demo", "no_file"),),
        ),
        _statement(
            ("equation", "Main", 2),
            span=_span(0, 8, 1),
            source_file="Other.s",
            produced_keys=(("demo", "missing_file"),),
        ),
        _statement(("equation", "Main", 3), span=_span(0, 8, 1), produced_keys=(("demo", "kept"),)),
    )
    version = _version(blocks=(_block(statements=statements),))

    assert _definition_source_map(provider, version) == {("demo", "kept"): "line one"}


def test_variable_without_any_definition_has_no_declaration_source(tmp_path: Path):
    fact = SymbolFact(symbol="Demo.Unknown", name="Unknown", role="read", reason="Read", priority=10)

    assert _variable_declaration_source(_provider(tmp_path), fact, {}, {}) is None


def test_declaration_source_skips_a_definition_without_a_declaration_span(tmp_path: Path):
    fact = SymbolFact(symbol="Demo.Level", name="Level", role="read", reason="Read", priority=10)
    draft_definitions = {
        ("DEMO", "LEVEL"): _definition("Demo.Level", declaration_span=None),
    }
    official_definitions = {
        ("DEMO", "LEVEL"): _definition("Demo.Level", declaration_span=_span(0, 8, 1)),
    }

    source = _variable_declaration_source(
        _provider(tmp_path),
        fact,
        official_definitions,
        draft_definitions,
    )

    assert source == "line one"


def test_declaration_source_uses_the_snippet_when_the_file_name_is_missing(tmp_path: Path):
    fact = SymbolFact(symbol="Demo.Level", name="Level", role="read", reason="Read", priority=10)
    definitions = {
        ("DEMO", "LEVEL"): _definition("Demo.Level", declaration_span=_span(0, 8, 1), source_file=None),
    }

    assert _variable_declaration_source(_provider(tmp_path), fact, {}, definitions) is None


def test_declaration_source_falls_back_to_the_span_snippet(tmp_path: Path):
    fact = SymbolFact(symbol="Demo.Level", name="Level", role="read", reason="Read", priority=10)
    definitions = {
        ("DEMO", "LEVEL"): _definition("Demo.Level", declaration_span=_span(0, 8, 99)),
    }

    assert _variable_declaration_source(_provider(tmp_path), fact, {}, definitions) == "line one"


def test_declaration_source_is_none_when_the_span_cannot_be_sliced(tmp_path: Path):
    fact = SymbolFact(symbol="Demo.Level", name="Level", role="read", reason="Read", priority=10)
    definitions = {
        ("DEMO", "LEVEL"): _definition("Demo.Level", declaration_span=_span(0, 500, 99)),
    }

    assert _variable_declaration_source(_provider(tmp_path), fact, {}, definitions) is None


def test_variable_sources_are_only_filled_when_missing(tmp_path: Path):
    populated = SymbolFact(
        symbol="Demo.Level",
        name="Level",
        role="read",
        reason="Read",
        priority=10,
        declaration_source="declared",
        official_definition_source="official",
        draft_definition_source="draft",
    )

    enriched = _attach_variable_sources(
        (populated,),
        official=_version(label="official"),
        draft=_version(),
        provider=_provider(tmp_path),
    )

    assert enriched == (populated,)


def test_variable_definition_sources_come_from_each_version(tmp_path: Path):
    fact = SymbolFact(symbol="Demo.Level", name="Level", role="read", reason="Read", priority=10)
    statement = _statement(
        ("equation", "Main", 0),
        span=_span(0, 8, 1),
        produced_keys=(("DEMO", "LEVEL"),),
    )
    block = _block(statements=(statement,))
    official = _version(blocks=(block,), label="official")
    draft = _version(blocks=(block,))

    enriched = _attach_variable_sources((fact,), official=official, draft=draft, provider=_provider(tmp_path))

    assert enriched[0].official_definition_source == "line one"
    assert enriched[0].draft_definition_source == "line one"
    assert enriched[0].declaration_source is None


# ---------------------------------------------------------------------------
# Review: context block assembly
# ---------------------------------------------------------------------------


def _block_context(
    *,
    role: str = "changed",
    kind: str = "equation",
    name: str = "Main",
    module_path: tuple[str, ...] = ("Demo",),
) -> BlockContext:
    return BlockContext(
        module_path=module_path,
        kind=kind,
        name=name,
        role=role,
        reasons=("Changed here",),
        reads=(),
        writes=(),
    )


def _context_for(
    context: BlockContext,
    *,
    official: VersionSnapshot,
    draft: VersionSnapshot,
    provider: SourceTextProvider,
):
    return _context_block_for(context, official=official, draft=draft, provider=provider)


def test_context_block_missing_from_both_versions_is_dropped(tmp_path: Path):
    context = _block_context()

    assert (
        _context_for(
            context,
            official=_version(label="official"),
            draft=_version(),
            provider=_provider(tmp_path),
        )
        is None
    )


def test_changed_block_present_only_in_the_draft_uses_the_draft_location(tmp_path: Path):
    block = _block()
    draft = _version(blocks=(block,))

    result = _context_for(
        _block_context(),
        official=_version(label="official"),
        draft=draft,
        provider=_provider(tmp_path),
    )

    assert result is not None
    assert result.official_file is None
    assert result.draft_file == "Demo.s"
    assert result.file == "Demo.s"
    assert result.line_start == 2
    assert result.draft_line_start == 2
    assert result.official_source is None
    assert result.draft_source is not None
    assert result.official_line_start is None


def test_changed_block_present_only_in_the_official_uses_the_official_location(tmp_path: Path):
    block = _block()
    official = _version(blocks=(block,), label="official")

    result = _context_for(
        _block_context(),
        official=official,
        draft=_version(),
        provider=_provider(tmp_path),
    )

    assert result is not None
    assert result.official_file == "Demo.s"
    assert result.draft_file is None
    assert result.file == "Demo.s"
    assert result.line_start == 2
    assert result.official_line_start == 2
    assert result.official_source is not None
    assert result.draft_source is None
    assert result.draft_line_start is None


def test_related_block_without_a_source_file_keeps_only_its_line_anchor(tmp_path: Path):
    block = _block(source_file=None)
    draft = _version(blocks=(block,))

    result = _context_for(
        _block_context(role="related"),
        official=_version(label="official"),
        draft=draft,
        provider=_provider(tmp_path),
    )

    assert result is not None
    assert result.file is None
    assert result.line_start == 2
    assert result.line_end is None
    assert result.source is None
    assert result.official_source is None
    assert result.draft_source is None


def test_related_block_uses_its_last_span_for_the_end_line(tmp_path: Path):
    block = _block(source_file=None, last_span=_span(0, 8, 3))
    draft = _version(blocks=(block,))

    result = _context_for(
        _block_context(role="related"),
        official=_version(label="official"),
        draft=draft,
        provider=_provider(tmp_path),
    )

    assert result is not None
    assert result.line_start == 2
    assert result.line_end == 3


def test_review_skips_relevant_blocks_without_a_matching_block_model(tmp_path: Path):
    block = _block()
    draft = _version(blocks=(block,))
    relevance = RelevanceResult(
        change_contexts=(),
        relevant_blocks=(
            _block_context(),
            _block_context(name="Missing"),
        ),
        relevant_variables=(),
    )

    review = build_change_review(
        _version(label="official"),
        draft,
        [],
        relevance,
        snippet_provider=_provider(tmp_path),
    )

    assert [context.name for context in review.context] == ["Main"]
    assert review.size_stats.relevant_block_count == 1
    assert review.size_stats.contextual_block_count == 0


def test_review_change_without_a_context_is_kept_unchanged(tmp_path: Path):
    change = ChangeChange(symbol="Demo.X", module_path=("Demo",), kind=ChangeKind.ADDED, detail="Symbol added")
    relevance = RelevanceResult(
        change_contexts=(),
        relevant_blocks=(),
        relevant_variables=(),
    )

    review = build_change_review(
        _version(label="official"),
        _version(),
        [change],
        relevance,
        snippet_provider=_provider(tmp_path),
    )

    assert review.changes[0] == change
    assert review.changes[0].semantic_context is None


def test_statement_classification_uses_parser_statement_and_expression_kinds() -> None:
    assignment = StatementModel(
        key=("equation", "Main", 0),
        node_type="statement",
        fingerprint=b"",
        span=None,
        source_file=None,
        statement_kind=StatementKind.ASSIGNMENT,
    )
    call = StatementModel(
        key=("equation", "Main", 0),
        node_type="statement",
        fingerprint=b"",
        span=None,
        source_file=None,
        statement_kind=StatementKind.FUNC_CALL_STMT,
    )
    compared = StatementModel(
        key=("equation", "Main", 0),
        node_type="statement",
        fingerprint=b"",
        span=None,
        source_file=None,
        statement_kind=StatementKind.ASSIGNMENT,
        expression_kind=ExpressionKind.COMPARE,
    )
    boolean = StatementModel(
        key=("equation", "Main", 0),
        node_type="statement",
        fingerprint=b"",
        span=None,
        source_file=None,
        statement_kind=StatementKind.ASSIGNMENT,
        expression_kind=ExpressionKind.BOOL_OP,
    )

    assert _classify_statement_change(assignment, call) is ChangeKind.STATEMENT_CHANGED
    assert _classify_statement_change(compared, boolean) is ChangeKind.STATEMENT_CHANGED


def test_unchanged_module_type_instance_has_no_changes(tmp_path: Path) -> None:
    official, draft, _cfg = load_pair(tmp_path, FUNCTION_BLOCK_OFFICIAL, FUNCTION_BLOCK_OFFICIAL)

    assert compute_semantic_diff(official, draft) == []


def test_manual_versions_without_fingerprints_skip_equal_modules() -> None:
    module = _module_model()
    official = _version(label="official", modules=(module,))
    draft = _version(label="draft", modules=(module,))

    assert compute_semantic_diff(official, draft) == []


def test_manual_versions_with_equal_fingerprints_skip_equal_modules() -> None:
    module = _module_model()
    official = replace(
        _version(label="official", modules=(module,)),
        module_fingerprints={("Demo",): b"same"},
    )
    draft = replace(
        _version(label="draft", modules=(module,)),
        module_fingerprints={("Demo",): b"same"},
    )

    assert compute_semantic_diff(official, draft) == []

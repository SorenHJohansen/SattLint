# pyright: reportPrivateUsage=false
"""Behaviour tests for the dataflow site walkers, state tracking, and reporting.

Each case pins a divergent outcome: a skipped reference, a deduplicated
finding, an invalidated state key, or a site that cannot share a scan with
itself. The tests intentionally reach private seams because the helpers under
test are the contracts the analyzers compose.
"""

from __future__ import annotations

from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
    Equation,
    FrameModule,
    InteractObject,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleTypeInstance,
    ScalarDatatype,
    Sequence,
    SFCCodeBlocks,
    SFCStep,
    SFCSubsequence,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    CodeComment,
    Compare,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    SLExpression,
    VarRef,
)
from sattline_parser.models.tails import VarTail

from sattlint.analyzers.dataflow import DataflowAnalyzer, analyze_dataflow
from sattlint.analyzers.dataflow._dataflow_common import (
    CONSTANT_TRACE_PREFIX,
    INITIALIZED,
    PENDING_PREFIX,
    PendingWrite,
    ResolvedRef,
    StateMap,
)
from sattlint.analyzers.dataflow._dataflow_non_state_sites import (
    _format_site_summary,
    _group_site_accesses,
    _record_ref,
    _ref_full_name,
    _SiteAccess,
    _SiteKey,
    _sites_can_share_a_scan,
    _step_has_direct_self_loop,
)
from sattlint.analyzers.framework import Issue
from sattlint.resolution.scope import ScopeContext
from sattlint.utils.casefolding import identifier_key


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str, state: str | None = None) -> VarRef:
    return VarRef(name=name, state=state)


def _assign(name: str, value: SLExpression) -> Assignment:
    return Assignment(target=_varref(name), value=value)


def _compare(name: str, operator: str, value: int) -> Compare:
    return Compare(left=_varref(name), op=operator, right=value)


def _variable(
    name: str,
    *,
    datatype: ScalarDatatype | str = ScalarDatatype.INTEGER,
    state: bool = False,
    init_value: int | None = None,
) -> Variable:
    return Variable(name=name, datatype=datatype, state=state, init_value=init_value)


def _equation(code: list[CodeItem]) -> Equation:
    return Equation(name="Main", position=(0.0, 0.0), size=(1.0, 1.0), code=code)


def _picture(
    code: list[CodeItem],
    *,
    variables: list[Variable] | None = None,
    sequences: list[Sequence] | None = None,
    moduledef: ModuleDef | None = None,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        localvariables=[] if variables is None else variables,
        submodules=[] if submodules is None else submodules,
        modulecode=ModuleCode(
            equationblocks=[_equation(code)] if code else [],
            sequences=[] if sequences is None else sequences,
        ),
        moduledef=moduledef,
    )


def _analyzer(picture: BasePicture) -> DataflowAnalyzer:
    return DataflowAnalyzer(picture)


def _root_context(analyzer: DataflowAnalyzer) -> ScopeContext:
    return analyzer._build_scope_context(
        list(analyzer.bp.localvariables or []),
        param_mappings={},
        module_path=["Root"],
        current_library=None,
        parent_context=None,
    )


def _issues_of_kind(picture: BasePicture, kind: str) -> list[Issue]:
    return [issue for issue in analyze_dataflow(picture).issues if issue.kind == kind]


def _state_access(
    *,
    module_path: tuple[str, ...] = ("Root",),
    symbol_key: tuple[str, ...] = ("ROOT", "SHARED"),
    site: str = "EQ:Main",
) -> _SiteAccess:
    return _SiteAccess(
        module_path=module_path,
        symbol_key=symbol_key,
        symbol_display="Root.Shared",
        decl_module_path=("ROOT",),
        is_state_variable=False,
        continuous_site="EQ:Main",
        kind="write",
        site=site,
    )


# --- Non-STATE site collection -------------------------------------------------


def test_a_write_without_evidence_is_still_grouped() -> None:
    """An access with no evidence site joins its group but contributes no site."""
    groups = _group_site_accesses([_state_access(site="")])

    assert len(groups) == 1
    assert groups[0].sites == {}
    assert groups[0].actions


def test_a_site_cannot_share_a_scan_with_itself() -> None:
    key: _SiteKey = (("Root",), None, "EQ:Main")

    assert _sites_can_share_a_scan(key, key, {}) is False


def test_a_site_summary_without_a_module_path_has_no_location() -> None:
    summary = _format_site_summary(((), None, "STEP:Work"), {"write"})

    assert summary == " [STEP:Work] (write)"


def test_a_non_step_node_has_no_self_loop() -> None:
    assert _step_has_direct_self_loop([object()], 0) is False


def test_a_plain_string_reference_has_no_full_name() -> None:
    assert _ref_full_name("X") is None
    assert _ref_full_name(_varref("X")) == "X"


def test_a_plain_string_reference_is_recorded_as_a_read() -> None:
    """The ref writer accepts a bare name and resolves it like a VarRef."""
    analyzer = _analyzer(_picture([], variables=[_variable("Plain")]))
    accesses: list[_SiteAccess] = []

    _record_ref(
        analyzer,
        "Plain",
        "read",
        _root_context(analyzer),
        ["Root"],
        "EQ:Main",
        None,
        accesses,
        frozenset(),
    )

    assert len(accesses) == 1
    assert accesses[0].symbol_key == ("ROOT", "PLAIN")
    assert accesses[0].symbol_display == "Plain"
    assert accesses[0].site == "EQ:Main"


def test_an_unknown_module_type_instance_is_skipped() -> None:
    """A reference to a type outside the analysed scope contributes no sites."""
    picture = _picture(
        [],
        submodules=[
            ModuleTypeInstance(header=_hdr("Missing"), moduletype_name="NoSuchType", parametermappings=[]),
        ],
    )

    assert analyze_dataflow(picture).issues == []


# --- State tracking ------------------------------------------------------------


def test_a_write_to_the_old_value_keeps_the_state_untouched() -> None:
    analyzer = _analyzer(_picture([], variables=[_variable("State", state=True)]))
    resolved = analyzer._resolve_ref(_varref("State", state="old"), _root_context(analyzer))
    assert resolved is not None
    state: StateMap = {("ROOT", "STATE"): 1}

    result = analyzer._apply_write_target(resolved, 2, state, module_path=["Root"])

    assert result is state
    assert analyzer._mutated_symbols == set()


def test_tracking_a_constant_write_for_an_old_reference_is_a_no_op() -> None:
    """A ``:Old`` access is a read of the previous scan, never a write trace."""
    analyzer = _analyzer(_picture([], variables=[_variable("State", state=True)]))
    resolved = analyzer._resolve_ref(_varref("State", state="old"), _root_context(analyzer))
    assert resolved is not None
    state: StateMap = {}

    analyzer._track_constant_write(resolved, 5, state, ["Root"])

    assert state == {}


def test_merging_no_branch_states_yields_an_empty_state() -> None:
    analyzer = _analyzer(_picture([]))

    assert analyzer._merge_states([]) == {}


def test_merging_drops_a_constant_trace_that_is_not_a_trace() -> None:
    """A value stored under the trace prefix is not merged as a trace."""
    analyzer = _analyzer(_picture([]))
    trace_key = (*CONSTANT_TRACE_PREFIX, "ROOT", "VALUE")

    assert analyzer._merge_states([{trace_key: 3}, {trace_key: 4}]) == {}


def test_merging_drops_a_pending_key_that_is_not_a_pending_write() -> None:
    analyzer = _analyzer(_picture([]))
    pending_key = (*PENDING_PREFIX, "ROOT", "VALUE")

    assert analyzer._merge_states([{pending_key: INITIALIZED}, {pending_key: INITIALIZED}]) == {}


def _resolved_field() -> ResolvedRef:
    return ResolvedRef(
        key=("ROOT", "REC", "B"),
        root_key=("ROOT", "REC"),
        symbol_key=("ROOT", "REC", "B"),
        symbol_root_key=("ROOT", "REC"),
        display_name="Rec.B",
        base_display_name="Rec.B",
        state_access=None,
        is_state_variable=False,
    )


def test_a_pending_write_of_a_sibling_field_does_not_count() -> None:
    analyzer = _analyzer(_picture([]))
    pending = PendingWrite(
        key=("ROOT", "REC", "A"),
        root_key=("ROOT", "REC"),
        display_name="Rec.A",
        sites=("EQ:Main",),
    )
    state: StateMap = {(*PENDING_PREFIX, *pending.key): pending}

    assert analyzer._has_pending_write_for_symbol(state, _resolved_field()) is False


def test_popping_pending_writes_ignores_values_that_are_not_writes() -> None:
    analyzer = _analyzer(_picture([]))
    pending_key = (*PENDING_PREFIX, "ROOT", "VALUE")
    state: StateMap = {pending_key: INITIALIZED, ("ROOT", "KEEP"): 7}

    popped = analyzer._pop_pending_writes_for_root(state, ("ROOT", "VALUE"))

    assert popped == []
    assert state[pending_key] is INITIALIZED
    assert state[("ROOT", "KEEP")] == 7


# --- Traversal ----------------------------------------------------------------


def test_interact_tails_without_a_resolvable_name_invalidate_nothing() -> None:
    """A literal tail binds no name, and an unknown name resolves to nothing."""
    analyzer = _analyzer(_picture([], variables=[_variable("Present")]))
    moduledef = ModuleDef(
        interact_objects=[
            InteractObject(type="TextBox_", properties={"tails": [VarTail(direction="out", value=7)]}),
            InteractObject(type="TextBox_", properties={"tails": [VarTail(direction="out", value="Ghost")]}),
        ]
    )
    state: StateMap = {("ROOT", "PRESENT"): 9}

    result = analyzer._invalidate_interaction_writes(state, moduledef, _root_context(analyzer))

    assert result is state


def test_an_out_interact_tail_invalidates_its_bound_variable() -> None:
    analyzer = _analyzer(_picture([], variables=[_variable("Shown")]))
    moduledef = ModuleDef(
        interact_objects=[
            InteractObject(type="TextBox_", properties={"tails": [VarTail(direction="out", value="Shown")]}),
        ]
    )
    state: StateMap = {("ROOT", "SHOWN"): 9, ("ROOT", "OTHER"): 1}

    result = analyzer._invalidate_interaction_writes(state, moduledef, _root_context(analyzer))

    assert ("ROOT", "SHOWN") not in result
    assert result[("ROOT", "OTHER")] == 1


def test_active_write_roots_skips_unresolved_targets_and_unknown_calls() -> None:
    analyzer = _analyzer(_picture([], variables=[_variable("Array", datatype="ArrayObject"), _variable("Status")]))
    context = _root_context(analyzer)
    statements: list[CodeItem] = [
        _assign("Missing", 1),
        FuncCallStmt(call=FuncCall(name="NoSuchFunction", args=())),
        FuncCallStmt(
            call=FuncCall(
                name="CopyVariable",
                args=(_varref("Array"), _varref("Ghost"), _varref("Status")),
            )
        ),
    ]

    assert analyzer._active_write_roots(statements, context) == {("ROOT", "STATUS")}


def test_external_scan_state_skips_a_parameter_that_does_not_resolve() -> None:
    analyzer = _analyzer(_picture([], variables=[_variable("Real")]))
    real = _variable("Real")
    context = ScopeContext(
        env={identifier_key("Real"): real},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root"],
        moduleparameter_keys=frozenset({identifier_key("Real"), identifier_key("Ghost")}),
    )
    state: StateMap = {("ROOT", "REAL"): 1, ("ROOT", "OTHER"): 2}

    result = analyzer._external_scan_state(context, state)

    assert ("ROOT", "REAL") not in result
    assert result == {("ROOT", "OTHER"): 2}


def test_a_comment_node_in_a_sequence_contributes_no_site() -> None:
    """A comment is a body item the sequence walkers deliberately ignore."""
    sequence = Sequence(
        name="SeqMain",
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[CodeComment("note")],
    )

    assert analyze_dataflow(_picture([], sequences=[sequence])).issues == []


def test_a_comment_node_in_an_equation_block_contributes_no_site() -> None:
    """An equation comment reaches the expression walk and evaluates to unknown."""
    assert analyze_dataflow(_picture([CodeComment("note")])).issues == []


def test_a_subsequence_is_walked_with_its_owning_sequence_key() -> None:
    sequence = Sequence(
        name="SeqMain",
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[
            SFCSubsequence(name="Sub", body=[SFCStep(kind="step", name="Only", code=SFCCodeBlocks())]),
        ],
    )
    picture = _picture([], sequences=[sequence])

    assert analyze_dataflow(picture).issues == []


def test_a_later_branch_and_else_after_a_true_condition_are_unreachable() -> None:
    picture = _picture(
        [
            IfStmt(
                branches=(
                    (_compare("Mode", "==", 1), (_assign("First", 1),)),
                    (_compare("Mode", "==", 2), (_assign("Second", 1),)),
                ),
                else_block=(_assign("Fallback", 1),),
            )
        ],
        variables=[_variable("Mode", init_value=1), _variable("First"), _variable("Second"), _variable("Fallback")],
    )
    issues = analyze_dataflow(picture).issues

    assert [issue.kind for issue in issues] == [
        "dataflow.condition_always_true",
        "dataflow.unreachable_branch",
        "dataflow.unreachable_branch",
    ]
    assert [issue.data for issue in issues[1:]] == [
        {
            "branch": "ELSIF",
            "branch_index": 1,
            "trigger_condition": "Mode == 1",
            "site": "EQ:Main",
        },
        {
            "branch": "ELSE",
            "trigger_condition": "Mode == 1",
            "site": "EQ:Main",
        },
    ]


def test_a_true_condition_with_no_later_branch_has_no_unreachable_finding() -> None:
    picture = _picture(
        [IfStmt(branches=((_compare("Mode", "==", 1), (_assign("First", 1),)),), else_block=None)],
        variables=[_variable("Mode", init_value=1), _variable("First")],
    )

    kinds = [issue.kind for issue in analyze_dataflow(picture).issues]

    assert kinds == ["dataflow.condition_always_true"]


# --- Issue reporting ---------------------------------------------------------


def test_a_repeated_conflicting_constant_at_one_site_is_reported_once() -> None:
    picture = _picture(
        [
            _assign("Value", 1),
            _assign("Sink", _varref("Value")),
            _assign("Value", 2),
            _assign("Sink", _varref("Value")),
            _assign("Value", 3),
        ],
        variables=[_variable("Value"), _variable("Sink")],
    )

    issues = _issues_of_kind(picture, "dataflow.conflicting_constants")

    assert len(issues) == 1
    assert issues[0].data == {
        "symbol": "Value",
        "previous_value": 1,
        "value": 2,
        "site": "EQ:Main",
    }


def test_a_repeated_dead_overwrite_at_one_site_is_reported_once() -> None:
    picture = _picture(
        [_assign("Value", 1), _assign("Value", 2), _assign("Value", 3)],
        variables=[_variable("Value")],
    )

    issues = _issues_of_kind(picture, "dataflow.dead_overwrite")

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["symbol"] == "Value"
    assert issues[0].data["previous_sites"] == ["EQ:Main"]


def test_a_repeated_stale_read_at_one_site_is_reported_once() -> None:
    picture = _picture(
        [
            _assign("State", 1),
            _assign("First", _varref("State", state="old")),
            _assign("Second", _varref("State", state="old")),
        ],
        variables=[_variable("State", state=True), _variable("First"), _variable("Second")],
    )

    issues = _issues_of_kind(picture, "dataflow.scan_cycle_stale_read")

    assert len(issues) == 1
    assert issues[0].data == {
        "symbol": "State:Old",
        "state_symbol": "State",
        "site": "EQ:Main",
    }


def test_a_duplicate_implicit_current_read_is_reported_once() -> None:
    picture = _picture(
        [
            _assign("State", 1),
            _assign("Sink", BinOp(left=_varref("State"), op="+", right=_varref("State"))),
        ],
        variables=[_variable("State", state=True), _variable("Sink")],
    )

    issues = _issues_of_kind(picture, "dataflow.scan_cycle_implicit_new")

    assert len(issues) == 1
    assert issues[0].data == {
        "symbol": "State",
        "state_symbol": "State",
        "site": "EQ:Main",
    }


# --- Analyzer entrypoint -----------------------------------------------------


def test_put_array_writes_the_array_root_and_its_output_arguments() -> None:
    analyzer = _analyzer(_picture([], variables=[_variable("Array", datatype="ArrayObject"), _variable("Status")]))
    state: StateMap = {}

    result = analyzer._apply_call_side_effects(
        "PutArray",
        [_varref("Array"), 1, 5, _varref("Status")],
        _root_context(analyzer),
        state,
    )

    assert result is not state
    assert result[("ROOT", "ARRAY")] is INITIALIZED
    assert result[("ROOT", "STATUS")] is INITIALIZED


def test_put_array_with_an_unresolved_array_skips_the_array_root_write() -> None:
    analyzer = _analyzer(_picture([], variables=[_variable("Status")]))
    state: StateMap = {}

    result = analyzer._apply_call_side_effects(
        "PutArray",
        [_varref("Ghost"), 1, 5, _varref("Status")],
        _root_context(analyzer),
        state,
    )

    assert ("ROOT", "GHOST") not in result
    assert result[("ROOT", "STATUS")] is INITIALIZED


def test_a_plain_string_reference_resolves_without_a_state_access() -> None:
    analyzer = _analyzer(_picture([], variables=[_variable("Plain")]))

    resolved = analyzer._resolve_ref("Plain", _root_context(analyzer))

    assert resolved is not None
    assert resolved.display_name == "Plain"
    assert resolved.state_access is None
    assert resolved.symbol_key == ("ROOT", "PLAIN")


def test_a_state_suffix_on_a_non_state_variable_is_dropped() -> None:
    """A ``:New`` suffix is meaningless on a variable the declaration marks non-STATE."""
    analyzer = _analyzer(_picture([], variables=[_variable("Plain")]))

    resolved = analyzer._resolve_ref(_varref("Plain", state="new"), _root_context(analyzer))

    assert resolved is not None
    assert resolved.display_name == "Plain:New"
    assert resolved.state_access is None
    assert resolved.is_state_variable is False


def test_pushing_an_empty_site_label_and_popping_an_empty_stack_are_no_ops() -> None:
    analyzer = _analyzer(_picture([]))

    analyzer._push_site("")
    assert analyzer._site_stack == []
    analyzer._pop_site()
    assert analyzer._site_stack == []


def test_adding_an_issue_uses_the_current_site_when_none_is_given() -> None:
    analyzer = _analyzer(_picture([]))
    analyzer._push_site("EQ:Main")

    analyzer._add_issue(kind="test.kind", message="message", module_path=["Root"])
    analyzer._add_issue(
        kind="test.kind",
        message="message",
        module_path=["Root"],
        data={"site": ""},
    )
    analyzer._pop_site()
    analyzer._add_issue(kind="test.kind", message="message", module_path=["Root"], data={})

    assert analyzer.issues[0].data == {"site": "EQ:Main"}
    assert analyzer.issues[1].data == {"site": ""}
    assert analyzer.issues[2].data is None

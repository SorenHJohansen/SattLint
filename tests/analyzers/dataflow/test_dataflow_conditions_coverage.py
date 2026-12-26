# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false
"""Behavior coverage for the dataflow condition reader.

The condition reader turns guards into boolean facts, evaluates literal
expressions, and folds comparisons. These tests pin the observable outcome of
each guard shape: an always-true or always-false verdict, or no verdict when
the shape carries no proof.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import cast

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
    FrameModule,
    IntLiteral,
    ModuleCode,
    ModuleHeader,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import (
    Assignment,
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    NotOp,
    SLExpression,
    TernaryOp,
    UnaryOp,
    VarRef,
)

from sattlint.analyzers.dataflow import DataflowAnalyzer
from sattlint.analyzers.dataflow._dataflow_common import (
    CONSTANT_TRACE_PREFIX,
    INITIALIZED,
    OLD_PREFIX,
    PENDING_PREFIX,
    UNKNOWN,
    ConstantTrace,
    DataflowState,
    PendingWrite,
    StateMap,
    StateValue,
    invert_compare_operator,
)
from sattlint.analyzers.dataflow._dataflow_condition_expr import (
    bool_op_operands,
    bool_op_operator,
    compare_left,
    not_op_operand,
    ternary_parts,
    unary_op_operand,
    unary_op_operator,
)
from sattlint.analyzers.dataflow._dataflow_scope_support import resolve_variable_in_scope
from sattlint.resolution import ScopeContext
from sattlint.utils.casefolding import identifier_key


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _ref(name: str) -> VarRef:
    return VarRef(name=name)


def _compare(left: SLExpression, operator: str, right: SLExpression) -> Compare:
    return Compare(left=left, op=operator, right=right)


def _and(*operands: SLExpression) -> BoolOp:
    return BoolOp(op="AND", operands=operands)


def _or(*operands: SLExpression) -> BoolOp:
    return BoolOp(op="OR", operands=operands)


def _call() -> FuncCall:
    return FuncCall(name="UnknownCheck", args=())


def _prepare() -> tuple[DataflowAnalyzer, ScopeContext, list[Variable]]:
    variables = [
        Variable(name="A", datatype=ScalarDatatype.INTEGER),
        Variable(name="B", datatype=ScalarDatatype.INTEGER),
        Variable(name="C", datatype=ScalarDatatype.INTEGER),
        Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN),
        Variable(name="Mode", datatype=ScalarDatatype.INTEGER),
        Variable(name="Text", datatype=ScalarDatatype.STRING),
    ]
    analyzer = DataflowAnalyzer(
        BasePicture(
            header=_hdr("Root"),
            localvariables=variables,
            modulecode=ModuleCode(equationblocks=[], sequences=[]),
        )
    )
    context = analyzer.context_builder.build_for_basepicture()
    return analyzer, context, variables


def _evaluate(condition: SLExpression | None, *, setup: Sequence[CodeItem] = ()) -> bool | None:
    analyzer, context, variables = _prepare()
    state = analyzer.seed_state({}, ["Root"], variables)
    if setup:
        state = analyzer.analyze_block(list(setup), context, ["Root"], state)
    return analyzer.evaluate_condition(condition, context, ["Root"], state)


# ---------------------------------------------------------------------------
# Expression-shape helpers
# ---------------------------------------------------------------------------

_OR = BoolOp(op="OR", operands=(True, False))
_NOT = NotOp(operand=True)
_COMPARE = _compare(_ref("A"), "==", 1)
_CHAIN = Compare(left=_COMPARE, op="<", right=_ref("B"))
_UNARY = UnaryOp(op="-", operand=IntLiteral(3))
_TERNARY = TernaryOp(branches=((True, IntLiteral(1)),), else_expr=None)


@pytest.mark.parametrize(
    ("helper", "node", "expected"),
    [
        (bool_op_operator, VarRef(name="A"), None),
        (bool_op_operator, _OR, "OR"),
        (bool_op_operands, VarRef(name="A"), []),
        (bool_op_operands, _OR, [True, False]),
        (not_op_operand, VarRef(name="A"), None),
        (not_op_operand, _NOT, True),
        (compare_left, VarRef(name="A"), None),
        (compare_left, _CHAIN, _ref("A")),
        (unary_op_operator, VarRef(name="A"), None),
        (unary_op_operator, _UNARY, "-"),
        (unary_op_operand, VarRef(name="A"), None),
        (unary_op_operand, _UNARY, IntLiteral(3)),
        (ternary_parts, VarRef(name="A"), None),
        (ternary_parts, _TERNARY, ([(True, IntLiteral(1))], None)),
    ],
)
def test_expression_shape_helpers_extract_matching_nodes_only(
    helper: Callable[[object], object],
    node: object,
    expected: object,
) -> None:
    assert helper(node) == expected


@pytest.mark.parametrize(
    ("operator", "expected"),
    [
        ("<", ">"),
        (">", "<"),
        ("<=", ">="),
        (">=", "<="),
        ("==", "=="),
        ("<>", "<>"),
    ],
)
def test_a_comparison_operator_inverts_only_when_it_has_a_mirror(operator: str, expected: str) -> None:
    assert invert_compare_operator(operator) == expected


# ---------------------------------------------------------------------------
# Guard facts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "condition",
    [
        _and(_compare(_ref("Mode"), "==", 1), _compare(_ref("Mode"), "==", 2)),
        _and(_compare(_ref("Mode"), "==", 1), _compare(_ref("Mode"), "<>", 1)),
        _and(_compare(_ref("Flag"), "==", True), _compare(_ref("Flag"), "<>", True)),
        _and(_compare(IntLiteral(1), "==", _ref("Mode")), _compare(_ref("Mode"), "==", 2)),
    ],
)
def test_a_guard_that_claims_two_values_for_one_symbol_is_always_false(condition: SLExpression) -> None:
    assert _evaluate(condition) is False


@pytest.mark.parametrize(
    "condition",
    [
        _or(_compare(_ref("Mode"), "==", 1), NotOp(operand=_compare(_ref("Mode"), "==", 1))),
        _or(_compare(_ref("Mode"), "<>", 1), NotOp(operand=_compare(_ref("Mode"), "<>", 1))),
        _or(_ref("Flag"), NotOp(operand=_ref("Flag"))),
    ],
)
def test_a_guard_that_claims_a_value_and_its_opposite_is_always_true(condition: SLExpression) -> None:
    assert _evaluate(condition) is True


@pytest.mark.parametrize(
    "condition",
    [
        _and(_compare(_ref("Mode"), "<", 1), _compare(_ref("Mode"), "<", 2)),
        _or(_compare(_ref("Mode"), "<", 1), _compare(_ref("Mode"), ">", 2)),
        _and(_ref("Ghost"), _compare(_ref("Mode"), "==", 1)),
        _and(_call(), _compare(_ref("Mode"), "==", 1)),
        _and(IntLiteral(1), _compare(_ref("Mode"), "==", 1)),
        _and(
            Compare(left=_ref("A"), op="<", right=Compare(left=_ref("B"), op="<", right=_ref("C"))),
            IntLiteral(0),
        ),
        _and(Compare(left=_compare(_ref("A"), "<", _ref("B")), op="<", right=_ref("C")), IntLiteral(0)),
        _and(NotOp(operand=_call()), NotOp(operand=_ref("Ghost"))),
        _and(_compare(_ref("A"), "<", _ref("B")), _compare(_ref("A"), ">", _ref("B"))),
        _and(NotOp(operand=_compare(_ref("Mode"), "<", 5)), NotOp(operand=_compare(_ref("Mode"), "<", 6))),
        _or(_call(), _call()),
    ],
)
def test_a_guard_outside_the_comparison_model_carries_no_verdict(condition: SLExpression) -> None:
    assert _evaluate(condition) is None


# ---------------------------------------------------------------------------
# Comparisons
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("operator", "expected"),
    [
        ("==", True),
        ("<=", True),
        (">=", True),
        ("<>", False),
        ("<", False),
        (">", False),
        # The grammar admits no other operator; a hand-built node collapses to
        # no verdict rather than guessing.
        ("~=", None),
    ],
)
def test_comparing_one_symbol_with_itself_collapses_to_the_operator(operator: str, expected: bool | None) -> None:
    assert _evaluate(_compare(_ref("Mode"), operator, _ref("Mode"))) is expected


def test_text_constants_compare_as_text() -> None:
    condition = _compare(_ref("Text"), "==", "Auto")

    assert _evaluate(condition, setup=[Assignment(target=_ref("Text"), value="Auto")]) is True
    assert _evaluate(condition, setup=[Assignment(target=_ref("Text"), value="Manual")]) is False


@pytest.mark.parametrize(
    "condition",
    [
        _compare(IntLiteral(5), "<", _call()),
        _compare(IntLiteral(1), "~=", IntLiteral(2)),
        # Only left-nested chains are comparisons; a right-nested node is not
        # one, so its value stays unknown.
        Compare(left=_ref("A"), op="<", right=Compare(left=_ref("B"), op="<", right=_ref("C"))),
    ],
)
def test_a_comparison_without_comparable_values_carries_no_verdict(condition: SLExpression) -> None:
    assert _evaluate(condition) is None


@pytest.mark.parametrize(
    "condition",
    [
        BinOp(left=IntLiteral(1), op="/", right=IntLiteral(0)),
        BinOp(left=_ref("Text"), op="+", right=IntLiteral(1)),
    ],
)
def test_arithmetic_without_a_numeric_result_carries_no_verdict(condition: SLExpression) -> None:
    assert _evaluate(condition) is None


def test_unary_minus_needs_a_numeric_operand() -> None:
    numeric = _compare(IntLiteral(0), ">", UnaryOp(op="-", operand=IntLiteral(3)))
    text = UnaryOp(op="-", operand=_ref("Text"))

    assert _evaluate(numeric) is True
    assert _evaluate(text, setup=[Assignment(target=_ref("Text"), value="Word")]) is None


# ---------------------------------------------------------------------------
# Ternary values
# ---------------------------------------------------------------------------


def test_a_missing_condition_has_no_value() -> None:
    """A transition or equation without a condition evaluates to no value."""
    assert _evaluate(None) is None


def test_a_ternary_without_an_else_branch_uses_the_taken_branch_value() -> None:
    ternary = TernaryOp(branches=((_compare(_ref("Mode"), "==", 1), IntLiteral(9)),), else_expr=None)

    assert _evaluate(_compare(ternary, "==", IntLiteral(9))) is True


def test_a_ternary_assumes_the_literal_side_of_its_guard() -> None:
    """``5 == Mode`` proves ``Mode`` is 5 on the taken branch."""
    ternary = TernaryOp(
        branches=((_compare(IntLiteral(5), "==", _ref("Mode")), _ref("Mode")),),
        else_expr=None,
    )

    assert _evaluate(_compare(ternary, "==", IntLiteral(5))) is True


def test_a_ternary_over_an_unknown_guard_and_unknown_branches_has_no_value() -> None:
    unknown_guard = Compare(
        left=_ref("A"),
        op="<",
        right=Compare(left=_ref("B"), op="<", right=_ref("C")),
    )
    ternary = TernaryOp(branches=((unknown_guard, _ref("Mode")),), else_expr=None)

    assert _evaluate(_compare(ternary, "==", IntLiteral(0))) is None


# ---------------------------------------------------------------------------
# Scope support
# ---------------------------------------------------------------------------


def _mapping(target: VarRef, source: VarRef | None) -> ParameterMapping:
    return ParameterMapping(
        target=target,
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=source,
        source_literal=None,
    )


def _root_picture(
    *,
    shared: Variable | None = None,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        localvariables=[] if shared is None else [shared],
        submodules=[] if submodules is None else submodules,
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )


def test_a_child_mapping_projects_the_source_symbol_it_writes() -> None:
    shared = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    writable_child = FrameModule(
        header=_hdr("Writable"),
        parametermappings=[_mapping(_ref("Target"), _ref("Shared"))],
    )
    # An empty source names nothing, and an unresolved source names a symbol
    # outside the analyzed scope, so neither is a writable projection.
    blank_child = FrameModule(
        header=_hdr("Blank"),
        parametermappings=[_mapping(_ref("Target"), _ref(""))],
    )
    unresolved_child = FrameModule(
        header=_hdr("Unresolved"),
        parametermappings=[_mapping(_ref("Target"), _ref("Missing"))],
    )
    global_child = FrameModule(
        header=_hdr("Global"),
        parametermappings=[
            ParameterMapping(
                target=_ref("Target"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=True,
                source=_ref("Shared"),
                source_literal=None,
            )
        ],
    )
    missing_source_child = FrameModule(
        header=_hdr("MissingSource"),
        parametermappings=[
            ParameterMapping(
                target=_ref("Target"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=None,
                source_literal=None,
            )
        ],
    )
    module = SingleModule(
        header=_hdr("Child"),
        localvariables=[shared],
        submodules=[writable_child, blank_child, unresolved_child, global_child, missing_source_child],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )
    analyzer = DataflowAnalyzer(_root_picture(shared=shared, submodules=[module]))
    parent = analyzer.context_builder.build_for_basepicture()

    context = analyzer.build_single_context(module, parent, ["Root", "Child"])

    assert context.submodule_mapped_source_keys == set()
    mapped = analyzer._mapped_source_keys_for_scope(context)
    assert mapped == frozenset({("ROOT", "CHILD", "SHARED")})
    assert analyzer._mapped_source_keys_for_scope(context) is mapped
    assert context.submodule_mapped_source_keys == {("ROOT", "CHILD", "SHARED")}


def test_parameter_mappings_drop_unusable_targets_and_unresolved_sources() -> None:
    shared = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    legacy_source = _ref("Shared")
    module = SingleModule(
        header=_hdr("Child"),
        moduleparameters=[
            Variable(name="Target", datatype=ScalarDatatype.INTEGER),
            Variable(name="Legacy", datatype=ScalarDatatype.INTEGER),
            Variable(name="Missing", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        parametermappings=[
            # No usable target name, so the mapping is dropped.
            _mapping(_ref(""), _ref("Shared")),
            _mapping(_ref("Legacy"), legacy_source),
            # The source symbol is not in the parent scope.
            _mapping(_ref("Missing"), _ref("Missing")),
        ],
    )
    analyzer = DataflowAnalyzer(_root_picture(shared=shared, submodules=[module]))
    parent = analyzer.context_builder.build_for_basepicture()

    context = analyzer.build_single_context(module, parent, ["Root", "Child"])

    assert set(context.param_mappings) == {"LEGACY"}
    assert context.param_mappings["LEGACY"] == (shared, "", ["Root"], ["Root<BP>"])


def test_parameter_mapping_builder_resolves_local_strings_and_globals() -> None:
    shared = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    analyzer = DataflowAnalyzer(_root_picture(shared=shared))
    parent = analyzer.context_builder.build_for_basepicture()
    mappings = [
        _mapping(_ref("Target"), _ref("Shared")),
        ParameterMapping(
            target=_ref("TextTarget"),
            source_type=MappingSource.VARIABLE,
            is_duration=False,
            is_source_global=False,
            source=cast(VarRef, "Shared"),
            source_literal=None,
        ),
        _mapping(_ref(""), _ref("Shared")),
        ParameterMapping(
            target=_ref("GlobalTarget"),
            source_type=MappingSource.VARIABLE,
            is_duration=False,
            is_source_global=True,
            source=_ref("Shared.Leaf"),
            source_literal=None,
        ),
        _mapping(_ref("MissingTarget"), _ref("Missing")),
        ParameterMapping(
            target=_ref("EmptySource"),
            source_type=MappingSource.VARIABLE,
            is_duration=False,
            is_source_global=False,
            source=None,
            source_literal=None,
        ),
    ]

    resolved = analyzer._build_parameter_mappings(mappings, parent)

    assert set(resolved) == {"TARGET", "TEXTTARGET", "GLOBALTARGET"}
    assert resolved["TARGET"] == (shared, "", ["Root"], ["Root<BP>"])
    assert resolved["TEXTTARGET"] == (shared, "", ["Root"], ["Root<BP>"])
    assert resolved["GLOBALTARGET"] == (shared, "Leaf", ["Root"], ["Root<BP>"])


def test_scope_context_marks_unmapped_interface_parameters_for_library_targets() -> None:
    parameter = Variable(name="InterfaceParam", datatype=ScalarDatatype.INTEGER)
    local = Variable(name="InterfaceLocal", datatype=ScalarDatatype.INTEGER)
    module = SingleModule(
        header=_hdr("Child"),
        moduleparameters=[parameter],
        localvariables=[local],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )
    analyzer = DataflowAnalyzer(
        _root_picture(submodules=[module]),
        analyzed_target_is_library=True,
    )
    parent = analyzer.context_builder.build_for_basepicture()

    context = analyzer.build_single_context(module, parent, ["Root", "Child"])

    assert context.env[identifier_key("InterfaceParam")] is parameter
    assert analyzer._unmapped_interface_parameter_ids == {id(parameter)}


class _StubScopeContext:
    def __init__(self, result: tuple[Variable | None, str, list[str], list[str]]) -> None:
        self.result = result
        self.names: list[str] = []

    def resolve_variable(self, name: str) -> tuple[Variable | None, str, list[str], list[str]]:
        self.names.append(name)
        return self.result


def test_a_dotted_reference_resolves_its_root_and_keeps_the_field_suffix() -> None:
    variable = Variable(name="Record", datatype=ScalarDatatype.INTEGER)
    prefixed = _StubScopeContext((variable, "Prefix", ["Root"], ["Root"]))

    resolved = resolve_variable_in_scope(cast(ScopeContext, prefixed), "Record.Field.Sub")

    assert resolved == (variable, "Prefix.Field.Sub", ["Root"], ["Root"])
    assert prefixed.names == ["Record"]

    plain = _StubScopeContext((variable, "", ["Root"], ["Root"]))
    assert resolve_variable_in_scope(cast(ScopeContext, plain), "Record.Field") == (
        variable,
        "Field",
        ["Root"],
        ["Root"],
    )
    assert resolve_variable_in_scope(cast(ScopeContext, plain), "Record") == (
        variable,
        "",
        ["Root"],
        ["Root"],
    )
    assert plain.names == ["Record", "Record"]


def _state_snapshot(state: StateMap) -> dict[tuple[str, ...], StateValue]:
    return {key: state[key] for key in state}


def test_expression_call_output_preserves_partitions_and_matches_dict_state() -> None:
    partitioned_analyzer, partitioned_context, _ = _prepare()
    dict_analyzer, dict_context, _ = _prepare()
    pending_b = PendingWrite(
        key=("ROOT", "B"),
        root_key=("ROOT", "B"),
        display_name="B",
        sites=("EQ:Main",),
    )
    trace_b = ConstantTrace(last_value=7, read_since_write=False)
    pending_a = PendingWrite(
        key=("ROOT", "A"),
        root_key=("ROOT", "A"),
        display_name="A",
        sites=("IF:BRANCH:0",),
    )
    trace_a = ConstantTrace(last_value=1, read_since_write=False)
    flat: dict[tuple[str, ...], StateValue] = {
        ("ROOT", "A"): 1,
        ("ROOT", "B"): 2,
        ("ROOT", "TEXT"): "12",
        (*OLD_PREFIX, "ROOT", "B"): 3,
        (*PENDING_PREFIX, "ROOT", "A"): pending_a,
        (*PENDING_PREFIX, "ROOT", "B"): pending_b,
        (*CONSTANT_TRACE_PREFIX, "ROOT", "A"): trace_a,
        (*CONSTANT_TRACE_PREFIX, "ROOT", "B"): trace_b,
    }
    partitioned = DataflowState.from_mapping(flat)
    plain: StateMap = dict(flat)
    call = FuncCall(name="StringToInteger", args=(_ref("Text"), _ref("A")))

    assert partitioned_analyzer._evaluate_expression(call, partitioned_context, ["Root"], partitioned) is UNKNOWN
    assert dict_analyzer._evaluate_expression(call, dict_context, ["Root"], plain) is UNKNOWN

    assert _state_snapshot(partitioned) == plain
    assert partitioned == plain
    assert partitioned.get(("ROOT", "A")) is INITIALIZED
    assert partitioned.get((*CONSTANT_TRACE_PREFIX, "ROOT", "A")) is None
    assert partitioned.pending[("ROOT", "B")] is pending_b
    assert partitioned.constant_traces[("ROOT", "B")] is trace_b
    assert partitioned.old_values[("ROOT", "B")] == 3
    assert partitioned.scalars[("ROOT", "B")] == 2
    assert (*PENDING_PREFIX, "ROOT", "B") in partitioned
    assert (*CONSTANT_TRACE_PREFIX, "ROOT", "B") in partitioned
    assert (*OLD_PREFIX, "ROOT", "B") in partitioned

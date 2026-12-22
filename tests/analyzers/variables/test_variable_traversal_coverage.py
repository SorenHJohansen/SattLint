# pyright: reportPrivateUsage=false
"""Record and access outcomes of the variable traversal helpers.

The traversal entry points are driven with the AST shapes a real picture
produces: invocation argument tails, interactor state bindings, sequence
bodies, record component builtins, and unresolved references. Each test
asserts the access that is credited or the issue that is reported, so a
divergent branch is visible in the result rather than only in execution.
"""

from __future__ import annotations

import re
from typing import cast

import pytest
from sattline_parser.models.ast_model import Variable

from sattlint.analyzers.variables import (
    IssueKind,
    VariablesAnalyzer,
)
from sattlint.analyzers.variables import (
    _variable_traversal_objects as objects_module,
)
from sattlint.analyzers.variables import (
    _variable_traversal_support as support_module,
)
from sattlint.analyzers.variables import (
    _variable_traversal_walk as walk_module,
)
from sattlint.parser_api import (
    AssignClause,
    Assignment,
    BasePicture,
    BinOp,
    CodeComment,
    DataType,
    EnableClause,
    Equation,
    GraphObject,
    InteractObject,
    IntLiteral,
    LitStringTail,
    ModuleArguments,
    ModuleCode,
    ModuleHeader,
    ModuleInViewClause,
    ModuleTypeDef,
    NotOp,
    ProcedureCall,
    ScalarDatatype,
    Sequence,
    SFCAlternative,
    SFCCodeBlocks,
    SFCFork,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    Tail,
    TernaryOp,
    VarRef,
    VarTail,
)
from sattlint.reporting.variables_report import RecordComponentOrderIssue
from sattlint.resolution import ContextBuilder, ScopeContext
from sattlint.utils.casefolding import identifier_key
from tests.helpers.variable_test_support import hdr as _hdr


def _datatype(
    name: str,
    fields: tuple[tuple[str, ScalarDatatype | str], ...],
    library: str = "RootLib",
) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=[Variable(name=field_name, datatype=datatype) for field_name, datatype in fields],
        origin_file=f"{library}.s",
        origin_lib=library,
    )


def _record_types() -> list[DataType]:
    return [
        _datatype("InnerRecord", (("Leaf", ScalarDatatype.INTEGER),)),
        _datatype(
            "OuterRecord",
            (("Alpha", ScalarDatatype.INTEGER), ("Nested", "InnerRecord"), ("Omega", ScalarDatatype.BOOLEAN)),
        ),
    ]


def _analyzer(
    *,
    localvariables: list[Variable] | None = None,
    datatype_defs: list[DataType] | None = None,
    fail_loudly: bool = False,
    debug: bool = False,
    selected_issue_kinds: frozenset[IssueKind] | None = None,
    config: dict[str, object] | None = None,
) -> VariablesAnalyzer:
    picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=list(datatype_defs or []),
        localvariables=list(localvariables or []),
    )
    return VariablesAnalyzer(
        picture,
        fail_loudly=fail_loudly,
        debug=debug,
        selected_issue_kinds=selected_issue_kinds,
        config=config,
    )


def _context(
    env: dict[str, Variable] | None = None,
    *,
    parent: ScopeContext | None = None,
    module_path: tuple[str, ...] = ("Root",),
) -> ScopeContext:
    path = list(module_path)
    variables = list((env or {}).values())
    if parent is not None:
        seen = {id(variable) for variable in variables}
        for variable in parent.env.values():
            if id(variable) not in seen:
                seen.add(id(variable))
                variables.append(variable)
    base_picture = BasePicture(
        header=_hdr(path[0]),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=variables,
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    context = ContextBuilder(base_picture).build_for_basepicture()
    if parent is None and path == [context.module_path[0]]:
        return context
    return ScopeContext(
        session=context.session,
        primary=context._primary,
        fallback=context._fallback,
        module_path=path,
        display_module_path=path.copy(),
        current_library=context.current_library,
        current_file=context.current_file,
        parent_context=parent,
    )


def _env(*variables: Variable) -> dict[str, Variable]:
    return {identifier_key(variable.name): variable for variable in variables}


def _variables(names: tuple[str, ...], datatype: ScalarDatatype | str = ScalarDatatype.INTEGER) -> list[Variable]:
    return [Variable(name=name, datatype=datatype) for name in names]


# ---------------------------------------------------------------------------
# Function-call argument handling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fn_name", [None, ""])
def test_call_without_a_name_walks_every_argument(fn_name: str | None) -> None:
    first, second = _variables(("FirstArg", "SecondArg"))
    analyzer = _analyzer()
    context = _context(_env(first, second))

    analyzer._handle_function_call(fn_name, (VarRef("FirstArg"), VarRef("SecondArg")), context, ["Root"])
    analyzer._handle_function_call(fn_name, (), context, ["Root"])

    assert analyzer._get_usage(first).read is True
    assert analyzer._get_usage(second).read is True


def test_status_argument_that_is_a_reference_is_a_write_while_an_expression_is_read() -> None:
    written, read, coefficient = _variables(("StatusOut", "StatusIn", "Coefficient"))
    analyzer = _analyzer()
    context = _context(_env(written, read, coefficient))

    support_module._handle_status_argument(analyzer, VarRef("StatusOut"), context, ["Root"], is_ui_read=False)
    support_module._handle_status_argument(
        analyzer,
        BinOp(left=VarRef("StatusIn"), op="+", right=VarRef("Coefficient")),
        context,
        ["Root"],
        is_ui_read=False,
    )

    assert analyzer._get_usage(written).written is True
    assert analyzer._get_usage(written).read is False
    assert analyzer._get_usage(read).read is True
    assert analyzer._get_usage(read).written is False
    assert analyzer._get_usage(coefficient).read is True


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        pytest.param(IntLiteral(2), 2, id="int-literal"),
        pytest.param(3, 3, id="plain-int"),
        pytest.param(True, None, id="boolean-is-not-an-index"),
        pytest.param(False, None, id="false-is-not-an-index"),
        pytest.param(2.5, None, id="float-is-not-an-index"),
        pytest.param("2", None, id="text-is-not-an-index"),
    ],
)
def test_component_index_only_accepts_integer_literals(value: object, expected: int | None) -> None:
    assert support_module._literal_component_index(value) == expected


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param(
            (VarRef("SourceRef"),),
            "CopyVariable: expected at least 2 arguments (Source, Destination)",
            id="too-few",
        ),
        pytest.param(
            (IntLiteral(1), VarRef("DestinationRef")),
            "CopyVariable: Source must be a variable reference",
            id="source-not-a-reference",
        ),
        pytest.param(
            (VarRef("SourceRef"), IntLiteral(1)),
            "CopyVariable: Destination must be a variable reference",
            id="destination-not-a-reference",
        ),
    ],
)
def test_copyvariable_rejects_incomplete_or_literal_bindings(arguments: tuple[Tail, ...], message: str) -> None:
    analyzer = _analyzer()

    with pytest.raises(ValueError, match=re.escape(message)):
        analyzer._handle_function_call("CopyVariable", arguments, _context(), ["Root"])


def test_copyvariable_without_status_or_extras_only_credits_the_two_bindings() -> None:
    source, destination = _variables(("PlainSource", "PlainDestination"))
    analyzer = _analyzer()
    context = _context(_env(source, destination))

    analyzer._handle_function_call(
        "CopyVariable", (VarRef("PlainSource"), VarRef("PlainDestination")), context, ["Root"]
    )

    assert analyzer._get_usage(source).read is True
    assert analyzer._get_usage(destination).written is True


def test_copyvariable_marks_source_read_destination_written_and_walks_the_tail_arguments() -> None:
    source, destination, status, extra_one, extra_two = _variables(
        ("SourceRec", "DestinationRec", "CopyStatus", "ExtraOne", "ExtraTwo")
    )
    analyzer = _analyzer()
    context = _context(_env(source, destination, status, extra_one, extra_two))

    analyzer._handle_function_call(
        "CopyVariable",
        (
            VarRef("SourceRec"),
            VarRef("DestinationRec"),
            VarRef("CopyStatus"),
            VarRef("ExtraOne"),
            VarRef("ExtraTwo"),
        ),
        context,
        ["Root"],
    )

    assert analyzer._get_usage(source).read is True
    assert analyzer._get_usage(destination).written is True
    assert analyzer._get_usage(status).written is True
    assert analyzer._get_usage(extra_one).read is True
    assert analyzer._get_usage(extra_two).read is True


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param((), "InitVariable: expected at least 1 argument (Rec)", id="no-arguments"),
        pytest.param(
            (IntLiteral(0),),
            "InitVariable: Rec must be a variable reference",
            id="record-not-a-reference",
        ),
    ],
)
def test_initvariable_rejects_incomplete_or_literal_records(arguments: tuple[Tail, ...], message: str) -> None:
    analyzer = _analyzer()

    with pytest.raises(ValueError, match=re.escape(message)):
        analyzer._handle_function_call("InitVariable", arguments, _context(), ["Root"])


def test_initvariable_writes_the_record_and_reads_or_walks_the_initial_value() -> None:
    record, initial, unresolved, status, extra = _variables(
        ("InitRec", "InitialRec", "MissingInitial", "InitStatus", "InitExtra")
    )
    analyzer = _analyzer(config={"analysis": {"magic_number_ignore_below": 0}})
    context = _context(_env(record, initial, status, extra))

    analyzer._handle_function_call("InitVariable", (VarRef("InitRec"),), context, ["Root"])
    analyzer._handle_function_call(
        "InitVariable",
        (VarRef("InitRec"), VarRef("InitialRec"), VarRef("InitStatus"), VarRef("InitExtra")),
        context,
        ["Root"],
    )
    analyzer._handle_function_call(
        "InitVariable",
        (VarRef("InitRec"), VarRef("MissingInitial"), VarRef("InitStatus"), VarRef("InitExtra")),
        context,
        ["Root"],
    )
    analyzer._handle_function_call("InitVariable", (VarRef("InitRec"), IntLiteral(4)), context, ["Root"])

    assert analyzer._get_usage(record).written is True
    assert analyzer._get_usage(initial).read is True
    assert analyzer._get_usage(unresolved).read is False
    assert analyzer._get_usage(status).written is True
    assert analyzer._get_usage(extra).read is True
    assert [issue.literal_value for issue in analyzer.issues if issue.kind is IssueKind.MAGIC_NUMBER] == [4]


def test_dynamic_array_builtin_credits_array_element_status_and_remaining_arguments() -> None:
    array, element, status, first_index, last_index = _variables(
        ("ArrayVar", "ElementVar", "ArrayStatus", "FirstIndex", "LastIndex")
    )
    analyzer = _analyzer()
    context = _context(_env(array, element, status, first_index, last_index))

    analyzer._handle_function_call(
        "CreateArray",
        (
            VarRef("ArrayVar"),
            VarRef("FirstIndex"),
            VarRef("LastIndex"),
            VarRef("ElementVar"),
            VarRef("ArrayStatus"),
        ),
        context,
        ["Root"],
    )

    assert analyzer._get_usage(array).written is True
    assert analyzer._get_usage(element).read is True
    assert analyzer._get_usage(status).written is True
    assert analyzer._get_usage(first_index).read is True
    assert analyzer._get_usage(last_index).read is True


def test_dynamic_array_builtin_walks_literal_positions_and_tolerates_missing_positions() -> None:
    literal_array, literal_element = _variables(("LiteralArray", "LiteralElement"))
    analyzer = _analyzer(config={"analysis": {"magic_number_ignore_below": 0}})
    context = _context(_env(literal_array, literal_element))

    analyzer._handle_function_call(
        "CreateArray",
        (VarRef("LiteralArray"), IntLiteral(1), IntLiteral(2), IntLiteral(3), IntLiteral(5)),
        context,
        ["Root"],
    )
    analyzer._handle_function_call(
        "CreateArray",
        (VarRef("LiteralArray"), VarRef("LiteralElement")),
        context,
        ["Root"],
    )
    analyzer._handle_function_call(
        "CreateArray",
        (IntLiteral(8), VarRef("LiteralArray"), IntLiteral(2), VarRef("LiteralElement"), IntLiteral(5)),
        context,
        ["Root"],
    )
    analyzer._handle_function_call("CreateArray", (), context, ["Root"])

    assert analyzer._get_usage(literal_array).written is True
    assert analyzer._get_usage(literal_element).read is True
    magic_values = {issue.literal_value for issue in analyzer.issues if issue.kind is IssueKind.MAGIC_NUMBER}
    assert {1, 2, 3, 5, 8} <= magic_values


@pytest.mark.parametrize(("arguments", "expected_read"), [((VarRef("SignedArg"),), True), ((), False)])
def test_call_without_a_signature_walks_arguments(arguments: tuple[Tail, ...], expected_read: bool) -> None:
    argument = Variable(name="SignedArg", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer()
    context = _context(_env(argument))

    analyzer._handle_function_call("ProcedureWithoutSignature", arguments, context, ["Root"])

    assert analyzer._get_usage(argument).read is expected_read


# ---------------------------------------------------------------------------
# Record component order issues
# ---------------------------------------------------------------------------


def _record_issues(analyzer: VariablesAnalyzer) -> list[RecordComponentOrderIssue]:
    return [issue for issue in analyzer.issues if isinstance(issue, RecordComponentOrderIssue)]


def _role(issue: RecordComponentOrderIssue) -> str:
    role = issue.role
    assert role is not None
    return role


@pytest.mark.parametrize(
    ("reference", "component_index", "expected_role_suffix", "expected_field_path"),
    [
        pytest.param("Rec", 1, "(index 1 => field 'Alpha')", None, id="first-field"),
        pytest.param("Rec", 2, "(index 2 => field 'Nested')", None, id="second-field"),
        pytest.param("Rec.Nested", 1, "(index 1 => field 'Leaf')", "Nested", id="nested-record-field"),
        pytest.param("Rec", 0, "(index 0)", None, id="zero-index"),
        pytest.param("Rec", 9, "(index 9)", None, id="past-the-last-field"),
    ],
)
def test_record_component_issue_names_the_field_at_the_literal_position(
    reference: str,
    component_index: int,
    expected_role_suffix: str,
    expected_field_path: str | None,
) -> None:
    record = Variable(name="Rec", datatype="OuterRecord")
    analyzer = _analyzer(datatype_defs=_record_types())
    context = _context(_env(record))

    analyzer._handle_function_call(
        "GetRecordComponent",
        (VarRef(reference), IntLiteral(component_index)),
        context,
        ["Root"],
    )

    issues = _record_issues(analyzer)
    assert len(issues) == 1
    issue = issues[0]
    assert _role(issue).endswith(expected_role_suffix)
    assert issue.datatype_name == "OuterRecord"
    assert issue.field_path == expected_field_path
    assert issue.variable is record


def test_record_component_issue_is_reported_once_per_datatype() -> None:
    record = Variable(name="Rec", datatype="OuterRecord")
    analyzer = _analyzer(datatype_defs=_record_types())
    context = _context(_env(record))

    analyzer._handle_function_call("GetRecordComponent", (VarRef("Rec"), IntLiteral(1)), context, ["Root"])
    analyzer._handle_function_call("PutRecordComponent", (VarRef("Rec"), IntLiteral(2)), context, ["Root"])

    issues = _record_issues(analyzer)
    assert [_role(issue).split(" ", 1)[0] for issue in issues] == ["GetRecordComponent"]
    assert _role(issues[0]).endswith("(index 1 => field 'Alpha')")


def test_record_component_issue_without_a_literal_position_keeps_the_position_open() -> None:
    record = Variable(name="Rec", datatype="OuterRecord")
    analyzer = _analyzer(datatype_defs=_record_types())
    context = _context(_env(record))

    analyzer._handle_function_call(
        "GetRecordComponent",
        (VarRef("Rec"), VarRef("Position")),
        context,
        ["Root"],
    )

    issues = _record_issues(analyzer)
    assert len(issues) == 1
    assert _role(issues[0]).endswith("reordering datatype fields can change behavior")
    assert "(index" not in _role(issues[0])


def test_record_component_issue_treats_an_unknown_field_prefix_as_the_record_itself() -> None:
    record = Variable(name="Rec", datatype="OuterRecord")
    analyzer = _analyzer(datatype_defs=_record_types())
    context = _context(_env(record))

    analyzer._handle_function_call(
        "GetRecordComponent",
        (VarRef("Rec.MissingField"), IntLiteral(1)),
        context,
        ["Root"],
    )

    issues = _record_issues(analyzer)
    assert len(issues) == 1
    assert _role(issues[0]).endswith("(index 1 => field 'Alpha')")
    assert issues[0].field_path == "MissingField"


def test_record_component_issue_survives_a_strict_field_lookup_failure() -> None:
    record = Variable(name="Rec", datatype="OuterRecord")
    analyzer = _analyzer(datatype_defs=_record_types(), fail_loudly=True)
    context = _context(_env(record))

    analyzer._handle_function_call(
        "GetRecordComponent",
        (VarRef("Rec.MissingField"), IntLiteral(1)),
        context,
        ["Root"],
    )

    issues = _record_issues(analyzer)
    assert len(issues) == 1
    assert _role(issues[0]).endswith("(index 1)")


@pytest.mark.parametrize(
    ("datatype", "reference", "arguments", "bound"),
    [
        pytest.param(
            "OuterRecord", "MissingRec", (VarRef("MissingRec"), IntLiteral(1)), False, id="unresolved-variable"
        ),
        pytest.param("integer", "ScalarRec", (VarRef("ScalarRec"), IntLiteral(1)), True, id="scalar-datatype"),
        pytest.param("anytype", "AnyRec", (VarRef("AnyRec"), IntLiteral(1)), True, id="anytype-datatype"),
        pytest.param("OuterRecord", "Rec", (IntLiteral(2), IntLiteral(1)), True, id="record-not-a-reference"),
        pytest.param("OuterRecord", "Rec", (VarRef("Rec"),), True, id="missing-position"),
    ],
)
def test_record_component_issue_is_skipped_when_the_position_cannot_be_named(
    datatype: str,
    reference: str,
    arguments: tuple[Tail, ...],
    bound: bool,
) -> None:
    record = Variable(name=reference, datatype=datatype)
    analyzer = _analyzer(datatype_defs=_record_types())
    context = _context(_env(record) if bound else {})

    analyzer._handle_function_call("GetRecordComponent", arguments, context, ["Root"])

    assert _record_issues(analyzer) == []


def test_record_component_issue_keeps_an_unknown_record_as_a_plain_position() -> None:
    record = Variable(name="UnknownRec", datatype="UnknownRecord")
    analyzer = _analyzer(datatype_defs=_record_types())
    context = _context(_env(record))

    analyzer._handle_function_call(
        "GetRecordComponent",
        (VarRef("UnknownRec"), IntLiteral(1)),
        context,
        ["Root"],
    )

    issues = _record_issues(analyzer)
    assert len(issues) == 1
    assert issues[0].datatype_name == "UnknownRecord"
    assert _role(issues[0]).endswith("(index 1)")


@pytest.mark.parametrize(
    ("datatype", "expected"),
    [
        pytest.param("anytype", None, id="anytype-has-no-fields"),
        pytest.param(ScalarDatatype.INTEGER, None, id="scalar-has-no-fields"),
        pytest.param("OuterRecord", "Alpha", id="record-names-the-field"),
    ],
)
def test_record_component_field_name_rejects_datatypes_without_fields(
    datatype: ScalarDatatype | str,
    expected: str | None,
) -> None:
    analyzer = _analyzer(datatype_defs=_record_types())
    variable = Variable(name="FlatRec", datatype=datatype)

    field_name = support_module._record_component_field_name(
        analyzer,
        variable=variable,
        field_path="",
        component_index=1,
        fn_name="GetRecordComponent",
        syntactic_ref="FlatRec",
        path=["Root"],
    )

    assert field_name == expected


def test_record_component_field_name_without_a_record_graph_returns_none() -> None:
    variable = Variable(name="GraphlessRec", datatype="PayloadRecord")

    field_name = support_module._record_component_field_name(
        cast(VariablesAnalyzer, object()),
        variable=variable,
        field_path="",
        component_index=1,
        fn_name="GetRecordComponent",
        syntactic_ref="GraphlessRec",
        path=["Root"],
    )

    assert field_name is None


def test_record_component_issue_is_skipped_when_the_kind_is_not_selected() -> None:
    record = Variable(name="Rec", datatype="OuterRecord")
    analyzer = _analyzer(
        datatype_defs=_record_types(),
        selected_issue_kinds=frozenset({IssueKind.UNUSED}),
    )
    context = _context(_env(record))

    analyzer._handle_function_call("GetRecordComponent", (VarRef("Rec"), IntLiteral(1)), context, ["Root"])

    assert _record_issues(analyzer) == []


def test_record_component_issue_is_skipped_for_a_procedure_that_is_not_positional() -> None:
    record = Variable(name="Rec", datatype="OuterRecord")
    analyzer = _analyzer(datatype_defs=_record_types())
    context = _context(_env(record))

    support_module._append_record_component_order_issue(
        analyzer, "CopyVariable", (VarRef("Rec"), IntLiteral(1)), context, ["Root"]
    )

    assert _record_issues(analyzer) == []


# ---------------------------------------------------------------------------
# Tail walking
# ---------------------------------------------------------------------------


def test_output_tail_marks_a_bound_name_written_and_walks_expressions() -> None:
    bound, computed = _variables(("BoundOut", "ComputedIn"))
    analyzer = _analyzer()
    context = _context(_env(bound, computed))

    analyzer._walk_output_tail(VarTail(direction="out", value="BoundOut"), context, ["Root"])
    analyzer._walk_output_tail(
        BinOp(left=VarRef("ComputedIn"), op="+", right=VarRef("ComputedIn")),
        context,
        ["Root"],
    )

    assert analyzer._get_usage(bound).written is True
    assert analyzer._get_usage(computed).read is True


def test_output_tail_ignores_absent_literal_and_unnamed_values() -> None:
    bound = Variable(name="BoundOut", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer()
    context = _context(_env(bound))

    analyzer._walk_output_tail(None, context, ["Root"])
    analyzer._walk_output_tail(VarTail(direction="out", value=7), context, ["Root"])
    analyzer._walk_output_tail("On", context, ["Root"])

    assert analyzer._get_usage(bound).written is False
    assert analyzer._get_usage(bound).read is False


def test_output_tail_rejects_an_unexpected_tail_shape() -> None:
    analyzer = _analyzer()

    with pytest.raises(ValueError, match="_walk_output_tail: unexpected tail type object"):
        analyzer._walk_output_tail(cast(Tail, object()), _context(), ["Root"])


def test_input_tail_reads_a_resolved_field_and_falls_back_to_the_environment_base() -> None:
    record = Variable(name="Rec", datatype="OuterRecord")
    fallback = Variable(name="Fallback", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer()
    context = _context(_env(record, fallback))

    analyzer._walk_tail(VarTail(direction="in", value="Rec.Alpha"), context, ["Root"])
    analyzer._walk_tail(VarTail(direction="in", value="Fallback.Leaf"), context, ["Root"])

    assert analyzer._get_usage(record).field_reads == {"Alpha": [["Root"]]}
    assert analyzer._get_usage(fallback).read is True


def test_input_tail_counts_an_unresolved_reference_without_credit() -> None:
    known = Variable(name="KnownTail", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer(debug=True)
    context = _context(_env(known))

    analyzer._walk_tail(VarTail(direction="in", value="UnknownTail.Leaf"), context, ["Root"])

    assert analyzer._unresolved_variable_lookup_total == 1
    assert analyzer._unresolved_variable_lookup_counts["UnknownTail"] == 1
    assert analyzer._get_usage(known).read is False
    assert analyzer.access_graph.by_path_key == {}


@pytest.mark.parametrize(
    "tail",
    [
        pytest.param(None, id="absent"),
        pytest.param(VarTail(direction="in", value=LitStringTail(keyword="LitString", text="Shown")), id="quoted"),
        pytest.param(VarTail(direction="in", value=5), id="unnamed-literal"),
        pytest.param("On", id="bare-string"),
    ],
)
def test_input_tail_ignores_values_that_bind_no_variable(tail: Tail | None) -> None:
    analyzer = _analyzer()

    analyzer._walk_tail(tail, _context(), ["Root"])

    assert analyzer.access_graph.by_path_key == {}


def test_input_tail_walks_an_expression_and_rejects_an_unexpected_shape() -> None:
    operand = Variable(name="TailOperand", datatype=ScalarDatatype.BOOLEAN)
    analyzer = _analyzer()
    context = _context(_env(operand))

    analyzer._walk_tail(NotOp(operand=VarRef("TailOperand")), context, ["Root"])

    assert analyzer._get_usage(operand).read is True
    with pytest.raises(ValueError, match="_walk_tail: unexpected tail type object"):
        analyzer._walk_tail(cast(Tail, object()), context, ["Root"])


def test_mark_var_by_basename_skips_empty_and_graphics_only_names() -> None:
    graphics = Variable(name="Bool_Value", datatype=ScalarDatatype.BOOLEAN)
    ordinary = Variable(name="Ordinary", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer()
    env = _env(graphics, ordinary)

    analyzer._mark_var_by_basename(None, env, ["Root"])
    analyzer._mark_var_by_basename("", env, ["Root"])
    analyzer._mark_var_by_basename("Bool_Value", env, ["Root"])
    assert analyzer._get_usage(graphics).read is False

    analyzer._mark_var_by_basename("Ordinary", env, ["Root"], is_ui_read=True)
    assert analyzer._get_usage(ordinary).read is True
    assert analyzer._get_usage(ordinary).ui_read is True


def test_mark_var_by_basename_reaches_a_global_declaration() -> None:
    global_variable = Variable(name="GlobalSignal", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer(localvariables=[global_variable])

    analyzer._mark_var_by_basename("GlobalSignal", {}, ["Root"])

    assert analyzer._get_usage(global_variable).read is True
    assert analyzer._get_usage(global_variable).ui_read is False


def test_mark_var_by_basename_records_unresolved_names_only_in_debug_mode() -> None:
    analyzer = _analyzer()
    analyzer._mark_var_by_basename("OfflineSignal", {}, ["Root", "Block"])
    assert analyzer._unresolved_variable_lookup_total == 0

    debug_analyzer = _analyzer(debug=True)
    debug_analyzer._mark_var_by_basename("OfflineSignal", {}, ["Root", "Block"])
    debug_analyzer._mark_var_by_basename(
        "OfflineSignal",
        {"Known": Variable(name="Known", datatype=ScalarDatatype.INTEGER)},
        ["Root"],
    )

    assert debug_analyzer._unresolved_variable_lookup_total == 2
    assert debug_analyzer._unresolved_variable_lookup_counts["OfflineSignal"] == 2
    assert debug_analyzer._unresolved_variable_lookup_examples["OfflineSignal"] == (0, "Root -> Block")


def test_mark_var_by_basename_tolerates_missing_debug_counters() -> None:
    analyzer = _analyzer(debug=True)
    analyzer._unresolved_variable_lookup_counts = cast("dict[str, int]", None)
    analyzer._unresolved_variable_lookup_examples = cast("dict[str, tuple[int, str]]", None)

    analyzer._mark_var_by_basename("OfflineSignal", {}, ["Root"])

    assert analyzer._unresolved_variable_lookup_total == 1


# ---------------------------------------------------------------------------
# Header, interactor, and graph traversal
# ---------------------------------------------------------------------------


def test_header_arguments_read_enable_view_and_assignment_tails() -> None:
    enable, view, assigned = _variables(("EnableGate", "ViewGate", "AssignGate"))
    analyzer = _analyzer()
    context = _context(_env(enable, view, assigned))
    header = ModuleHeader(
        name="Child",
        invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0),
        arguments=ModuleArguments(
            enable=EnableClause(enabled=True, tail=VarRef("EnableGate")),
            module_in_view=ModuleInViewClause(in_view=True, tail=VarRef("ViewGate")),
            assigns=(
                AssignClause(name="Width", value=IntLiteral(1), tail=VarRef("AssignGate")),
                AssignClause(name="Height", value=IntLiteral(1)),
            ),
        ),
    )

    analyzer._walk_header_enable(header, context, ["Root", "Child"])

    for variable in (enable, view, assigned):
        usage = analyzer._get_usage(variable)
        assert usage.read is True
        assert usage.ui_read is True


def test_header_invoke_tails_are_ui_reads() -> None:
    coordinate = Variable(name="CoordinateGate", datatype=ScalarDatatype.REAL)
    analyzer = _analyzer()
    context = _context(_env(coordinate))
    header = ModuleHeader(
        name="Child",
        invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0),
        invoke_coord_tails=[VarRef("CoordinateGate")],
    )

    analyzer._walk_header_invoke_tails(header, context, ["Root", "Child"])

    usage = analyzer._get_usage(coordinate)
    assert usage.read is True
    assert usage.ui_read is True


def test_header_groupconn_ignores_non_references_and_empty_names() -> None:
    analyzer = _analyzer()
    context = _context()

    analyzer._walk_header_groupconn(
        ModuleHeader(name="Child", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)), context, ["Root"]
    )
    analyzer._walk_header_groupconn(
        ModuleHeader(name="Child", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0), groupconn=VarRef("")),
        context,
        ["Root"],
    )
    analyzer._walk_header_groupconn(
        ModuleHeader(name="Child", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0), groupconn=VarRef("MissingGroup")),
        context,
        ["Root"],
    )

    assert analyzer.access_graph.by_path_key == {}


def test_header_groupconn_reads_a_local_or_mapped_group_variable() -> None:
    local = Variable(name="LocalGroup", datatype=ScalarDatatype.INTEGER)
    mapped = Variable(name="MappedGroup", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer()
    parent = _context(_env(mapped))
    local_context = _context(_env(local), parent=parent)

    analyzer._walk_header_groupconn(
        ModuleHeader(name="Child", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0), groupconn=VarRef("LocalGroup")),
        local_context,
        ["Root", "Child"],
    )
    analyzer._walk_header_groupconn(
        ModuleHeader(name="Child", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0), groupconn=VarRef("MappedGroup")),
        _context(parent=parent),
        ["Root", "Child"],
    )

    assert analyzer._get_usage(local).read is True
    assert analyzer._get_usage(mapped).read is True


def test_header_groupconn_falls_back_when_the_resolver_missed_the_base() -> None:
    base = Variable(name="Package", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer()

    stub_context = _context()
    header = ModuleHeader(
        name="Child",
        invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0),
        groupconn=VarRef("Package.Member"),
    )

    # A reference resolved before the base entered the scope caches the miss.
    # The dotted local lookup also misses, so only the base-name fallback sees
    # the variable that is now in the environment.
    assert stub_context.resolve_variable("Package.Member")[0] is None
    stub_context.env[identifier_key("Package")] = base

    analyzer._walk_header_groupconn(header, stub_context, ["Root", "Child"])

    assert analyzer._get_usage(base).read is True


def test_typedef_groupconn_reads_a_local_or_mapped_group_variable() -> None:
    local = Variable(name="LocalGroup", datatype=ScalarDatatype.INTEGER)
    mapped = Variable(name="MappedGroup", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer()
    parent = _context(_env(mapped))
    local_context = _context(_env(local), parent=parent)

    analyzer._walk_typedef_groupconn(
        ModuleTypeDef(name="ChildType", groupconn=VarRef("LocalGroup")),
        local_context,
        ["Root", "TypeDef:ChildType"],
    )
    analyzer._walk_typedef_groupconn(
        ModuleTypeDef(name="ChildType", groupconn=VarRef("MappedGroup")),
        _context(parent=parent),
        ["Root", "TypeDef:ChildType"],
    )

    assert analyzer._get_usage(local).read is True
    assert analyzer._get_usage(mapped).read is True


def test_typedef_groupconn_ignores_non_references_empty_and_unresolved_names() -> None:
    analyzer = _analyzer()
    context = _context()

    analyzer._walk_typedef_groupconn(ModuleTypeDef(name="ChildType"), context, ["Root", "TypeDef:ChildType"])
    analyzer._walk_typedef_groupconn(
        ModuleTypeDef(name="ChildType", groupconn=VarRef("")),
        context,
        ["Root", "TypeDef:ChildType"],
    )
    analyzer._walk_typedef_groupconn(
        ModuleTypeDef(name="ChildType", groupconn=VarRef("MissingGroup")),
        context,
        ["Root", "TypeDef:ChildType"],
    )

    assert analyzer.access_graph.by_path_key == {}


def test_header_groupconn_resolves_a_record_field_reference() -> None:
    record = Variable(name="GroupRecord", datatype="GroupRecordType")
    analyzer = _analyzer(datatype_defs=[_datatype("GroupRecordType", (("Member", ScalarDatatype.INTEGER),))])
    context = _context(_env(record))

    analyzer._walk_header_groupconn(
        ModuleHeader(
            name="Child",
            invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0),
            groupconn=VarRef("GroupRecord.Member"),
        ),
        context,
        ["Root", "Child"],
    )

    assert analyzer._get_usage(record).field_reads == {"Member": [["Root", "Child"]]}


def test_typedef_groupconn_resolves_a_record_field_reference() -> None:
    record = Variable(name="GroupRecord", datatype="GroupRecordType")
    analyzer = _analyzer(datatype_defs=[_datatype("GroupRecordType", (("Member", ScalarDatatype.INTEGER),))])
    context = _context(_env(record))

    analyzer._walk_typedef_groupconn(
        ModuleTypeDef(name="ChildType", groupconn=VarRef("GroupRecord.Member")),
        context,
        ["Root", "TypeDef:ChildType"],
    )

    assert analyzer._get_usage(record).field_reads == {"Member": [["Root", "TypeDef:ChildType"]]}


def test_graph_object_text_bindings_and_tails_are_ui_reads() -> None:
    shown = Variable(name="ShownText", datatype=ScalarDatatype.STRING)
    tailed = Variable(name="TailGate", datatype=ScalarDatatype.BOOLEAN)
    analyzer = _analyzer()
    context = _context(_env(shown, tailed))
    graph_object = GraphObject(
        type="Text",
        properties={"text_vars": [VarRef("ShownText"), VarRef("")], "tails": [VarRef("TailGate")]},
    )

    analyzer._walk_graph_object(graph_object, context, ["Root", "Graph"])

    assert analyzer._get_usage(shown).ui_read is True
    assert analyzer._get_usage(tailed).ui_read is True
    assert analyzer.access_graph.by_path_key != {}


def test_state_binding_tail_returns_the_output_binding_not_an_input_binding() -> None:
    interactor = InteractObject(
        type="TextBox_",
        properties={
            "body": [
                AssignClause(name="Variable", value=False, tail=VarTail(direction="in", value="IgnoredIn")),
                AssignClause(name="Variable", value=False, tail=None),
            ],
            "assigns": [AssignClause(name="Variable", value=False, tail=VarTail(direction="out", value="ShownState"))],
        },
    )

    tail = objects_module._state_binding_tail(interactor)

    assert tail is not None
    assert tail.bound_name == "ShownState"


# ---------------------------------------------------------------------------
# Statement, sequence, and module-code walking
# ---------------------------------------------------------------------------


def test_walk_stmt_or_expr_ignores_absent_and_empty_references() -> None:
    analyzer = _analyzer()
    context = _context()

    analyzer._walk_stmt_or_expr(None, context, ["Root"])
    analyzer._walk_stmt_or_expr(VarRef(""), context, ["Root"])

    assert analyzer.access_graph.by_path_key == {}


def test_walk_stmt_or_expr_walks_a_list_and_a_tuple_of_nodes() -> None:
    first, second = _variables(("FirstListed", "SecondListed"))
    analyzer = _analyzer()
    context = _context(_env(first, second))

    analyzer._walk_stmt_or_expr([VarRef("FirstListed"), (VarRef("SecondListed"),)], context, ["Root"])
    analyzer._walk_stmt_or_expr([], context, ["Root"])

    assert analyzer._get_usage(first).read is True
    assert analyzer._get_usage(second).read is True


def test_walk_stmt_or_expr_walks_ternary_branches_and_optional_else() -> None:
    condition, then_value, other_value, else_value = _variables(("Condition", "ThenValue", "OtherValue", "ElseValue"))
    analyzer = _analyzer()
    context = _context(_env(condition, then_value, other_value, else_value))

    analyzer._walk_stmt_or_expr(
        TernaryOp(
            branches=((VarRef("Condition"), VarRef("ThenValue")), (VarRef("Condition"), VarRef("OtherValue"))),
            else_expr=VarRef("ElseValue"),
        ),
        context,
        ["Root"],
    )
    analyzer._walk_stmt_or_expr(
        TernaryOp(branches=((VarRef("Condition"), VarRef("ThenValue")),), else_expr=None),
        context,
        ["Root"],
    )

    for variable in (condition, then_value, other_value, else_value):
        assert analyzer._get_usage(variable).read is True


def test_assignment_with_an_unnamed_target_still_walks_its_value() -> None:
    value = Variable(name="AssignedValue", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer()
    context = _context(_env(value))

    analyzer._walk_stmt_or_expr(Assignment(target=VarRef(""), value=VarRef("AssignedValue")), context, ["Root"])

    assert analyzer._get_usage(value).read is True


def test_equation_without_a_name_walks_its_code_without_a_site() -> None:
    value, named = _variables(("UnnamedValue", "NamedValue"))
    analyzer = _analyzer()
    context = _context(_env(value, named))
    module_code = ModuleCode(
        equationblocks=[
            Equation(name="", code=[Assignment(target=VarRef(""), value=VarRef("UnnamedValue"))]),
            Equation(name="Main", code=[Assignment(target=VarRef("NamedTarget"), value=VarRef("NamedValue"))]),
        ],
    )

    analyzer._walk_module_code(module_code, context, ["Root"])

    assert analyzer._get_usage(value).read is True
    assert analyzer._get_usage(named).read is True
    assert analyzer.site_str() == ""


def test_unconditional_equation_write_skips_a_target_without_a_name() -> None:
    secure, plain_input, empty_value = _variables(("SecureTarget", "PlainInput", "EmptyValue"))
    analyzer = _analyzer()
    facts = analyzer._secure_candidate_facts
    assert facts is not None
    context = _context(_env(secure, plain_input, empty_value))
    module_code = ModuleCode(
        equationblocks=[
            Equation(name="Named", code=[Assignment(target=VarRef("SecureTarget"), value=VarRef("PlainInput"))]),
            Equation(name="Unnamed", code=[Assignment(target=VarRef(""), value=VarRef("EmptyValue"))]),
        ],
    )

    analyzer._walk_module_code(module_code, context, ["Root"])

    assert facts.unconditional_equation_writes == {id(secure)}
    assert analyzer._get_usage(empty_value).read is True


def test_set_current_statement_falls_back_to_an_empty_text_when_formatting_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    analyzer = _analyzer()

    def _raise(_obj: object) -> str:
        raise RuntimeError("cannot format")

    monkeypatch.setattr(walk_module, "_format_expr", _raise)
    analyzer._set_current_statement(VarRef("Unformattable"))

    assert analyzer._current_stmt_text == ""


def test_current_statement_text_is_empty_when_no_statement_is_current() -> None:
    analyzer = _analyzer()
    analyzer._current_stmt_obj = None
    analyzer._current_stmt_text_cache = None

    assert analyzer._current_stmt_text == ""


def _step(
    name: str,
    *,
    enter: tuple[Assignment, ...] = (),
    active: tuple[Assignment, ...] = (),
    exit_: tuple[Assignment, ...] = (),
    fork: SFCFork | None = None,
) -> SFCStep:
    return SFCStep(
        kind="step",
        name=name,
        code=SFCCodeBlocks(enter=list(enter), active=list(active), exit=list(exit_)),
        fork=fork,
    )


def test_sequence_step_walks_enter_active_and_exit_code() -> None:
    names = ("EnterTarget", "EnterSource", "ActiveTarget", "ActiveSource", "ExitTarget", "ExitSource")
    variables = _variables(names)
    analyzer = _analyzer()
    context = _context(_env(*variables))
    step = _step(
        "Start",
        enter=(Assignment(target=VarRef("EnterTarget"), value=VarRef("EnterSource")),),
        active=(Assignment(target=VarRef("ActiveTarget"), value=VarRef("ActiveSource")),),
        exit_=(Assignment(target=VarRef("ExitTarget"), value=VarRef("ExitSource")),),
    )

    conditions = analyzer._walk_seq_nodes([step], context.env, ["Root", "Seq"], context)

    assert conditions == []
    for name in ("EnterTarget", "ActiveTarget", "ExitTarget"):
        assert analyzer._get_usage(next(v for v in variables if v.name == name)).written is True
    for name in ("EnterSource", "ActiveSource", "ExitSource"):
        assert analyzer._get_usage(next(v for v in variables if v.name == name)).read is True


def test_sequence_transitions_return_their_guards_to_the_next_container() -> None:
    guard = Variable(name="GuardA", datatype=ScalarDatatype.BOOLEAN)
    analyzer = _analyzer()
    context = _context(_env(guard))
    transition = SFCTransition(name="Next", condition=VarRef("GuardA"))

    conditions = analyzer._walk_seq_nodes([transition], context.env, ["Root", "Seq"], context)

    assert conditions == [transition.condition]
    assert analyzer._get_usage(guard).read is True


def test_sequence_stops_after_a_forked_step() -> None:
    entered = Variable(name="ForkedEnter", datatype=ScalarDatatype.INTEGER)
    guard = Variable(name="AfterForkGuard", datatype=ScalarDatatype.BOOLEAN)
    analyzer = _analyzer()
    context = _context(_env(entered, guard))
    forked_step = _step(
        "Forked",
        enter=(Assignment(target=VarRef("ForkedEnter"), value=VarRef("ForkedEnter")),),
        fork=SFCFork(targets=("Elsewhere",)),
    )

    conditions = analyzer._walk_seq_nodes(
        [forked_step, SFCTransition(name="Unreachable", condition=VarRef("AfterForkGuard"))],
        context.env,
        ["Root", "Seq"],
        context,
    )

    assert conditions == []
    assert analyzer._get_usage(entered).written is True
    assert analyzer._get_usage(guard).read is False


def test_sequence_stops_after_a_forked_transition() -> None:
    guard = Variable(name="ForkGuard", datatype=ScalarDatatype.BOOLEAN)
    analyzer = _analyzer()
    context = _context(_env(guard))
    forked_transition = SFCTransition(
        name="Forked",
        condition=VarRef("ForkGuard"),
        fork=SFCFork(targets=("Elsewhere",)),
    )

    conditions = analyzer._walk_seq_nodes([forked_transition], context.env, ["Root", "Seq"], context)

    assert conditions == []
    assert analyzer._get_usage(guard).read is True


def test_nested_sequence_containers_collect_their_falling_through_guards() -> None:
    names = ("GuardAltOne", "GuardAltTwo", "GuardSub", "GuardSubTransition", "GuardLast")
    variables = _variables(names, ScalarDatatype.BOOLEAN)
    analyzer = _analyzer()
    context = _context(_env(*variables))
    alternative = SFCAlternative(
        branches=[
            [SFCTransition(name="AltOne", condition=VarRef("GuardAltOne"))],
            [SFCTransition(name="AltTwo", condition=VarRef("GuardAltTwo"))],
        ],
    )
    subsequence = SFCSubsequence(
        name="Sub",
        body=[SFCTransition(name="SubStep", condition=VarRef("GuardSub"))],
    )
    transition_sub = SFCTransitionSub(
        name="SubTransition",
        body=[SFCTransition(name="Inner", condition=VarRef("GuardSubTransition"))],
    )
    last = SFCTransition(name="Last", condition=VarRef("GuardLast"))

    conditions = analyzer._walk_seq_nodes(
        [alternative, subsequence, transition_sub, last, CodeComment(text="(* note *)")],
        context.env,
        ["Root", "Seq"],
        context,
    )

    assert len(conditions) == 5
    for variable in variables:
        assert analyzer._get_usage(variable).read is True


@pytest.mark.parametrize("name", ["Named", None])
def test_sequence_walks_its_code_with_and_without_a_name(name: str | None) -> None:
    entered = Variable(name="SeqEnter", datatype=ScalarDatatype.INTEGER)
    read = Variable(name="SeqRead", datatype=ScalarDatatype.INTEGER)
    analyzer = _analyzer()
    context = _context(_env(entered, read))
    sequence = Sequence(
        name=name,
        type="SEQUENCE",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[_step("Step", enter=(Assignment(target=VarRef("SeqEnter"), value=VarRef("SeqRead")),))],
    )

    analyzer._walk_sequence(sequence, context, ["Root", "Seq"])

    assert analyzer._get_usage(entered).written is True
    assert analyzer._get_usage(read).read is True
    assert analyzer.site_str() == ""


def test_interact_object_plan_cache_reuses_extracted_nodes_and_handles_procedure() -> None:
    shown = Variable(name="ShownState", datatype=ScalarDatatype.BOOLEAN)
    gate = Variable(name="TailGate", datatype=ScalarDatatype.BOOLEAN)
    analyzer = _analyzer()
    context = _context(_env(shown, gate))
    interactor = InteractObject(
        type="TextBox_",
        properties={
            "body": [
                AssignClause(name="Variable", value=False, tail=VarTail(direction="out", value="ShownState")),
            ],
            "tails": [VarTail(direction="in", value="TailGate")],
            "procedure": ProcedureCall(name="ToggleWindow", args=(VarRef("ShownState"),)),
        },
    )

    analyzer._walk_interact_object(interactor, context, ["Root", "Panel"])
    first_plan = analyzer._interned_interact_object_plans[id(interactor)][1]
    analyzer._walk_interact_object(interactor, context, ["Root", "Panel"])

    assert analyzer._interned_interact_object_plans[id(interactor)][1] is first_plan
    assert analyzer._get_usage(shown).read is True
    assert analyzer._get_usage(shown).written is True
    assert analyzer._get_usage(gate).read is True


def test_interact_object_without_state_or_procedure_keeps_plain_tails() -> None:
    tailed = Variable(name="PlainTail", datatype=ScalarDatatype.BOOLEAN)
    analyzer = _analyzer()
    context = _context(_env(tailed))
    interactor = InteractObject(
        type="SimpleInteract",
        properties={"tails": [VarTail(direction="in", value="PlainTail")]},
    )

    analyzer._walk_interact_object(interactor, context, ["Root", "Panel"])

    assert analyzer._get_usage(tailed).ui_read is True

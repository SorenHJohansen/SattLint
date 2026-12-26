# pyright: reportPrivateUsage=false
"""Focused regression tests for cached variable traversal and effect plans."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sattline_parser.ast import (
    Assignment,
    BinOp,
    BoolOp,
    CodeItem,
    Compare,
    DataType,
    FloatLiteral,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    IntLiteral,
    LitStringTail,
    MappingSource,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    NotOp,
    ParameterMapping,
    ScalarDatatype,
    TernaryOp,
    UnaryOp,
    VarRef,
    VarTail,
)
from sattline_parser.models.ast_model import BasePicture, Equation, Variable

from sattlint.analyzers.variables import IssueKind, VariablesAnalyzer
from sattlint.analyzers.variables import _variable_traversal_walk as walk_module
from sattlint.analyzers.variables._variable_effect_plan import (
    EffectSourceCallPlan,
    prepare_call_semantics,
)
from sattlint.analyzers.variables._variable_traversal_plan import (
    StmtPlan,
    compile_call_effect_flow_plan,
    compile_effect_source_plan,
    record_call_effect_flow_plan,
    resolve_effect_source_plan,
)
from sattlint.analyzers.variables._variables_submodules import _emit_alias_link
from sattlint.core import call_signatures as call_signatures_module
from sattlint.parser_api import parse_source_text
from sattlint.utils.casefolding import identifier_key
from tests.analyzers.variables.test_variables_effect_flow import build_tracker, scope_context


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _mapping(target: str, source: str) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref(source),
        source_literal=None,
    )


def _equation(name: str, code: list[CodeItem]) -> Equation:
    return Equation(name=name, position=(0.0, 0.0), size=(1.0, 1.0), code=code)


def _typedef_with_equation(name: str, statement: CodeItem) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Sink", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(equationblocks=[_equation("Main", [statement])]),
        origin_file="Root.s",
        origin_lib="Root",
    )


def _base_picture(typedef: ModuleTypeDef, instances: list[ModuleTypeInstance], actuals: list[Variable]) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[typedef],
        localvariables=actuals,
        submodules=list(instances),
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="Root",
    )


def test_traversal_plan_compiles_shared_nodes_once_and_resets_with_analyzer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statement = Assignment(target=_varref("Sink"), value=BinOp(left=_varref("Input"), op="+", right=IntLiteral(1)))
    typedef = _typedef_with_equation("WorkerType", statement)
    first_actual = Variable(name="FirstActual", datatype=ScalarDatatype.INTEGER)
    second_actual = Variable(name="SecondActual", datatype=ScalarDatatype.INTEGER)
    bp = _base_picture(
        typedef,
        [
            ModuleTypeInstance(
                header=_hdr("First"), moduletype_name="WorkerType", parametermappings=[_mapping("Input", "FirstActual")]
            ),
            ModuleTypeInstance(
                header=_hdr("Second"),
                moduletype_name="WorkerType",
                parametermappings=[_mapping("Input", "SecondActual")],
            ),
        ],
        [first_actual, second_actual],
    )
    analyzer = VariablesAnalyzer(bp, selected_issue_kinds=frozenset({IssueKind.NEVER_READ, IssueKind.UNUSED}))
    original_compile = walk_module.compile_traversal_plan
    compiled_statement_ids: list[int] = []

    def _counting_compile(node: object) -> StmtPlan:
        if node is statement:
            compiled_statement_ids.append(id(node))
        return original_compile(node)

    monkeypatch.setattr(walk_module, "compile_traversal_plan", _counting_compile)

    first_issues = analyzer.run()
    assert compiled_statement_ids == [id(statement)]
    assert analyzer.get_usage(first_actual).read is True
    assert analyzer.get_usage(second_actual).read is True

    second_issues = analyzer.run()
    assert compiled_statement_ids == [id(statement), id(statement)]
    assert [issue.kind for issue in second_issues] == [issue.kind for issue in first_issues]


def test_if_control_flow_nesting_replays_conditions_and_branches_for_each_instance() -> None:
    statement = IfStmt(
        branches=(
            (
                Compare(left=FuncCall(name="ABS", args=(_varref("Input"),)), op=">", right=IntLiteral(0)),
                (Assignment(target=_varref("Sink"), value=_varref("Input")),),
            ),
        ),
        else_block=(Assignment(target=_varref("Sink"), value=IntLiteral(0)),),
    )
    typedef = _typedef_with_equation("BranchType", statement)
    first_actual = Variable(name="FirstActual", datatype=ScalarDatatype.INTEGER)
    second_actual = Variable(name="SecondActual", datatype=ScalarDatatype.INTEGER)
    bp = _base_picture(
        typedef,
        [
            ModuleTypeInstance(
                header=_hdr("First"), moduletype_name="BranchType", parametermappings=[_mapping("Input", "FirstActual")]
            ),
            ModuleTypeInstance(
                header=_hdr("Second"),
                moduletype_name="BranchType",
                parametermappings=[_mapping("Input", "SecondActual")],
            ),
        ],
        [first_actual, second_actual],
    )
    analyzer = VariablesAnalyzer(bp)

    analyzer.run()

    assert analyzer.get_usage(first_actual).read is True
    assert analyzer.get_usage(second_actual).read is True
    assert ("ROOT", "FIRSTACTUAL") in analyzer.effect_flow_edges
    assert ("ROOT", "SECONDACTUAL") in analyzer.effect_flow_edges


def test_effect_source_plan_matches_direct_collection_for_supported_expressions() -> None:
    first = Variable(name="First", datatype=ScalarDatatype.INTEGER)
    second = Variable(name="Second", datatype=ScalarDatatype.INTEGER)
    context = scope_context(env={identifier_key("First"): first, identifier_key("Second"): second})
    tracker, _edges, _external, _usage, _access = build_tracker()

    expressions = [
        VarRef("First"),
        BinOp(left=VarRef("First"), op="+", right=VarRef("Second")),
        BoolOp(operands=(Compare(left=VarRef("First"), op=">", right=IntLiteral(0)), VarRef("Second")), op="AND"),
        NotOp(operand=VarRef("First")),
        UnaryOp(operand=VarRef("Second"), op="-"),
        TernaryOp(branches=((VarRef("First"), VarRef("Second")),), else_expr=VarRef("First")),
        FuncCall(name="ABS", args=(VarRef("First"),)),
        FuncCall(name="CopyVariable", args=(VarRef("First"), VarRef("Second"))),
        FuncCall(name="InitVariable", args=(VarRef("Second"), VarRef("First"))),
        FuncCall(name="UnknownProcedure", args=(VarRef("First"),)),
        [VarRef("First"), (VarRef("Second"),)],
        IntLiteral(4),
    ]

    for expression in expressions:
        direct = tracker.collect_expression_effect_sources(expression, context)
        planned = resolve_effect_source_plan(compile_effect_source_plan(expression), tracker, context)
        assert planned == direct


def test_effect_source_plan_matches_direct_collection_for_nested_and_invalid_shapes() -> None:
    first = Variable(name="First", datatype=ScalarDatatype.INTEGER)
    second = Variable(name="Second", datatype=ScalarDatatype.INTEGER)
    context = scope_context(env={identifier_key("First"): first, identifier_key("Second"): second})
    tracker, _edges, _external, _usage, _access = build_tracker()

    expressions = [
        None,
        VarRef(""),
        BinOp(left=FuncCall(name="NestedFn", args=(VarRef("First"),)), op="+", right=VarRef("Second")),
        TernaryOp(branches=((VarRef("First"), VarRef("Second")),), else_expr=None),
        Assignment(target=VarRef(""), value=VarRef("First")),
        FuncCall(name="", args=(VarRef("First"),)),
        FuncCall(name="CopyVariable", args=()),
        FuncCall(name="CopyVariable", args=(IntLiteral(1), VarRef("First"))),
        FuncCall(name="InitVariable", args=(VarRef("First"),)),
        FuncCall(name="InitVariable", args=(VarRef("First"), IntLiteral(2))),
        FuncCall(name="ABS", args=(VarRef("First"), VarRef("Second"))),
    ]

    for expression in expressions:
        direct = tracker.collect_expression_effect_sources(expression, context)
        planned = resolve_effect_source_plan(compile_effect_source_plan(expression), tracker, context)
        assert planned == direct

    assert prepare_call_semantics(None).fn_name is None
    assert (
        resolve_effect_source_plan(
            EffectSourceCallPlan(mode="ref", ref=None, arguments=()),
            tracker,
            context,
        )
        == set()
    )


def test_call_effect_plan_matches_direct_effect_flow_for_special_and_signed_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    context = scope_context(
        env={identifier_key("Source"): source, identifier_key("Target"): target},
    )
    direct_tracker, direct_edges, _direct_external, _direct_usage, _direct_access = build_tracker()
    planned_tracker, planned_edges, _planned_external, _planned_usage, _planned_access = build_tracker()

    def _signature(name: str) -> object:
        if name == "SignedFn":
            return SimpleNamespace(
                parameters=(
                    SimpleNamespace(direction="in"),
                    SimpleNamespace(direction="out"),
                    SimpleNamespace(direction="inout"),
                )
            )
        return None

    monkeypatch.setattr(call_signatures_module, "get_function_signature", _signature)
    calls = [
        (None, ()),
        ("CopyVariable", (VarRef("Source"), VarRef("Target"))),
        ("CopyVariable", ("Source", VarRef("Target"))),
        ("CopyVariable", ("", VarRef("Target"))),
        ("CopyVariable", (VarRef("Source"),)),
        ("CopyVariable", (IntLiteral(1), VarRef("Target"))),
        ("InitVariable", (VarRef("Target"), VarRef("Source"))),
        ("InitVariable", (VarRef("Target"),)),
        ("InitVariable", (VarRef("Target"), IntLiteral(1))),
        ("SignedFn", (VarRef("Source"), VarRef("Target"), VarRef("Source"))),
        ("SignedFn", (VarRef("Source"), IntLiteral(1), VarRef("Source"))),
        ("SignedFn", (VarRef("Source"), VarRef("Missing"), VarRef("Source"))),
        ("SignedFn", (VarRef("Source"), VarRef("Target"), VarRef("Source"), VarRef("Target"))),
        ("UnknownFn", (VarRef("Source"),)),
        ("CreateArray", ()),
        ("CreateArray", (VarRef("Target"), IntLiteral(0), IntLiteral(0), VarRef("Source"))),
        ("CreateArray", (IntLiteral(0), IntLiteral(1), IntLiteral(2), VarRef("Source"))),
        ("GetArray", (VarRef("Target"), IntLiteral(0), VarRef("Source"))),
    ]
    for fn_name, args in calls:
        direct_tracker.record_function_call_effect_flow(fn_name, list(args), context)
        record_call_effect_flow_plan(compile_call_effect_flow_plan(fn_name, tuple(args)), planned_tracker, context)

    assert dict(planned_edges) == dict(direct_edges)
    planned_tracker.enabled = False
    record_call_effect_flow_plan(
        compile_call_effect_flow_plan("CopyVariable", (VarRef("Source"), VarRef("Target"))), planned_tracker, context
    )
    assert dict(planned_edges) == dict(direct_edges)


def test_traversal_plan_replays_all_expression_and_control_shapes() -> None:
    first = Variable(name="First", datatype=ScalarDatatype.INTEGER)
    second = Variable(name="Second", datatype=ScalarDatatype.INTEGER)
    result = Variable(name="Result", datatype=ScalarDatatype.INTEGER)
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[first, second, result],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="Root",
    )
    analyzer = VariablesAnalyzer(bp)
    context = analyzer.context_builder.build_for_basepicture()
    path = ["Root"]
    nodes: list[object] = [
        None,
        VarRef(""),
        VarRef("First"),
        IntLiteral(5),
        FloatLiteral(1.5),
        UnaryOp(operand=VarRef("First"), op="-"),
        NotOp(operand=VarRef("First")),
        Compare(left=VarRef("First"), op=">", right=IntLiteral(0)),
        BinOp(left=VarRef("First"), op="+", right=VarRef("Second")),
        BoolOp(operands=(VarRef("First"), VarRef("Second")), op="AND"),
        TernaryOp(branches=((VarRef("First"), VarRef("Second")),), else_expr=None),
        TernaryOp(branches=((VarRef("First"), VarRef("Second")),), else_expr=VarRef("First")),
        FuncCall(name="ABS", args=(VarRef("First"),)),
        FuncCallStmt(call=FuncCall(name="ABS", args=(VarRef("First"),))),
        Assignment(target=VarRef("Result"), value=VarRef("First")),
        IfStmt(branches=(), else_block=()),
        IfStmt(
            branches=((VarRef("First"), (Assignment(target=VarRef("Result"), value=VarRef("Second")),)),),
            else_block=(Assignment(target=VarRef("Result"), value=IntLiteral(0)),),
        ),
        VarTail(direction="in", value="First"),
        LitStringTail(keyword="LitString", text="Shown"),
        [VarRef("First"), (VarRef("Second"),)],
        object(),
    ]
    for node in nodes:
        analyzer._walk_stmt_or_expr(node, context, path)

    assert analyzer.get_usage(first).read is True
    assert analyzer.get_usage(second).read is True
    assert analyzer.get_usage(result).written is True


def test_traversal_and_alias_caches_fall_back_when_an_analyzer_has_no_cache_state() -> None:
    first = Variable(name="First", datatype=ScalarDatatype.INTEGER)
    second = Variable(name="Second", datatype=ScalarDatatype.INTEGER)
    analyzer = VariablesAnalyzer(BasePicture(header=_hdr("Root"), localvariables=[first, second]))
    context = analyzer.context_builder.build_for_basepicture()
    del analyzer._traversal_plan_cache
    del analyzer._alias_link_emission_cache

    analyzer._walk_stmt_or_expr(VarRef("First"), context, ["Root"])
    _emit_alias_link(analyzer, first, second, "Field")

    assert analyzer.get_usage(first).read is True
    assert analyzer.alias_links == [(first, second, "Field")]


def test_if_replay_skips_condition_effect_keys_while_disabled() -> None:
    condition = Variable(name="Condition", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    analyzer = VariablesAnalyzer(BasePicture(header=_hdr("Root"), localvariables=[condition, target]))
    context = analyzer.context_builder.build_for_basepicture()
    statement = IfStmt(
        branches=(
            (
                VarRef("Condition"),
                (Assignment(target=VarRef("Target"), value=VarRef("Condition")),),
            ),
        ),
        else_block=(),
    )
    tracker = analyzer.effect_flow_tracker
    tracker.enabled = False

    analyzer._walk_stmt_or_expr(statement, context, ["Root"])

    assert tracker._variable_effect_key_cache == {}
    assert tracker._resolved_effect_key_cache == {}
    assert tracker._effect_flow_display_names == {}

    tracker.enabled = True
    analyzer._walk_stmt_or_expr(statement, context, ["Root"])

    assert tracker._effect_flow_display_names[("ROOT", "CONDITION")] == "Root.Condition"
    assert tracker._effect_flow_display_names[("ROOT", "TARGET")] == "Root.Target"
    assert ("ROOT", "TARGET") in analyzer.effect_flow_edges[("ROOT", "CONDITION")]


_QUOTED_PARAMETER_SOURCE = """\
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   QuotedType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      'A.B': integer;
   LOCALVARIABLES
      Out: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK E COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      'A.B' = 'A.B';
   ENDDEF (*QuotedType*);

LOCALVARIABLES
   Actual: integer := 0;

SUBMODULES
   Inst Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : QuotedType ('A.B' => Actual);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""


def test_quoted_dotted_parameter_self_assignment_is_suppressed() -> None:
    picture = parse_source_text(_QUOTED_PARAMETER_SOURCE)
    analyzer = VariablesAnalyzer(picture)
    root_context = analyzer.context_builder.build_for_basepicture()
    moduletype = picture.moduletype_defs[0]
    instance = picture.submodules[0]
    assert isinstance(instance, ModuleTypeInstance)
    module_code = moduletype.modulecode
    assert module_code is not None
    equation_blocks = module_code.equationblocks
    assert equation_blocks is not None
    statement = equation_blocks[0].code[0]
    assert isinstance(statement, Assignment)
    context = analyzer.context_builder.build_for_typedef(
        moduletype,
        instance,
        root_context,
        module_path=["Demo", "Inst"],
        display_module_path=["Demo", "Inst"],
    )

    assert statement.target.name == "'A.B'"
    analyzer._walk_stmt_or_expr(statement, context, ["Demo", "Inst"])

    usage = analyzer.get_usage(picture.localvariables[0])
    assert usage.read is True
    assert usage.written is False


def test_alias_link_emission_cache_keeps_distinct_field_prefixes_and_resets() -> None:
    record = Variable(name="Config", datatype="Payload")
    payload = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[
            DataType(
                name="Payload",
                description=None,
                datecode=None,
                var_list=[
                    Variable(name="Left", datatype=ScalarDatatype.INTEGER),
                    Variable(name="Right", datatype=ScalarDatatype.INTEGER),
                ],
                origin_file="Root.s",
                origin_lib="Root",
            )
        ],
        moduletype_defs=[
            ModuleTypeDef(
                name="WorkerType",
                moduleparameters=[Variable(name="Input", datatype="Payload")],
                modulecode=ModuleCode(
                    equationblocks=[_equation("Main", [Assignment(target=_varref("Sink"), value=_varref("Input"))])]
                ),
                origin_file="Root.s",
                origin_lib="Root",
            )
        ],
        localvariables=[record],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("First"),
                moduletype_name="WorkerType",
                parametermappings=[_mapping("Input", "Config.Left")],
            ),
            ModuleTypeInstance(
                header=_hdr("Second"),
                moduletype_name="WorkerType",
                parametermappings=[_mapping("Input", "Config.Right")],
            ),
            ModuleTypeInstance(
                header=_hdr("Third"),
                moduletype_name="WorkerType",
                parametermappings=[_mapping("Input", "Config.Left")],
            ),
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="Root",
    )
    analyzer = VariablesAnalyzer(payload)
    analyzer.run()
    links = {(source.name, target.name, prefix) for source, target, prefix in analyzer.alias_links}
    assert any(prefix == "Left" for _source, _target, prefix in links)
    assert any(prefix == "Right" for _source, _target, prefix in links)
    first_count = len(analyzer.alias_links)
    analyzer.run()
    assert len(analyzer.alias_links) == first_count

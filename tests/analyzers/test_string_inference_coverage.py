# pyright: reportPrivateUsage=false
"""Behaviour tests for the exact string inference engine.

Each case pins a divergent inference outcome: two writers merged into one slot,
a cursor that keeps moving until the pass cap, a builtin that leaves its target
alone, a recursive module type stopped at the expansion depth, or an int
expression that is unknown instead of valued. The tests intentionally reach
private seams because the engine's fixed-point, merge, and guard rules are the
contract the string checks compose.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    CodeItem,
    Equation,
    FrameModule,
    IfStmt,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import (
    BinOp,
    FuncCall,
    FuncCallStmt,
    SLExpression,
    TernaryOp,
    UnaryOp,
    VarRef,
)

from sattlint.analyzers._string_models import (
    _MAX_CONTEXT_BUILD_DEPTH,
    _MAX_FIXED_POINT_PASSES,
    StringCandidate,
    StringInferenceResult,
    StringSlotKey,
    _AbstractState,
    _IntResult,
)
from sattlint.analyzers.string_contexts import resolve_string_slot
from sattlint.analyzers.string_inference import (
    ExactStringInferenceEngine,
    _stabilize_unknown_flags,
)
from sattlint.config.string_capacities import STANDARD_STRING_CAPACITIES
from sattlint.core.string_inference.engine import _local_slot_key
from sattlint.utils.casefolding import identifier_key


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _call(name: str, *args: SLExpression) -> FuncCallStmt:
    return FuncCallStmt(call=FuncCall(name=name, args=tuple(args)))


def _assign(name: str, value: SLExpression) -> Assignment:
    return Assignment(target=_varref(name), value=value)


def _equation(code: Sequence[CodeItem]) -> Equation:
    return Equation(name="Main", position=(0.0, 0.0), size=(1.0, 1.0), code=list(code))


def _base_picture(
    *,
    variables: list[Variable] | None = None,
    code: Sequence[CodeItem] | None = None,
    submodules: Sequence[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
    moduletype_defs: Sequence[ModuleTypeDef] | None = None,
) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        name="Root",
        localvariables=variables or [],
        submodules=list(submodules) if submodules is not None else [],
        moduletype_defs=list(moduletype_defs) if moduletype_defs is not None else [],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(equationblocks=[_equation(code)]) if code is not None else None,
    )


def _engine(base_picture: BasePicture, *, debug: bool = False) -> ExactStringInferenceEngine:
    return ExactStringInferenceEngine(base_picture, capacities=STANDARD_STRING_CAPACITIES, debug=debug)


def _param_mapping(
    target: str,
    *,
    source: str | None = None,
    source_literal: str | int | float | None = None,
    is_source_global: bool = False,
) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source=_varref(source) if source is not None else None,
        source_type=MappingSource.VARIABLE if source is not None else MappingSource.VALUE,
        is_duration=False,
        is_source_global=is_source_global,
        source_literal=source_literal,
    )


def _child(
    *,
    name: str = "Child",
    parameters: list[Variable] | None = None,
    variables: list[Variable] | None = None,
    code: Sequence[CodeItem] | None = None,
    mappings: Sequence[ParameterMapping] | None = None,
) -> SingleModule:
    return SingleModule(
        header=_hdr(name),
        moduleparameters=parameters or [],
        localvariables=variables or [],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[_equation(code)]) if code is not None else None,
        moduledef=ModuleDef(),
        parametermappings=list(mappings) if mappings is not None else [],
    )


def test_debug_mode_logs_the_module_context_tree(caplog: pytest.LogCaptureFixture) -> None:
    bp = _base_picture(
        variables=[Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="x")],
        code=[_assign("Tag", "assigned")],
    )

    with caplog.at_level(logging.DEBUG, logger="SattLint"):
        engine = _engine(bp, debug=True)

    messages = [record.getMessage() for record in caplog.records]
    assert any("building module context tree" in message and "root=Root" in message for message in messages)
    assert any("context tree built; 1 contexts, 1 executable, 0 instantiated types" in message for message in messages)
    assert engine.infer("Tag", module_path=("Root",)).texts == ("assigned",)


def test_an_unknown_module_path_infers_nothing_while_the_known_one_infers() -> None:
    bp = _base_picture(variables=[Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="start")])
    engine = _engine(bp)

    missing = engine.infer("Tag", module_path=("Root", "Absent"))
    known = engine.infer("Tag", module_path=("Root",))

    assert missing == StringInferenceResult()
    assert known.texts == ("start",)


def test_an_undeclared_reference_differs_from_a_declared_unwritten_one() -> None:
    bp = _base_picture(variables=[Variable(name="Tag", datatype=ScalarDatatype.STRING)])
    engine = _engine(bp)

    undeclared = engine.infer("Absent", module_path=("Root",))
    unwritten = engine.infer("Tag", module_path=("Root",))

    assert undeclared == StringInferenceResult()
    assert unwritten.texts == ()
    assert unwritten.unknown_text is True
    assert unwritten.max_length == 40


def test_two_writers_of_one_string_slot_merge_inside_a_single_pass() -> None:
    child = _child(
        parameters=[Variable(name="Tag", datatype=ScalarDatatype.STRING)],
        code=[_assign("Tag", "child")],
        mappings=[_param_mapping("Tag", source="Tag")],
    )
    bp = _base_picture(
        variables=[Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="initial")],
        code=[_assign("Tag", "root")],
        submodules=[child],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.texts == ("child", "root")
    assert result.unknown_text is False


def test_two_writers_of_one_integer_slot_merge_before_it_drives_the_cursor() -> None:
    children = [
        _child(
            name="First",
            parameters=[Variable(name="Count", datatype=ScalarDatatype.INTEGER)],
            code=[_assign("Count", 1)],
            mappings=[_param_mapping("Count", source="Count")],
        ),
        _child(
            name="Second",
            parameters=[Variable(name="Count", datatype=ScalarDatatype.INTEGER)],
            code=[_assign("Count", 2)],
            mappings=[_param_mapping("Count", source="Count")],
        ),
    ]
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="abcdefghij"),
            Variable(name="Count", datatype=ScalarDatatype.INTEGER, init_value=0),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        code=[
            _assign("Tag", "root"),
            _call("SetStringPos", _varref("Tag"), _varref("Count"), _varref("Status")),
        ],
        submodules=children,
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.texts == ("root",)
    assert result.cursor_positions == (1, 2)


def test_a_cursor_that_keeps_moving_ends_at_the_fixed_point_pass_cap() -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="abcdefghij"),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        code=[
            _call(
                "SetStringPos",
                _varref("Tag"),
                BinOp(left=FuncCall(name="GetStringPos", args=(_varref("Tag"),)), op="+", right=1),
                _varref("Status"),
            )
        ],
    )
    passes = 0

    def _progress(message: str) -> None:
        nonlocal passes
        if message.startswith("resolving string values"):
            passes += 1

    engine = ExactStringInferenceEngine(bp, capacities=STANDARD_STRING_CAPACITIES, progress_callback=_progress)
    result = engine.infer("Tag", module_path=("Root",))

    assert passes == _MAX_FIXED_POINT_PASSES
    assert result.texts == ("abcdefghij",)
    assert result.cursor_positions == (11 + _MAX_FIXED_POINT_PASSES,)


def test_an_instance_of_an_unknown_type_keeps_a_scope_without_code() -> None:
    bp = _base_picture(submodules=[ModuleTypeInstance(header=_hdr("Missing"), moduletype_name="Absent")])
    engine = _engine(bp)

    result = engine.infer("Tag", module_path=("Root", "Missing"))

    assert result == StringInferenceResult()
    assert "Missing" in {context.path[-1] for context in engine.module_contexts()}


def test_an_unknown_instance_inside_a_resolved_moduletype_gets_an_empty_scope() -> None:
    typedef = ModuleTypeDef(
        name="Unit",
        localvariables=[Variable(name="Tag", datatype=ScalarDatatype.STRING)],
        submodules=[ModuleTypeInstance(header=_hdr("Missing"), moduletype_name="Absent")],
        moduledef=ModuleDef(),
    )
    bp = _base_picture(
        moduletype_defs=[typedef],
        submodules=[ModuleTypeInstance(header=_hdr("Inst"), moduletype_name="Unit")],
    )
    engine = _engine(bp)

    context = next(context for context in engine.module_contexts() if context.path == ("Root", "Inst", "Missing"))

    assert context.scope.env == {}
    assert context.scope.module_path == ["Root", "Inst", "Missing"]
    result = engine.infer("Tag", module_path=("Root", "Inst", "Missing"))
    assert result.texts == ()
    assert result.unknown_text is True


def test_local_slot_key_rejects_an_empty_reference_and_casefolds_a_field_reference() -> None:
    assert _local_slot_key(("Root", "Child"), "") is None
    assert _local_slot_key(("Root", "Child"), "Rec.Field") == StringSlotKey(
        module_path=(identifier_key("Root"), identifier_key("Child")),
        variable_name=identifier_key("Rec"),
        field_path=identifier_key("Field"),
    )


def test_resolve_typedef_for_instance_returns_none_when_no_definition_matches() -> None:
    bp = _base_picture()
    engine = _engine(bp)

    assert engine._context_builder.resolve_moduletype("Absent") is None


def test_resolve_typedef_for_instance_follows_the_parser_ordered_selection() -> None:
    first = ModuleTypeDef(name="Dup", moduledef=ModuleDef(), origin_file="a.s", origin_lib="LibA")
    second = ModuleTypeDef(name="Dup", moduledef=ModuleDef(), origin_file="b.s", origin_lib="LibB")
    bp = _base_picture(moduletype_defs=[first, second])
    engine = _engine(bp)

    resolved = engine._context_builder.resolve_moduletype("Dup")

    assert resolved is second


def test_a_unique_definition_is_selected_for_an_instance() -> None:
    only = ModuleTypeDef(
        name="Unit",
        localvariables=[Variable(name="Tag", datatype=ScalarDatatype.STRING)],
        moduledef=ModuleDef(),
    )
    bp = _base_picture(moduletype_defs=[only])
    engine = _engine(bp)

    assert engine._context_builder.resolve_moduletype("Unit") is only


def test_debug_mode_logs_moduletype_expansion(caplog: pytest.LogCaptureFixture) -> None:
    typedef = ModuleTypeDef(
        name="Unit",
        localvariables=[Variable(name="Tag", datatype=ScalarDatatype.STRING)],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(equationblocks=[_equation([_assign("Tag", "from-type")])]),
    )
    bp = _base_picture(
        moduletype_defs=[typedef],
        submodules=[ModuleTypeInstance(header=_hdr("Inst"), moduletype_name="Unit")],
    )

    with caplog.at_level(logging.DEBUG, logger="SattLint"):
        engine = _engine(bp, debug=True)

    messages = [record.getMessage() for record in caplog.records]
    assert any("expanding moduletype=Unit into Root.Inst (depth=1)" in message for message in messages)
    assert engine.infer("Tag", module_path=("Root", "Inst")).texts == ("from-type",)


def test_recursive_moduletype_instantiation_stops_at_the_depth_limit(caplog: pytest.LogCaptureFixture) -> None:
    node = ModuleTypeDef(
        name="Node",
        localvariables=[Variable(name="Tag", datatype=ScalarDatatype.STRING)],
        moduledef=ModuleDef(),
        submodules=[ModuleTypeInstance(header=_hdr("Child"), moduletype_name="Node")],
    )
    bp = _base_picture(
        moduletype_defs=[node],
        submodules=[ModuleTypeInstance(header=_hdr("Top"), moduletype_name="Node")],
    )

    with caplog.at_level(logging.WARNING, logger="SattLint"):
        engine = _engine(bp)

    deepest_path = max(len(context.path) for context in engine.module_contexts())
    warnings = [record for record in caplog.records if "typedef expansion deeper than" in record.getMessage()]

    # A module type root contributes the picture name plus its ``TypeDef:``
    # segment, and the guard admits one expansion level past the depth limit.
    assert deepest_path == _MAX_CONTEXT_BUILD_DEPTH + 3
    assert len(warnings) == 1
    assert f"deeper than {_MAX_CONTEXT_BUILD_DEPTH}" in warnings[0].getMessage()
    assert "possible recursive module-type instantiation" in warnings[0].getMessage()


def test_literal_mappings_bind_an_integer_before_a_later_string_binding() -> None:
    child = _child(
        parameters=[
            Variable(name="Pos", datatype=ScalarDatatype.INTEGER),
            Variable(name="Ratio", datatype=ScalarDatatype.REAL),
            Variable(name="Label", datatype=ScalarDatatype.STRING),
        ],
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="abcdefghij"),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        code=[_call("SetStringPos", _varref("Tag"), _varref("Pos"), _varref("Status"))],
        mappings=[
            _param_mapping("Pos", source_literal=4),
            _param_mapping("Ratio", source_literal=1.5),
            _param_mapping("Label", source_literal="child-label"),
        ],
    )
    bp = _base_picture(submodules=[child])
    engine = _engine(bp)

    tag = engine.infer("Tag", module_path=("Root", "Child"))
    label = engine.infer("Label", module_path=("Root", "Child"))
    ratio = engine.infer("Ratio", module_path=("Root", "Child"))

    assert tag.cursor_positions == (4,)
    assert label.texts == ("child-label",)
    assert label.max_length == 40
    assert ratio.texts == ()
    assert ratio.max_length is None


@pytest.mark.parametrize("container", [list, tuple], ids=["list", "tuple"])
def test_a_nested_statement_list_runs_its_statements(
    container: type[list[CodeItem]] | type[tuple[CodeItem, ...]],
) -> None:
    bp = _base_picture(variables=[Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="start")])
    engine = _engine(bp)
    slot = resolve_string_slot(engine._root_context.scope, "Tag")
    assert slot is not None
    state = engine._initial_state.clone()

    updated = engine._execute_statement(
        container([_call("ClearString", _varref("Tag"))]),
        state,
        engine._root_context.scope,
    )

    assert updated.string_values[slot.key].texts == ("",)
    assert state.string_values[slot.key].texts == ("start",)


def test_an_if_with_an_else_merges_both_branch_values() -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="start"),
            Variable(name="Cond", datatype=ScalarDatatype.BOOLEAN),
        ],
        code=[
            IfStmt(
                branches=((_varref("Cond"), (_assign("Tag", "branch"),)),),
                else_block=(_assign("Tag", "else"),),
            )
        ],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.texts == ("branch", "else")


def test_two_if_branches_merge_their_values_without_an_else() -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="start"),
            Variable(name="First", datatype=ScalarDatatype.BOOLEAN),
            Variable(name="Second", datatype=ScalarDatatype.BOOLEAN),
        ],
        code=[
            IfStmt(
                branches=(
                    (_varref("First"), (_assign("Tag", "one"),)),
                    (_varref("Second"), (_assign("Tag", "two"),)),
                ),
                else_block=None,
            )
        ],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.texts == ("one", "two")


def test_an_if_without_branches_leaves_the_value_unchanged() -> None:
    bp = _base_picture(
        variables=[Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="start")],
        code=[IfStmt(branches=(), else_block=None)],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.texts == ("start",)


def test_an_assignment_without_a_reference_leaves_the_state_alone() -> None:
    bp = _base_picture(
        variables=[Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="keep")],
        code=[Assignment(target=_varref(""), value="ignored")],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.texts == ("keep",)


def test_an_assignment_to_an_undeclared_reference_writes_nothing() -> None:
    bp = _base_picture(
        variables=[Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="keep")],
        code=[_assign("Absent", "ignored")],
    )
    engine = _engine(bp)

    assert engine.infer("Tag", module_path=("Root",)).texts == ("keep",)
    assert engine.infer("Absent", module_path=("Root",)) == StringInferenceResult()


def test_an_assignment_from_an_empty_conditional_writes_no_value() -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="abcdefghij"),
            Variable(name="Count", datatype=ScalarDatatype.INTEGER, init_value=3),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        code=[
            Assignment(target=_varref("Count"), value=TernaryOp(branches=(), else_expr=None)),
            _call("SetStringPos", _varref("Tag"), _varref("Count"), _varref("Status")),
        ],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.texts == ("abcdefghij",)
    assert result.cursor_positions == (3,)


def test_an_unknown_procedure_leaves_the_string_unchanged() -> None:
    bp = _base_picture(
        variables=[Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="keep")],
        code=[_call("SomeProcedure", _varref("Tag"))],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.texts == ("keep",)


_UNRESOLVED_TARGET_CALLS: tuple[tuple[str, tuple[SLExpression, ...]], ...] = (
    ("ClearString", (_varref("Absent"),)),
    ("SetStringPos", (_varref("Absent"), 2, _varref("Status"))),
    ("CutString", (_varref("Absent"), 2, _varref("Status"))),
    ("CutString", (_varref("Tag"),)),
    ("CopyString", (_varref("Source"), _varref("Absent"), _varref("Status"))),
    ("Concatenate", (_varref("Source"), _varref("Source"))),
    ("Concatenate", (_varref("Source"), _varref("Source"), _varref("Absent"), _varref("Status"))),
    ("InsertString", (_varref("Absent"), _varref("Source"), 2, _varref("Status"))),
    ("PutBlanks", (_varref("Absent"), 2, _varref("Status"))),
    ("ExtractString", (_varref("Tag"), _varref("Source"))),
    ("ExtractString", (_varref("Absent"), _varref("Source"), 2, _varref("Status"))),
    ("NationalUpperCase", (_varref("Source"),)),
    ("NationalUpperCase", (_varref("Source"), _varref("Absent"), _varref("Status"))),
)

_UNRESOLVED_TARGET_CALL_IDS = (
    "clearstring-unresolved-target",
    "setstringpos-unresolved-target",
    "cutstring-unresolved-target",
    "cutstring-too-few-args",
    "copystring-unresolved-target",
    "concatenate-too-few-args",
    "concatenate-unresolved-target",
    "insertstring-unresolved-target",
    "putblanks-unresolved-target",
    "extractstring-too-few-args",
    "extractstring-unresolved-target",
    "nationaluppercase-too-few-args",
    "nationaluppercase-unresolved-target",
)


@pytest.mark.parametrize(("call_name", "arguments"), _UNRESOLVED_TARGET_CALLS, ids=_UNRESOLVED_TARGET_CALL_IDS)
def test_a_builtin_with_an_unresolved_target_or_too_few_arguments_writes_nothing(
    call_name: str,
    arguments: tuple[SLExpression, ...],
) -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="keep-tag"),
            Variable(name="Source", datatype=ScalarDatatype.STRING, init_value="source"),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        code=[_call(call_name, *arguments)],
    )
    engine = _engine(bp)

    assert engine.infer("Tag", module_path=("Root",)).texts == ("keep-tag",)
    assert engine.infer("Source", module_path=("Root",)).texts == ("source",)
    assert engine.infer("Absent", module_path=("Root",)) == StringInferenceResult()


def test_nationallowercase_transforms_the_destination() -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Source", datatype=ScalarDatatype.STRING, init_value="ABZ"),
            Variable(name="Dest", datatype=ScalarDatatype.STRING),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        code=[_call("NationalLowerCase", _varref("Source"), _varref("Dest"), 1, _varref("Status"))],
    )

    result = _engine(bp).infer("Dest", module_path=("Root",))

    assert result.texts == ("abz",)
    assert result.cursor_positions == (4,)
    assert result.max_length == 40


@pytest.mark.parametrize("reference", ["", "Absent"], ids=["empty-reference", "undeclared-reference"])
def test_an_unresolvable_reference_assignment_yields_an_unknown_value(reference: str) -> None:
    bp = _base_picture(
        variables=[Variable(name="Tag", datatype=ScalarDatatype.STRING)],
        code=[_assign("Tag", _varref(reference))],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.texts == ()
    assert result.unknown_text is True
    assert result.max_length is None


@pytest.mark.parametrize(
    ("else_expression", "expected_texts"),
    [pytest.param(None, ("one",), id="branches-only"), pytest.param("two", ("one", "two"), id="with-else")],
)
def test_a_string_conditional_merges_its_branch_values(
    else_expression: SLExpression | None,
    expected_texts: tuple[str, ...],
) -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING),
            Variable(name="Cond", datatype=ScalarDatatype.BOOLEAN),
        ],
        code=[
            Assignment(
                target=_varref("Tag"),
                value=TernaryOp(branches=((_varref("Cond"), "one"),), else_expr=else_expression),
            )
        ],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.texts == expected_texts


@pytest.mark.parametrize(
    ("position_expression", "expected_cursor", "expected_unknown_cursor"),
    [
        pytest.param(2, (2,), False, id="integer-position"),
        pytest.param(True, (11,), False, id="boolean-position"),
        pytest.param(_varref(""), (11,), True, id="empty-reference"),
        pytest.param(_varref("Absent"), (11,), True, id="undeclared-reference"),
    ],
)
def test_a_position_expression_reports_whether_the_cursor_is_known(
    position_expression: SLExpression,
    expected_cursor: tuple[int, ...],
    expected_unknown_cursor: bool,
) -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="abcdefghij"),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        code=[_call("SetStringPos", _varref("Tag"), position_expression, _varref("Status"))],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.cursor_positions == expected_cursor
    assert result.unknown_cursor is expected_unknown_cursor


@pytest.mark.parametrize(
    ("position_expression", "expected_cursor", "expected_unknown_cursor"),
    [
        pytest.param(FuncCall(name="UnknownProcedure", args=()), (11,), True, id="unhandled-call"),
        pytest.param(
            FuncCall(name="MaxStringLength", args=(_varref("Absent"),)),
            (11,),
            True,
            id="maxstringlength-unknown-source",
        ),
        pytest.param(FuncCall(name="MaxStringLength", args=(_varref("Tag"),)), (40,), False, id="declared-capacity"),
    ],
)
def test_an_unhandled_int_expression_is_unknown_instead_of_a_cursor_value(
    position_expression: SLExpression,
    expected_cursor: tuple[int, ...],
    expected_unknown_cursor: bool,
) -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="abcdefghij"),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        code=[_call("SetStringPos", _varref("Tag"), position_expression, _varref("Status"))],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.cursor_positions == expected_cursor
    assert result.unknown_cursor is expected_unknown_cursor


@pytest.mark.parametrize(
    ("operand", "expected_cursor", "expected_unknown_cursor"),
    [
        pytest.param(UnaryOp(op="-", operand=3), (11,), False, id="negated-invalid-position"),
        pytest.param(UnaryOp(op="+", operand=3), (3,), False, id="positive-position"),
    ],
)
def test_a_unary_int_expression_is_applied_to_the_cursor(
    operand: SLExpression,
    expected_cursor: tuple[int, ...],
    expected_unknown_cursor: bool,
) -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="abcdefghij"),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        code=[_call("SetStringPos", _varref("Tag"), operand, _varref("Status"))],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.cursor_positions == expected_cursor
    assert result.unknown_cursor is expected_unknown_cursor


@pytest.mark.parametrize(
    ("else_expression", "expected_cursor"),
    [
        pytest.param(None, (2,), id="branches-only"),
        pytest.param(4, (2, 4), id="with-else"),
    ],
)
def test_an_int_conditional_merges_its_branch_positions(
    else_expression: SLExpression | None,
    expected_cursor: tuple[int, ...],
) -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="abcdefghij"),
            Variable(name="Cond", datatype=ScalarDatatype.BOOLEAN),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        code=[
            _call(
                "SetStringPos",
                _varref("Tag"),
                TernaryOp(branches=((_varref("Cond"), 2),), else_expr=else_expression),
                _varref("Status"),
            )
        ],
    )

    result = _engine(bp).infer("Tag", module_path=("Root",))

    assert result.cursor_positions == expected_cursor


def test_stabilizing_keeps_a_value_that_has_no_previous_entry() -> None:
    string_key = StringSlotKey(module_path=("root",), variable_name="tag")
    int_key = StringSlotKey(module_path=("root",), variable_name="count")
    current = _AbstractState(
        string_values={
            string_key: StringInferenceResult(
                candidates=(StringCandidate(text="value"),),
                cursor_positions=(6,),
                max_length=15,
                unknown_text=True,
            )
        },
        int_values={int_key: _IntResult((3,), False)},
    )

    folded = _stabilize_unknown_flags(_AbstractState(), current)

    assert folded.string_values[string_key] == current.string_values[string_key]
    assert folded.int_values[int_key] == _IntResult((3,), False)


def test_field_aware_mappings_skip_mappings_that_cannot_alias_a_parameter() -> None:
    root_tag = Variable(name="RootTag", datatype=ScalarDatatype.STRING)
    tag = Variable(name="Tag", datatype=ScalarDatatype.STRING)
    child = _child(
        parameters=[tag],
        mappings=[
            _param_mapping("", source="RootTag"),
            _param_mapping("Tag", source="RootTag", is_source_global=True),
            _param_mapping("Other", source="RootTag"),
            _param_mapping("Tag", source="Absent"),
        ],
    )
    bp = _base_picture(variables=[root_tag], submodules=[child])
    engine = _engine(bp)
    context = next(context for context in engine.module_contexts() if context.path[-1] == "Child")

    assert context.scope.param_mappings == {}

    accepted_child = _child(parameters=[tag], mappings=[_param_mapping("Tag", source="RootTag")])
    accepted_bp = _base_picture(variables=[root_tag], submodules=[accepted_child])
    accepted_engine = _engine(accepted_bp)
    accepted_context = next(context for context in accepted_engine.module_contexts() if context.path[-1] == "Child")
    accepted = accepted_context.scope.param_mappings

    assert accepted["TAG"][0] is root_tag
    assert accepted["TAG"][1] == ""
    assert accepted["TAG"][2] == ["Root"]
    assert accepted["TAG"][3] == ["Root<BP>"]


@pytest.mark.parametrize(
    ("is_source_global", "expected_texts"),
    [
        pytest.param(False, ("child",), id="aliasing-mapping"),
        pytest.param(True, ("child",), id="global-source-mapping"),
    ],
)
def test_a_mapped_child_parameter_writes_through_to_its_source_variable(
    is_source_global: bool,
    expected_texts: tuple[str, ...],
) -> None:
    child = _child(
        parameters=[Variable(name="Tag", datatype=ScalarDatatype.STRING)],
        code=[_assign("Tag", "child")],
        mappings=[_param_mapping("Tag", source="RootTag", is_source_global=is_source_global)],
    )
    bp = _base_picture(
        variables=[Variable(name="RootTag", datatype=ScalarDatatype.STRING, init_value="root")],
        submodules=[child],
    )

    result = _engine(bp).infer("RootTag", module_path=("Root",))

    assert result.texts == expected_texts

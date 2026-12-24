# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

"""Focused behavior tests for the same-cycle variable-reference walker."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

from sattlint.analyzers import same_cycle_walk as walk_module
from sattlint.analyzers.same_cycle import analyze_same_cycle
from sattlint.analyzers.shared._array_builtins import ArrayBuiltinSpec
from sattlint.parser_api import (
    Assignment,
    BasePicture,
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
    ModuleCode,
    ModuleHeader,
    NotOp,
    RecordGraph,
    ScalarDatatype,
    Sequence,
    SFCBodyItem,
    SFCCodeBlocks,
    SFCParallel,
    SFCStep,
    TernaryOp,
    UnaryOp,
    Variable,
    VarRef,
    VarTail,
)
from sattlint.resolution import AccessKind, ScopeContext
from sattlint.utils.casefolding import identifier_key


def _hdr(name: str = "Root") -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _var(name: str, datatype: ScalarDatatype | str = ScalarDatatype.INTEGER) -> Variable:
    return Variable(name=name, datatype=datatype)


class _StubContext:
    def __init__(
        self,
        variables: tuple[Variable, ...] = (),
        *,
        parent_context: object | None = None,
        moduleparameter_keys: frozenset[str] = frozenset(),
        current_library: str | None = None,
    ) -> None:
        self._variables = {identifier_key(variable.name): variable for variable in variables}
        self.env = dict(self._variables)
        self.parent_context = parent_context
        self.moduleparameter_keys = moduleparameter_keys
        self.current_library = current_library

    def resolve_variable(self, full_name: str) -> tuple[Variable | None, str, list[str], list[str]]:
        base, _separator, field = full_name.partition(".")
        variable = self._variables.get(identifier_key(base))
        return variable, field, ["Root"], ["Root"]


class _RecordingHost:
    def __init__(self, record_graph: RecordGraph | None = None) -> None:
        self.record_graph = record_graph if record_graph is not None else RecordGraph.from_datatypes(())
        self.refs: list[tuple[str, AccessKind, str | None]] = []
        self.basenames: list[str | None] = []

    def _mark_ref_access(
        self,
        full_ref: str,
        context: ScopeContext,
        path: list[str],
        kind: AccessKind,
        *,
        is_ui_read: bool = False,
        state_access: str | None = None,
    ) -> None:
        del context, path, is_ui_read
        self.refs.append((full_ref, kind, state_access))

    def _mark_var_by_basename(
        self,
        base_name: str | None,
        env: dict[str, Variable],
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        del env, path, is_ui_read
        self.basenames.append(base_name)


def _record_types() -> list[DataType]:
    return [
        DataType(
            name="RecType",
            description=None,
            datecode=None,
            var_list=[
                Variable(name="A", datatype=ScalarDatatype.INTEGER),
                Variable(name="B", datatype=ScalarDatatype.REAL),
            ],
        ),
        DataType(
            name="OuterType",
            description=None,
            datecode=None,
            var_list=[
                Variable(name="Nested", datatype="RecType"),
                Variable(name="Tail", datatype=ScalarDatatype.BOOLEAN),
            ],
        ),
    ]


def _record_graph() -> RecordGraph:
    return RecordGraph.from_datatypes(_record_types())


def _walk(host: _RecordingHost, obj: object, context: _StubContext) -> None:
    walk_module.walk_stmt_or_expr(host, obj, cast(ScopeContext, context), ["Root"])


def test_walker_handles_null_tails_and_output_tails() -> None:
    host = _RecordingHost()
    context = _StubContext((_var("Known"),))

    _walk(host, None, context)
    _walk(host, LitStringTail(keyword="LitString", text="Ignored"), context)
    _walk(host, VarTail(direction="in", value=LitStringTail(keyword="LitString", text="Ignored")), context)
    _walk(host, VarTail(direction="in", value=7), context)
    _walk(host, VarTail(direction="out", value="OutVar"), context)
    _walk(host, VarTail(direction="in", value="Known"), context)
    _walk(host, VarTail(direction="in", value="Unknown.Leaf"), context)

    assert host.refs == [
        ("OutVar", AccessKind.WRITE, None),
        ("Known", AccessKind.READ, None),
    ]
    assert host.basenames == ["Unknown"]


def test_walker_visits_all_expression_forms() -> None:
    host = _RecordingHost()
    context = _StubContext((_var("A"), _var("B"), _var("C")))

    for expression in (
        BoolOp(op="AND", operands=(VarRef("A"), VarRef("B"))),
        BoolOp(op="AND", operands=()),
        NotOp(operand=VarRef("C")),
        Compare(left=VarRef("A"), op="<", right=IntLiteral(1)),
        BinOp(left=VarRef("B"), op="+", right=FloatLiteral(1.0)),
        UnaryOp(op="-", operand=VarRef("C")),
        TernaryOp(branches=((VarRef("A"), VarRef("B")),), else_expr=VarRef("C")),
        TernaryOp(branches=(), else_expr=None),
        VarRef(name="A", state="old"),
        VarRef(name=""),
        [VarRef("A"), (VarRef("B"),)],
        FuncCall(name="UnknownProcedure", args=(VarRef("C"),)),
        IntLiteral(1),
        FloatLiteral(1.0),
        "ignored",
    ):
        _walk(host, expression, context)

    assert host.refs == [
        ("A", AccessKind.READ, None),
        ("B", AccessKind.READ, None),
        ("C", AccessKind.READ, None),
        ("A", AccessKind.READ, None),
        ("B", AccessKind.READ, None),
        ("C", AccessKind.READ, None),
        ("A", AccessKind.READ, None),
        ("B", AccessKind.READ, None),
        ("C", AccessKind.READ, None),
        ("A", AccessKind.READ, "old"),
        ("A", AccessKind.READ, None),
        ("B", AccessKind.READ, None),
        ("C", AccessKind.READ, None),
    ]


def test_walker_visits_assignment_self_assignment_if_and_else_branches() -> None:
    host = _RecordingHost()
    parent = object()
    context = _StubContext(
        (_var("Param"), _var("Other"), _var("Out"), _var("In")),
        parent_context=parent,
        moduleparameter_keys=frozenset({identifier_key("Param")}),
    )

    walk_module.walk_stmt_or_expr(
        host,
        IfStmt(
            branches=((VarRef("Predicate"), (Assignment(target=VarRef("Out"), value=VarRef("In")),)),),
            else_block=(FuncCallStmt(call=FuncCall(name="UnknownProcedure", args=(VarRef("Other"),))),),
        ),
        cast(ScopeContext, context),
        ["Root"],
    )
    _walk(host, IfStmt(branches=(), else_block=None), context)
    _walk(host, IfStmt(branches=((VarRef("Predicate"), ()),), else_block=()), context)
    _walk(host, Assignment(target=VarRef("Param"), value=VarRef("Param")), context)
    _walk(host, Assignment(target=VarRef("Param"), value=VarRef("Other")), context)
    _walk(host, Assignment(target=VarRef("Other"), value=IntLiteral(1)), context)
    _walk(host, Assignment(target=VarRef("Out"), value=IntLiteral(1)), context)
    _walk(host, Assignment(target=VarRef(""), value=VarRef("In")), context)
    _walk(host, FuncCallStmt(call=FuncCall(name="UnknownProcedure", args=(VarRef("In"),))), context)
    _walk(host, FuncCall(name="UnknownProcedure", args=(VarRef("In"),)), context)

    no_param_context = _StubContext((_var("Param"), _var("Other"), _var("Out")), parent_context=parent)
    _walk(host, Assignment(target=VarRef("Param"), value=VarRef("Other")), no_param_context)

    assert host.refs == [
        ("Predicate", AccessKind.READ, None),
        ("Out", AccessKind.WRITE, None),
        ("In", AccessKind.READ, None),
        ("Other", AccessKind.READ, None),
        ("Predicate", AccessKind.READ, None),
        ("Param", AccessKind.READ, None),
        ("Param", AccessKind.WRITE, None),
        ("Other", AccessKind.READ, None),
        ("Other", AccessKind.WRITE, None),
        ("Out", AccessKind.WRITE, None),
        ("In", AccessKind.READ, None),
        ("In", AccessKind.READ, None),
        ("In", AccessKind.READ, None),
        ("Param", AccessKind.WRITE, None),
        ("Other", AccessKind.READ, None),
    ]


def test_walker_function_call_forms_status_extra_arguments_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _RecordingHost()
    context = _StubContext((_var("Src"), _var("Dst"), _var("Status"), _var("Extra"), _var("Missing")))
    path = ["Root"]
    scope_context = cast(ScopeContext, context)

    walk_module._handle_function_call(host, None, (VarRef("Src"),), scope_context, path)
    walk_module._handle_function_call(host, "", (), scope_context, path)
    walk_module._handle_function_call(host, "UnknownProcedure", (VarRef("Src"), IntLiteral(1)), scope_context, path)
    walk_module._handle_function_call(host, "UnknownProcedure", (), scope_context, path)
    assert host.refs == [
        ("Src", AccessKind.READ, None),
        ("Src", AccessKind.READ, None),
    ]

    host.refs.clear()
    signature = SimpleNamespace(
        parameters=(
            SimpleNamespace(direction="out"),
            SimpleNamespace(direction="inout"),
            SimpleNamespace(direction="in"),
        )
    )

    def _signed_signature(name: str) -> SimpleNamespace | None:
        return signature if name == "Signed" else None

    monkeypatch.setattr(walk_module, "resolve_call_signature", _signed_signature)
    walk_module._handle_function_call(
        host,
        "Signed",
        (VarRef("Dst"), VarRef("Src"), BinOp(left=VarRef("Status"), op="+", right=IntLiteral(1)), VarRef("Extra")),
        scope_context,
        path,
    )
    walk_module._handle_function_call(host, "Signed", (), scope_context, path)
    assert host.refs == [
        ("Dst", AccessKind.WRITE, None),
        ("Src", AccessKind.READ, None),
        ("Src", AccessKind.WRITE, None),
        ("Status", AccessKind.READ, None),
        ("Extra", AccessKind.READ, None),
    ]

    for arguments, message in (
        ((), "CopyVariable: expected at least 2 arguments"),
        ((VarRef("Src"),), "CopyVariable: expected at least 2 arguments"),
        ((IntLiteral(1), VarRef("Dst")), "CopyVariable: Source must be a variable reference"),
        ((VarRef("Src"), IntLiteral(1)), "CopyVariable: Destination must be a variable reference"),
    ):
        with pytest.raises(ValueError, match=message):
            walk_module._handle_function_call(host, "CopyVariable", arguments, scope_context, path)

    for arguments, message in (
        ((), "InitVariable: expected at least 1 argument"),
        ((IntLiteral(1),), "InitVariable: Rec must be a variable reference"),
    ):
        with pytest.raises(ValueError, match=message):
            walk_module._handle_function_call(host, "InitVariable", arguments, scope_context, path)

    host.refs.clear()
    walk_module._handle_function_call(host, "CopyVariable", (VarRef("Src"), VarRef("Dst")), scope_context, path)
    assert host.refs == [
        ("Src", AccessKind.READ, None),
        ("Dst", AccessKind.WRITE, None),
    ]

    host.refs.clear()
    walk_module._handle_function_call(
        host,
        "CopyVariable",
        (VarRef("Src"), VarRef("Dst"), BinOp(left=VarRef("Status"), op="+", right=IntLiteral(1))),
        scope_context,
        path,
    )
    assert host.refs[-1] == ("Status", AccessKind.READ, None)
    assert ("Status", AccessKind.WRITE, None) not in host.refs

    host.refs.clear()
    walk_module._handle_function_call(
        host,
        "CopyVariable",
        (VarRef("Src"), VarRef("Dst"), VarRef("Status"), VarTail(direction="in", value="Extra")),
        scope_context,
        path,
    )
    assert host.refs[-2:] == [
        ("Status", AccessKind.WRITE, None),
        ("Extra", AccessKind.READ, None),
    ]

    host.refs.clear()
    walk_module._handle_function_call(
        host,
        "CopyVariable",
        (VarRef("Src"), VarRef("Dst"), VarRef("Status"), VarRef("Extra")),
        scope_context,
        path,
    )
    assert host.refs[-1] == ("Extra", AccessKind.READ, None)

    host.refs.clear()
    walk_module._handle_function_call(host, "InitVariable", (VarRef("Dst"),), scope_context, path)
    walk_module._handle_function_call(host, "InitVariable", (VarRef("Dst"), VarRef("Src")), scope_context, path)
    walk_module._handle_function_call(host, "InitVariable", (VarRef("Dst"), IntLiteral(4)), scope_context, path)
    walk_module._handle_function_call(host, "InitVariable", (VarRef("Dst"), VarRef("Missing")), scope_context, path)
    assert host.refs == [
        ("Dst", AccessKind.WRITE, None),
        ("Dst", AccessKind.WRITE, None),
        ("Src", AccessKind.READ, None),
        ("Dst", AccessKind.WRITE, None),
        ("Dst", AccessKind.WRITE, None),
        ("Missing", AccessKind.READ, None),
    ]

    host.refs.clear()
    walk_module._handle_function_call(
        host,
        "InitVariable",
        (VarRef("Dst"), VarRef("Unresolved")),
        scope_context,
        path,
    )
    assert host.refs == [
        ("Dst", AccessKind.WRITE, None),
        ("Unresolved", AccessKind.READ, None),
    ]

    host.refs.clear()
    walk_module._handle_function_call(
        host,
        "InitVariable",
        (VarRef("Dst"), VarRef("Src"), VarRef("Status")),
        scope_context,
        path,
    )
    walk_module._handle_function_call(
        host,
        "InitVariable",
        (VarRef("Dst"), VarRef("Src"), VarRef("Status"), VarTail(direction="in", value="Extra")),
        scope_context,
        path,
    )
    walk_module._handle_function_call(
        host,
        "InitVariable",
        (VarRef("Dst"), VarRef("Src"), VarRef("Status"), VarRef("Extra")),
        scope_context,
        path,
    )
    assert host.refs[-3:] == [
        ("Src", AccessKind.READ, None),
        ("Status", AccessKind.WRITE, None),
        ("Extra", AccessKind.READ, None),
    ]


def test_walker_dynamic_array_builtins_cover_argument_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host = _RecordingHost()
    context = _StubContext((_var("Arr"), _var("Elem"), _var("Seed"), _var("Status")))
    path = ["Root"]
    scope_context = cast(ScopeContext, context)

    walk_module._handle_function_call(
        host,
        "CreateArray",
        (VarRef("Arr"), IntLiteral(8), IntLiteral(2), VarRef("Elem"), VarRef("Status")),
        scope_context,
        path,
    )
    assert host.refs == [
        ("Arr", AccessKind.WRITE, None),
        ("Elem", AccessKind.READ, None),
        ("Status", AccessKind.WRITE, None),
    ]

    host.refs.clear()
    walk_module._handle_function_call(
        host,
        "GetArray",
        (VarRef("Arr"), IntLiteral(1), VarRef("Elem"), VarRef("Status")),
        scope_context,
        path,
    )
    assert host.refs == [
        ("Arr", AccessKind.READ, None),
        ("Elem", AccessKind.WRITE, None),
        ("Status", AccessKind.WRITE, None),
    ]

    host.refs.clear()
    walk_module._handle_function_call(
        host,
        "PutArray",
        (VarRef("Arr"), IntLiteral(2), VarRef("Seed"), VarRef("Status")),
        scope_context,
        path,
    )
    assert host.refs == [
        ("Arr", AccessKind.READ, None),
        ("Arr", AccessKind.WRITE, None),
        ("Seed", AccessKind.READ, None),
        ("Status", AccessKind.WRITE, None),
    ]

    host.refs.clear()
    walk_module._handle_function_call(
        host,
        "CreateArray",
        (IntLiteral(0), IntLiteral(8), IntLiteral(2), IntLiteral(1), IntLiteral(5)),
        scope_context,
        path,
    )
    walk_module._handle_function_call(host, "CreateArray", (), scope_context, path)
    assert host.refs == []

    host.refs.clear()
    walk_module._handle_function_call(
        host,
        "CreateArray",
        (
            VarRef("Arr"),
            IntLiteral(8),
            IntLiteral(2),
            VarRef("Elem"),
            BinOp(left=VarRef("Status"), op="+", right=IntLiteral(1)),
        ),
        scope_context,
        path,
    )
    assert host.refs[-1] == ("Status", AccessKind.READ, None)

    custom_spec = ArrayBuiltinSpec(
        array_index=0,
        element_index=1,
        status_index=None,
        array_accesses=(AccessKind.WRITE,),
        element_access=AccessKind.READ,
        effect_source="array",
    )

    def _custom_array_spec(name: str) -> ArrayBuiltinSpec | None:
        return custom_spec if name == "CustomArray" else None

    monkeypatch.setattr(walk_module, "get_dynamic_array_builtin_spec", _custom_array_spec)
    host.refs.clear()
    walk_module._handle_function_call(host, "CustomArray", (VarRef("Arr"), VarRef("Elem")), scope_context, path)
    assert host.refs == [
        ("Arr", AccessKind.WRITE, None),
        ("Elem", AccessKind.READ, None),
    ]


def test_record_wide_builtin_access_expands_leaves_and_validates_references() -> None:
    host = _RecordingHost(_record_graph())
    context = _StubContext(
        (
            _var("Rec", "RecType"),
            _var("Outer", "OuterType"),
            _var("Dst", "RecType"),
            _var("Scalar"),
            _var("UnknownRec", "UnknownType"),
        )
    )
    path = ["Root"]
    scope_context = cast(ScopeContext, context)

    walk_module._handle_function_call(host, "CopyVariable", (VarRef("Rec"), VarRef("Dst")), scope_context, path)
    assert host.refs == [
        ("Rec.A", AccessKind.READ, None),
        ("Rec.B", AccessKind.READ, None),
        ("Dst.A", AccessKind.WRITE, None),
        ("Dst.B", AccessKind.WRITE, None),
    ]

    host.refs.clear()
    walk_module._handle_function_call(
        host, "CopyVariable", (VarRef("Outer.Nested"), VarRef("Dst")), scope_context, path
    )
    assert host.refs[:2] == [
        ("Outer.Nested.A", AccessKind.READ, None),
        ("Outer.Nested.B", AccessKind.READ, None),
    ]

    host.refs.clear()
    walk_module._handle_function_call(host, "CopyVariable", (VarRef("Scalar.Nope"), VarRef("Dst")), scope_context, path)
    assert ("Scalar.Nope", AccessKind.READ, None) in host.refs

    host.refs.clear()
    walk_module._handle_function_call(
        host, "CopyVariable", (VarRef("UnknownRec.Field"), VarRef("Dst")), scope_context, path
    )
    assert ("UnknownRec.Field", AccessKind.READ, None) in host.refs

    host.refs.clear()
    walk_module._handle_function_call(host, "CopyVariable", (VarRef("Rec.Missing"), VarRef("Dst")), scope_context, path)
    assert host.refs[:2] == [
        ("Rec.Missing.A", AccessKind.READ, None),
        ("Rec.Missing.B", AccessKind.READ, None),
    ]

    with pytest.raises(ValueError, match="cannot resolve variable reference 'Missing' for record-wide access"):
        walk_module._handle_function_call(host, "CopyVariable", (VarRef("Missing"), VarRef("Dst")), scope_context, path)


def _seq(nodes: list[SFCBodyItem]) -> Sequence:
    return Sequence(name="SeqMain", type="sequence", position=(0.0, 0.0), size=(1.0, 1.0), code=nodes)


def _step(name: str, statements: list[Assignment | FuncCallStmt]) -> SFCStep:
    return SFCStep(kind="step", name=name, code=SFCCodeBlocks(active=cast("list[CodeItem]", statements)))


def _parallel_picture(
    *, first: list[Assignment | FuncCallStmt], second: list[Assignment | FuncCallStmt]
) -> BasePicture:
    return BasePicture(
        header=_hdr(),
        datatype_defs=_record_types(),
        localvariables=[
            _var("Src", "RecType"),
            _var("Dst", "RecType"),
            _var("Elem", "RecType"),
            _var("Status"),
            _var("Arr"),
        ],
        modulecode=ModuleCode(
            sequences=[
                _seq(
                    cast(
                        "list[SFCBodyItem]",
                        [
                            SFCParallel(
                                branches=[
                                    [_step("Left", first)],
                                    [_step("Right", second)],
                                ]
                            )
                        ],
                    )
                )
            ],
            equationblocks=[],
        ),
    )


def _copy_call() -> FuncCallStmt:
    return FuncCallStmt(call=FuncCall(name="CopyVariable", args=(VarRef("Src"), VarRef("Dst"), VarRef("Status"))))


def test_same_cycle_copy_and_init_variable_conflicts_use_record_leaf_paths() -> None:
    copy_report = analyze_same_cycle(
        _parallel_picture(
            first=[_copy_call()],
            second=[
                Assignment(target=VarRef("Dst.A"), value=IntLiteral(1)),
                Assignment(target=VarRef("Src.A"), value=IntLiteral(2)),
            ],
        )
    )

    issues = {(issue.kind, tuple(issue.data["conflicts"])) for issue in copy_report.issues if issue.data is not None}
    assert issues == {
        ("same_cycle_parallel_read_write_hazard", ("Root.Src.A",)),
        ("sfc_parallel_write_race", ("Root.Dst.A",)),
    }

    init_report = analyze_same_cycle(
        _parallel_picture(
            first=[
                FuncCallStmt(call=FuncCall(name="InitVariable", args=(VarRef("Dst"), VarRef("Src")))),
            ],
            second=[Assignment(target=VarRef("Dst.A"), value=IntLiteral(1))],
        )
    )
    assert [(issue.kind, issue.data["conflicts"]) for issue in init_report.issues if issue.data is not None] == [
        ("sfc_parallel_write_race", ["Root.Dst.A"])
    ]


def test_same_cycle_dynamic_array_element_conflicts_use_record_leaf_paths() -> None:
    report = analyze_same_cycle(
        _parallel_picture(
            first=[
                FuncCallStmt(
                    call=FuncCall(
                        name="PutArray",
                        args=(VarRef("Arr"), IntLiteral(2), VarRef("Elem"), VarRef("Status")),
                    )
                )
            ],
            second=[Assignment(target=VarRef("Elem.A"), value=IntLiteral(1))],
        )
    )

    assert [(issue.kind, issue.data["conflicts"]) for issue in report.issues if issue.data is not None] == [
        ("same_cycle_parallel_read_write_hazard", ["Root.Elem.A"])
    ]


def test_same_cycle_rejects_an_unresolved_copy_variable_reference() -> None:
    with pytest.raises(ValueError, match="cannot resolve variable reference 'Missing' for record-wide access"):
        analyze_same_cycle(
            _parallel_picture(
                first=[FuncCallStmt(call=FuncCall(name="CopyVariable", args=(VarRef("Missing"), VarRef("Dst"))))],
                second=[Assignment(target=VarRef("Dst.A"), value=IntLiteral(1))],
            )
        )

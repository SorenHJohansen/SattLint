# pyright: reportPrivateUsage=false
"""Compiled context-independent traversal plans for variable analysis.

A plan captures the ordered reference operations, call semantics, effect-source
operations, issue operations, and control-flow nesting of one parser AST node.
It contains no scope, variable, or instance-path state, so the same plan is
replayed for every module-type instance that shares the node.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, cast

from sattlint.parser_api import (
    Assignment,
    BinOp,
    BoolOp,
    CodeItem,
    Compare,
    FloatLiteral,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    IntLiteral,
    LitStringTail,
    NotOp,
    SLExpression,
    SourceSpan,
    Tail,
    TernaryOp,
    UnaryOp,
    VarRef,
    VarTail,
)
from sattlint.resolution import AccessKind, ScopeContext, varname_base

from ._variable_effect_plan import (
    CallEffectFlowPlan,
    CallSemantics,
    EffectFlowRecorder,
    EffectKey,
    EffectSourcePlan,
    compile_call_effect_flow_plan,
    compile_effect_source_plan,
    compile_reference_effect_plan,
    prepare_call_semantics,
    record_call_effect_flow_plan,
    resolve_effect_source_plan,
)


@dataclass(frozen=True, slots=True)
class EmptyPlan:
    pass


@dataclass(frozen=True, slots=True)
class TailPlan:
    tail: Tail


@dataclass(frozen=True, slots=True)
class ReferencePlan:
    full_name: str


@dataclass(frozen=True, slots=True)
class LiteralIssuePlan:
    value: int | float
    span: SourceSpan | None


@dataclass(frozen=True, slots=True)
class StatementPlanEntry:
    statement: CodeItem | SLExpression
    plan: StmtPlan


@dataclass(frozen=True, slots=True)
class IfBranchPlan:
    condition_plan: StmtPlan
    condition_effect: EffectSourcePlan
    statements: tuple[StatementPlanEntry, ...]


@dataclass(frozen=True, slots=True)
class IfPlan:
    branches: tuple[IfBranchPlan, ...]
    else_statements: tuple[StatementPlanEntry, ...]


@dataclass(frozen=True, slots=True)
class AssignmentPlan:
    statement: Assignment
    target_name: str | None
    value_name: str | None
    target_base: str | None
    value_base: str | None
    value_plan: StmtPlan
    effect_sources: EffectSourcePlan


@dataclass(frozen=True, slots=True)
class CallPlan:
    statement: FuncCallStmt | None
    fn_name: str | None
    args: tuple[Tail, ...]
    semantics: CallSemantics
    effect_flow: CallEffectFlowPlan


@dataclass(frozen=True, slots=True)
class BoolOpPlan:
    operands: tuple[StmtPlan, ...]


@dataclass(frozen=True, slots=True)
class NotOpPlan:
    operand: StmtPlan


@dataclass(frozen=True, slots=True)
class ComparePlan:
    left: StmtPlan
    right: StmtPlan


@dataclass(frozen=True, slots=True)
class BinOpPlan:
    left: StmtPlan
    right: StmtPlan


@dataclass(frozen=True, slots=True)
class UnaryOpPlan:
    operand: StmtPlan


@dataclass(frozen=True, slots=True)
class TernaryPlan:
    branches: tuple[tuple[StmtPlan, StmtPlan], ...]
    else_expr: StmtPlan | None


@dataclass(frozen=True, slots=True)
class SequencePlan:
    items: tuple[StmtPlan, ...]


type StmtPlan = (
    EmptyPlan
    | TailPlan
    | ReferencePlan
    | LiteralIssuePlan
    | IfPlan
    | AssignmentPlan
    | CallPlan
    | BoolOpPlan
    | NotOpPlan
    | ComparePlan
    | BinOpPlan
    | UnaryOpPlan
    | TernaryPlan
    | SequencePlan
)


def _compile_if(node: IfStmt) -> IfPlan:
    branches: list[IfBranchPlan] = []
    for condition, statements in node.branches or []:
        entries = tuple(
            StatementPlanEntry(statement=statement, plan=compile_traversal_plan(statement))
            for statement in statements or []
        )
        branches.append(
            IfBranchPlan(
                condition_plan=compile_traversal_plan(condition),
                condition_effect=compile_reference_effect_plan(condition),
                statements=entries,
            )
        )
    else_entries = tuple(
        StatementPlanEntry(statement=statement, plan=compile_traversal_plan(statement))
        for statement in node.else_block or []
    )
    return IfPlan(branches=tuple(branches), else_statements=else_entries)


def _compile_assignment(node: Assignment) -> AssignmentPlan:
    target_name = node.target.name or None
    value_name = node.value.name or None if isinstance(node.value, VarRef) else None
    target_base = varname_base(node.target)
    value_base = varname_base(value_name) if value_name is not None else None
    return AssignmentPlan(
        statement=node,
        target_name=target_name,
        value_name=value_name,
        target_base=target_base,
        value_base=value_base,
        value_plan=compile_traversal_plan(node.value),
        effect_sources=compile_effect_source_plan(node.value),
    )


def _compile_call(
    node: FuncCall,
    *,
    statement: FuncCallStmt | None,
) -> CallPlan:
    args = tuple(node.args)
    semantics = prepare_call_semantics(node.name)
    return CallPlan(
        statement=statement,
        fn_name=node.name,
        args=args,
        semantics=semantics,
        effect_flow=compile_call_effect_flow_plan(node.name, args, semantics),
    )


def compile_traversal_plan(node: object) -> StmtPlan:
    if node is None:
        return EmptyPlan()
    if isinstance(node, VarTail | LitStringTail):
        return TailPlan(tail=node)
    if isinstance(node, IfStmt):
        return _compile_if(node)
    if isinstance(node, Assignment):
        return _compile_assignment(node)
    if isinstance(node, FuncCallStmt):
        return _compile_call(node.call, statement=node)
    if isinstance(node, VarRef):
        return ReferencePlan(full_name=node.name) if node.name else EmptyPlan()
    if isinstance(node, BoolOp):
        return BoolOpPlan(operands=tuple(compile_traversal_plan(sub) for sub in node.operands or ()))
    if isinstance(node, NotOp):
        return NotOpPlan(operand=compile_traversal_plan(node.operand))
    if isinstance(node, Compare):
        return ComparePlan(
            left=compile_traversal_plan(node.left),
            right=compile_traversal_plan(node.right),
        )
    if isinstance(node, BinOp):
        return BinOpPlan(
            left=compile_traversal_plan(node.left),
            right=compile_traversal_plan(node.right),
        )
    if isinstance(node, UnaryOp):
        return UnaryOpPlan(operand=compile_traversal_plan(node.operand))
    if isinstance(node, TernaryOp):
        branches = tuple(
            (compile_traversal_plan(condition), compile_traversal_plan(then_expr))
            for condition, then_expr in node.branches or []
        )
        else_expr = compile_traversal_plan(node.else_expr) if node.else_expr is not None else None
        return TernaryPlan(branches=branches, else_expr=else_expr)
    if isinstance(node, FuncCall):
        return _compile_call(node, statement=None)
    if isinstance(node, IntLiteral | FloatLiteral):
        value: int | float = int(node) if isinstance(node, IntLiteral) else float(node)
        span = node.span if isinstance(node.span, SourceSpan) else None
        return LiteralIssuePlan(value=value, span=span)
    if isinstance(node, list | tuple):
        return SequencePlan(
            items=tuple(compile_traversal_plan(item) for item in cast(list[object] | tuple[object, ...], node))
        )
    return EmptyPlan()


class TraversalPlanHost(Protocol):
    def _walk_tail(
        self,
        tail: Tail | None,
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None: ...

    def _set_current_statement(self, obj: CodeItem | SLExpression | None) -> None: ...

    def _mark_ref_access(
        self,
        full_ref: str,
        context: ScopeContext,
        path: list[str],
        kind: AccessKind,
        *,
        is_ui_read: bool = False,
    ) -> None: ...

    def _handle_function_call(
        self,
        fn_name: str | None,
        args: tuple[Tail, ...] | list[Tail],
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
        semantics: CallSemantics | None = None,
        effect_flow_plan: CallEffectFlowPlan | None = None,
    ) -> None: ...

    def _add_magic_number_issue(self, path: list[str], value: int | float, span: SourceSpan | None) -> None: ...

    @property
    def effect_flow_tracker(self) -> EffectFlowRecorder: ...


def _replay_statement_entries(
    host: TraversalPlanHost,
    entries: tuple[StatementPlanEntry, ...],
    context: ScopeContext,
    path: list[str],
    *,
    is_ui_read: bool,
) -> None:
    for entry in entries:
        host._set_current_statement(entry.statement)
        replay_traversal_plan(host, entry.plan, context, path, is_ui_read=is_ui_read)


def _replay_if(
    host: TraversalPlanHost,
    plan: IfPlan,
    context: ScopeContext,
    path: list[str],
    *,
    is_ui_read: bool,
) -> None:
    tracker = host.effect_flow_tracker
    condition_sources: set[EffectKey] = set()
    for branch in plan.branches:
        replay_traversal_plan(host, branch.condition_plan, context, path, is_ui_read=is_ui_read)
        if tracker.enabled:
            condition_sources.update(resolve_effect_source_plan(branch.condition_effect, tracker, context))
        with tracker.conditional_effect_sources(condition_sources):
            _replay_statement_entries(host, branch.statements, context, path, is_ui_read=is_ui_read)
    with tracker.conditional_effect_sources(condition_sources):
        _replay_statement_entries(host, plan.else_statements, context, path, is_ui_read=is_ui_read)


def _replay_assignment(
    host: TraversalPlanHost,
    plan: AssignmentPlan,
    context: ScopeContext,
    path: list[str],
    *,
    is_ui_read: bool,
) -> None:
    host._set_current_statement(plan.statement)
    if plan.target_name is not None:
        target_base = plan.target_base
        value_base = plan.value_base
        is_param_self_assignment = (
            context.parent_context is not None
            and bool(context.moduleparameter_keys)
            and target_base is not None
            and target_base in context.moduleparameter_keys
            and value_base is not None
            and value_base == target_base
        )
        if not is_param_self_assignment:
            host._mark_ref_access(plan.target_name, context, path, _WRITE_KIND, is_ui_read=is_ui_read)
        tracker = host.effect_flow_tracker
        if tracker.enabled:
            target_key = tracker.resolve_effect_key(plan.target_name, context)
            for source_key in resolve_effect_source_plan(plan.effect_sources, tracker, context):
                tracker.record_effect_flow(source_key, target_key)
    replay_traversal_plan(host, plan.value_plan, context, path, is_ui_read=is_ui_read)


def replay_traversal_plan(
    host: TraversalPlanHost,
    plan: StmtPlan,
    context: ScopeContext,
    path: list[str],
    *,
    is_ui_read: bool = False,
) -> None:
    if isinstance(plan, EmptyPlan):
        return
    if isinstance(plan, TailPlan):
        host._walk_tail(plan.tail, context, path, is_ui_read=is_ui_read)
        return
    if isinstance(plan, ReferencePlan):
        host._mark_ref_access(plan.full_name, context, path, _READ_KIND, is_ui_read=is_ui_read)
        return
    if isinstance(plan, LiteralIssuePlan):
        host._add_magic_number_issue(path, plan.value, plan.span)
        return
    if isinstance(plan, IfPlan):
        _replay_if(host, plan, context, path, is_ui_read=is_ui_read)
        return
    if isinstance(plan, AssignmentPlan):
        _replay_assignment(host, plan, context, path, is_ui_read=is_ui_read)
        return
    if isinstance(plan, CallPlan):
        if plan.statement is not None:
            host._set_current_statement(plan.statement)
        host._handle_function_call(
            plan.fn_name,
            plan.args,
            context,
            path,
            is_ui_read=is_ui_read,
            semantics=plan.semantics,
            effect_flow_plan=plan.effect_flow,
        )
        return
    if isinstance(plan, BoolOpPlan):
        for operand in plan.operands:
            replay_traversal_plan(host, operand, context, path, is_ui_read=is_ui_read)
        return
    if isinstance(plan, NotOpPlan):
        replay_traversal_plan(host, plan.operand, context, path, is_ui_read=is_ui_read)
        return
    if isinstance(plan, ComparePlan | BinOpPlan):
        replay_traversal_plan(host, plan.left, context, path, is_ui_read=is_ui_read)
        replay_traversal_plan(host, plan.right, context, path, is_ui_read=is_ui_read)
        return
    if isinstance(plan, UnaryOpPlan):
        replay_traversal_plan(host, plan.operand, context, path, is_ui_read=is_ui_read)
        return
    if isinstance(plan, TernaryPlan):
        for condition_plan, then_plan in plan.branches:
            replay_traversal_plan(host, condition_plan, context, path, is_ui_read=is_ui_read)
            replay_traversal_plan(host, then_plan, context, path, is_ui_read=is_ui_read)
        if plan.else_expr is not None:
            replay_traversal_plan(host, plan.else_expr, context, path, is_ui_read=is_ui_read)
        return
    for item in plan.items:
        replay_traversal_plan(host, item, context, path, is_ui_read=is_ui_read)


_READ_KIND = AccessKind.READ
_WRITE_KIND = AccessKind.WRITE


__all__ = [
    "CallEffectFlowPlan",
    "CallPlan",
    "CallSemantics",
    "EffectSourcePlan",
    "StmtPlan",
    "TraversalPlanHost",
    "compile_call_effect_flow_plan",
    "compile_effect_source_plan",
    "compile_reference_effect_plan",
    "compile_traversal_plan",
    "prepare_call_semantics",
    "record_call_effect_flow_plan",
    "replay_traversal_plan",
    "resolve_effect_source_plan",
]

"""Sequence and statement walkers for the variable usage analyzer."""

# pyright: reportPrivateUsage=false, reportUnusedFunction=false

from __future__ import annotations

from typing import TYPE_CHECKING, cast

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
    ModuleCode,
    NotOp,
    Sequence,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SLExpression,
    TernaryOp,
    UnaryOp,
    Variable,
    VarRef,
    VarTail,
)
from sattlint.parser_api import format_expr as _format_expr

from ...resolution import AccessKind
from ...resolution.common import varname_base, varname_full
from ...resolution.scope import ScopeContext
from ._variable_traversal_support import (
    _var_name_of,
)

if TYPE_CHECKING:
    from . import VariablesAnalyzer


def _record_secure_unconditional_equation_write(
    self: VariablesAnalyzer,
    statement: Assignment,
    context: ScopeContext,
) -> None:
    facts = getattr(self, "_secure_candidate_facts", None)
    if facts is None:
        return
    ref_name = varname_full(statement.target)
    if not ref_name:
        return
    variable, field_path, _decl_path, _decl_display = context.resolve_variable(ref_name)
    if variable is not None and not field_path:
        facts.record_unconditional_equation_write(variable)


def _set_current_statement(self: VariablesAnalyzer, obj: CodeItem | SLExpression | None) -> None:
    if obj is getattr(self, "_current_stmt_obj", None):
        return
    self._current_stmt_obj = obj
    self._current_stmt_text_cache = None


def _current_statement_text(self: VariablesAnalyzer) -> str:
    """Format the current statement on first use for finding context.

    Most statements produce no literal finding, so formatting every statement
    during traversal only to discard the text is wasted work. The text is
    cached once a finding actually asks for it.
    """
    cached = getattr(self, "_current_stmt_text_cache", None)
    if cached is not None:
        return str(cached)
    obj = getattr(self, "_current_stmt_obj", None)
    if obj is None:
        return ""
    try:
        text = " ".join(_format_expr(obj).split())
    except Exception:  # noqa: BLE001 - formatting is best-effort context enrichment
        text = ""
    self._current_stmt_text_cache = text
    return text


def _walk_module_code(
    self: VariablesAnalyzer,
    mc: ModuleCode | None,
    context: ScopeContext,
    path: list[str],
) -> None:
    if mc is None:
        return

    for eq in mc.equationblocks or []:
        if eq.name:
            self._push_site(f"EQ:{eq.name}")
        try:
            for stmt in eq.code or []:
                if isinstance(stmt, Assignment):
                    _record_secure_unconditional_equation_write(self, stmt, context)
                self._set_current_statement(stmt)
                self._walk_stmt_or_expr(stmt, context, path)
        finally:
            if eq.name:
                self._pop_site()

    for seq in mc.sequences or []:
        self._walk_sequence(seq, context, path)


def _walk_sequence(
    self: VariablesAnalyzer,
    seq: Sequence,
    context: ScopeContext,
    path: list[str],
) -> None:
    if seq.name:
        self._push_site(f"SQ:{seq.name}")
    try:
        self._walk_seq_nodes(seq.code or [], context.env, path, context)
    finally:
        if seq.name:
            self._pop_site()


def _walk_step_code(
    self: VariablesAnalyzer,
    node: SFCStep,
    conditions: list[SLExpression | None],
    context: ScopeContext,
    path: list[str],
) -> None:
    with self.effect_flow_tracker.conditional_effects(conditions, context):
        for stmt in node.code.enter or []:
            self._set_current_statement(stmt)
            self._walk_stmt_or_expr(stmt, context, path)
        for stmt in node.code.active or []:
            self._set_current_statement(stmt)
            self._walk_stmt_or_expr(stmt, context, path)
        for stmt in node.code.exit or []:
            self._set_current_statement(stmt)
            self._walk_stmt_or_expr(stmt, context, path)


def _walk_transition_condition(
    self: VariablesAnalyzer,
    node: SFCTransition,
    context: ScopeContext,
    path: list[str],
) -> None:
    self._set_current_statement(node.condition)
    self._walk_stmt_or_expr(node.condition, context, path)


def _walk_seq_nodes(
    self: VariablesAnalyzer,
    nodes: list[SFCBodyItem],
    env: dict[str, Variable],
    path: list[str],
    context: ScopeContext,
) -> list[SLExpression | None]:
    """Return the transition guards of paths that fall through this container."""
    conditions: list[SLExpression | None] = []
    for node in nodes or []:
        if isinstance(node, SFCStep):
            previous_in_step = getattr(self, "_secure_in_step", False)
            previous_step_name = getattr(self, "_secure_step_name", None)
            self._secure_in_step = True
            self._secure_step_name = node.name
            try:
                _walk_step_code(self, node, conditions, context, path)
            finally:
                self._secure_in_step = previous_in_step
                self._secure_step_name = previous_step_name
            if node.fork is not None:
                return []
            continue
        if isinstance(node, SFCTransition):
            previous_in_transition = getattr(self, "_secure_in_transition", False)
            previous_transition_name = getattr(self, "_secure_transition_name", None)
            self._secure_in_transition = True
            self._secure_transition_name = node.name
            try:
                _walk_transition_condition(self, node, context, path)
            finally:
                self._secure_in_transition = previous_in_transition
                self._secure_transition_name = previous_transition_name
            conditions.append(node.condition)
            if node.fork is not None:
                return []
            continue
        if isinstance(node, SFCAlternative | SFCParallel):
            joined_conditions: list[SLExpression | None] = []
            with self.effect_flow_tracker.conditional_effects(conditions, context):
                for branch in node.branches or []:
                    joined_conditions.extend(self._walk_seq_nodes(branch or [], env, path, context))
            conditions.extend(joined_conditions)
            continue
        if isinstance(node, SFCSubsequence):
            with self.effect_flow_tracker.conditional_effects(conditions, context):
                joined_conditions = self._walk_seq_nodes(node.body or [], env, path, context)
            conditions.extend(joined_conditions)
            continue
        if isinstance(node, SFCTransitionSub):
            with self.effect_flow_tracker.conditional_effects(conditions, context):
                joined_conditions = self._walk_seq_nodes(node.body or [], env, path, context)
            conditions.extend(joined_conditions)
            continue
    return conditions


def _walk_stmt_or_expr(  # noqa: PLR0915
    self: VariablesAnalyzer,
    obj: object,
    context: ScopeContext,
    path: list[str],
    *,
    is_ui_read: bool = False,
) -> None:
    if obj is None:
        return

    if isinstance(obj, VarTail | LitStringTail):
        self._walk_tail(obj, context, path, is_ui_read=is_ui_read)
        return

    if isinstance(obj, IfStmt):
        conditions: list[SLExpression | None] = []
        for cond, stmts in obj.branches or []:
            self._walk_stmt_or_expr(cond, context, path, is_ui_read=is_ui_read)
            conditions.append(cond)
            with self.effect_flow_tracker.conditional_effects(conditions, context):
                for stmt in stmts or []:
                    self._set_current_statement(stmt)
                    self._walk_stmt_or_expr(stmt, context, path, is_ui_read=is_ui_read)
        with self.effect_flow_tracker.conditional_effects(conditions, context):
            for stmt in obj.else_block or []:
                self._set_current_statement(stmt)
                self._walk_stmt_or_expr(stmt, context, path, is_ui_read=is_ui_read)
        return

    if isinstance(obj, Assignment):
        self._set_current_statement(obj)
        full_name = _var_name_of(obj.target)
        if full_name is not None:
            value_name = _var_name_of(obj.value)
            target_base = varname_base(full_name)
            value_base = varname_base(value_name) if value_name is not None else None
            is_param_self_assignment = (
                context.parent_context is not None
                and bool(context.moduleparameter_keys)
                and target_base is not None
                and target_base in context.moduleparameter_keys
                and value_base is not None
                and value_base == target_base
            )
            if not is_param_self_assignment:
                self._mark_ref_access(full_name, context, path, AccessKind.WRITE, is_ui_read=is_ui_read)
            self._record_assignment_effect_flow(full_name, obj.value, context)
        self._walk_stmt_or_expr(obj.value, context, path, is_ui_read=is_ui_read)
        return

    if isinstance(obj, FuncCallStmt):
        self._set_current_statement(obj)
        self._handle_function_call(
            obj.call.name,
            obj.call.args,
            context,
            path,
            is_ui_read=is_ui_read,
        )
        return

    if isinstance(obj, VarRef):
        full_name = _var_name_of(obj)
        if full_name is not None:
            self._mark_ref_access(full_name, context, path, AccessKind.READ, is_ui_read=is_ui_read)
        return

    if isinstance(obj, BoolOp):
        for sub in obj.operands or []:
            self._walk_stmt_or_expr(sub, context, path, is_ui_read=is_ui_read)
        return

    if isinstance(obj, NotOp):
        self._walk_stmt_or_expr(obj.operand, context, path, is_ui_read=is_ui_read)
        return

    if isinstance(obj, Compare):
        self._walk_stmt_or_expr(obj.left, context, path, is_ui_read=is_ui_read)
        self._walk_stmt_or_expr(obj.right, context, path, is_ui_read=is_ui_read)
        return

    if isinstance(obj, BinOp):
        self._walk_stmt_or_expr(obj.left, context, path, is_ui_read=is_ui_read)
        self._walk_stmt_or_expr(obj.right, context, path, is_ui_read=is_ui_read)
        return

    if isinstance(obj, UnaryOp):
        self._walk_stmt_or_expr(obj.operand, context, path, is_ui_read=is_ui_read)
        return

    if isinstance(obj, TernaryOp):
        for cond, then_expr in obj.branches or []:
            self._walk_stmt_or_expr(cond, context, path, is_ui_read=is_ui_read)
            self._walk_stmt_or_expr(then_expr, context, path, is_ui_read=is_ui_read)
        if obj.else_expr is not None:
            self._walk_stmt_or_expr(obj.else_expr, context, path, is_ui_read=is_ui_read)
        return

    if isinstance(obj, FuncCall):
        self._handle_function_call(
            obj.name,
            obj.args,
            context,
            path,
            is_ui_read=is_ui_read,
        )
        return

    if isinstance(obj, IntLiteral | FloatLiteral):
        span = getattr(obj, "span", None)
        value = int(obj) if isinstance(obj, IntLiteral) else float(obj)
        self._add_magic_number_issue(path, value, span)
        return

    if isinstance(obj, (list, tuple)):
        for item in cast(list[object] | tuple[object, ...], obj):
            self._walk_stmt_or_expr(item, context, path, is_ui_read=is_ui_read)


__all__ = [
    "_current_statement_text",
    "_set_current_statement",
    "_walk_module_code",
    "_walk_seq_nodes",
    "_walk_sequence",
    "_walk_stmt_or_expr",
]

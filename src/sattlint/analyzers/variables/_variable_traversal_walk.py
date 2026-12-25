"""Sequence and statement walkers for the variable usage analyzer."""

# pyright: reportPrivateUsage=false, reportUnusedFunction=false

from __future__ import annotations

from typing import TYPE_CHECKING

from sattlint.parser_api import (
    Assignment,
    CodeItem,
    ModuleCode,
    Sequence,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SLExpression,
    Variable,
)
from sattlint.parser_api import format_expr as _format_expr

from ...resolution import ScopeContext, varname_full
from ._variable_traversal_plan import compile_traversal_plan, replay_traversal_plan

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


def _walk_stmt_or_expr(
    self: VariablesAnalyzer,
    obj: object,
    context: ScopeContext,
    path: list[str],
    *,
    is_ui_read: bool = False,
) -> None:
    cache = getattr(self, "_traversal_plan_cache", None)
    if cache is None:
        replay_traversal_plan(self, compile_traversal_plan(obj), context, path, is_ui_read=is_ui_read)
        return
    cache_key = id(obj)
    cached = cache.get(cache_key)
    if cached is not None and cached[0] is obj:
        plan = cached[1]
    else:
        plan = compile_traversal_plan(obj)
        cache[cache_key] = (obj, plan)
    replay_traversal_plan(self, plan, context, path, is_ui_read=is_ui_read)


__all__ = [
    "_current_statement_text",
    "_set_current_statement",
    "_walk_module_code",
    "_walk_seq_nodes",
    "_walk_sequence",
    "_walk_stmt_or_expr",
]

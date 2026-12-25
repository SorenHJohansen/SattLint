"""Traversal helpers for the variable usage analyzer."""

# pyright: reportPrivateUsage=false, reportUnusedFunction=false

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

from sattlint.parser_api import (
    CodeItem,
    GraphObject,
    InteractObject,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    SFCBodyItem,
    SLExpression,
    Tail,
    Variable,
)
from sattlint.parser_api import Sequence as SFCSequence

from ...resolution import ScopeContext
from ._variable_traversal_plan import CallEffectFlowPlan, CallSemantics
from ._variable_traversal_support import (
    _handle_function_call,
    _mark_var_by_basename,
    _repath_context,
    _walk_graph_object,
    _walk_header_enable,
    _walk_header_groupconn,
    _walk_header_invoke_tails,
    _walk_interact_object,
    _walk_moduledef,
    _walk_output_tail,
    _walk_tail,
    _walk_typedef_groupconn,
)
from ._variable_traversal_walk import (
    _set_current_statement,
    _walk_module_code,
    _walk_seq_nodes,
    _walk_sequence,
    _walk_stmt_or_expr,
)

if TYPE_CHECKING:
    from . import VariablesAnalyzer


class VariablesTraversalMixin(Protocol):
    def _repath_context(
        self: VariablesAnalyzer,
        context: ScopeContext,
        module_path: list[str],
        display_module_path: list[str],
    ) -> ScopeContext:
        return _repath_context(self, context, module_path, display_module_path)

    def _handle_function_call(
        self: VariablesAnalyzer,
        fn_name: str | None,
        args: Sequence[Tail],
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
        semantics: CallSemantics | None = None,
        effect_flow_plan: CallEffectFlowPlan | None = None,
    ) -> None:
        _handle_function_call(
            self,
            fn_name,
            args,
            context,
            path,
            is_ui_read=is_ui_read,
            semantics=semantics,
            effect_flow_plan=effect_flow_plan,
        )

    def _walk_header_enable(
        self: VariablesAnalyzer, header: ModuleHeader, context: ScopeContext, path: list[str]
    ) -> None:
        _walk_header_enable(self, header, context, path)

    def _walk_header_invoke_tails(
        self: VariablesAnalyzer,
        header: ModuleHeader,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _walk_header_invoke_tails(self, header, context, path)

    def _walk_header_groupconn(
        self: VariablesAnalyzer,
        header: ModuleHeader,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _walk_header_groupconn(self, header, context, path)

    def _walk_typedef_groupconn(
        self: VariablesAnalyzer,
        moduletype: ModuleTypeDef,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _walk_typedef_groupconn(self, moduletype, context, path)

    def _walk_moduledef(
        self: VariablesAnalyzer, moduledef: ModuleDef | None, context: ScopeContext, path: list[str]
    ) -> None:
        _walk_moduledef(self, moduledef, context, path)

    def _walk_graph_object(
        self: VariablesAnalyzer,
        graph_object: GraphObject,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _walk_graph_object(self, graph_object, context, path)

    def _walk_interact_object(
        self: VariablesAnalyzer,
        interact_object: InteractObject,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _walk_interact_object(self, interact_object, context, path)

    def _walk_output_tail(
        self: VariablesAnalyzer,
        tail: Tail | None,
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        _walk_output_tail(self, tail, context, path, is_ui_read=is_ui_read)

    def _walk_tail(
        self: VariablesAnalyzer,
        tail: Tail | None,
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        _walk_tail(self, tail, context, path, is_ui_read=is_ui_read)

    def _mark_var_by_basename(
        self: VariablesAnalyzer,
        base_name: str | None,
        env: dict[str, Variable],
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        _mark_var_by_basename(self, base_name, env, path, is_ui_read=is_ui_read)

    def _walk_module_code(
        self: VariablesAnalyzer, modulecode: ModuleCode | None, context: ScopeContext, path: list[str]
    ) -> None:
        _walk_module_code(self, modulecode, context, path)

    def _walk_sequence(self: VariablesAnalyzer, sequence: SFCSequence, context: ScopeContext, path: list[str]) -> None:
        _walk_sequence(self, sequence, context, path)

    def _walk_seq_nodes(
        self: VariablesAnalyzer,
        nodes: list[SFCBodyItem],
        env: dict[str, Variable],
        path: list[str],
        context: ScopeContext,
    ) -> list[SLExpression | None]:
        return _walk_seq_nodes(self, nodes, env, path, context)

    def _walk_stmt_or_expr(
        self: VariablesAnalyzer,
        obj: object,
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        _walk_stmt_or_expr(self, obj, context, path, is_ui_read=is_ui_read)

    def _set_current_statement(self: VariablesAnalyzer, obj: CodeItem | SLExpression | None) -> None:
        _set_current_statement(self, obj)


__all__ = [
    "VariablesTraversalMixin",
    "_handle_function_call",
    "_mark_var_by_basename",
    "_repath_context",
    "_walk_graph_object",
    "_walk_header_enable",
    "_walk_header_groupconn",
    "_walk_header_invoke_tails",
    "_walk_interact_object",
    "_walk_module_code",
    "_walk_moduledef",
    "_walk_output_tail",
    "_walk_seq_nodes",
    "_walk_sequence",
    "_walk_stmt_or_expr",
    "_walk_tail",
    "_walk_typedef_groupconn",
]

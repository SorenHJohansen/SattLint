"""Traversal helpers for the variable usage analyzer."""

# pyright: reportPrivateUsage=false, reportUnusedFunction=false

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from ...resolution.scope import ScopeContext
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
        args: list[Any],
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        _handle_function_call(self, fn_name, args, context, path, is_ui_read=is_ui_read)

    def _walk_header_enable(self: VariablesAnalyzer, header: Any, context: ScopeContext, path: list[str]) -> None:
        _walk_header_enable(self, header, context, path)

    def _walk_header_invoke_tails(
        self: VariablesAnalyzer,
        header: Any,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _walk_header_invoke_tails(self, header, context, path)

    def _walk_header_groupconn(
        self: VariablesAnalyzer,
        header: Any,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _walk_header_groupconn(self, header, context, path)

    def _walk_typedef_groupconn(
        self: VariablesAnalyzer,
        moduletype: Any,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _walk_typedef_groupconn(self, moduletype, context, path)

    def _walk_moduledef(self: VariablesAnalyzer, moduledef: Any, context: ScopeContext, path: list[str]) -> None:
        _walk_moduledef(self, moduledef, context, path)

    def _walk_graph_object(
        self: VariablesAnalyzer,
        graph_object: Any,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _walk_graph_object(self, graph_object, context, path)

    def _walk_interact_object(
        self: VariablesAnalyzer,
        interact_object: Any,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        _walk_interact_object(self, interact_object, context, path)

    def _walk_output_tail(
        self: VariablesAnalyzer,
        tail: Any,
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        _walk_output_tail(self, tail, context, path, is_ui_read=is_ui_read)

    def _walk_tail(
        self: VariablesAnalyzer,
        tail: Any,
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        _walk_tail(self, tail, context, path, is_ui_read=is_ui_read)

    def _mark_var_by_basename(
        self: VariablesAnalyzer,
        base_name: str | None,
        env: dict[str, Any],
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        _mark_var_by_basename(self, base_name, env, path, is_ui_read=is_ui_read)

    def _walk_module_code(self: VariablesAnalyzer, modulecode: Any, context: ScopeContext, path: list[str]) -> None:
        _walk_module_code(self, modulecode, context, path)

    def _walk_sequence(self: VariablesAnalyzer, sequence: Any, context: ScopeContext, path: list[str]) -> None:
        _walk_sequence(self, sequence, context, path)

    def _walk_seq_nodes(
        self: VariablesAnalyzer,
        nodes: list[Any],
        env: dict[str, Any],
        path: list[str],
        context: ScopeContext,
    ) -> list[object]:
        return _walk_seq_nodes(self, nodes, env, path, context)

    def _walk_stmt_or_expr(
        self: VariablesAnalyzer,
        obj: Any,
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        _walk_stmt_or_expr(self, obj, context, path, is_ui_read=is_ui_read)

    def _set_current_statement(self: VariablesAnalyzer, obj: Any) -> None:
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

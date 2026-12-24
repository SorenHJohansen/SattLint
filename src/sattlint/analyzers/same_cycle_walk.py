"""Variable-reference walk used by same-cycle hazard detection.

The same-cycle checker only needs reads and writes reached inside sequence
branch code. This walker keeps that traversal independent of the variable
analyzer's issue, alias, and effect-flow machinery while preserving parser
variable resolution, parameter-mapping semantics, and call argument direction.
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, cast

from sattlint.parser_api import (
    Assignment,
    BinOp,
    BoolOp,
    Compare,
    FloatLiteral,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    IntLiteral,
    LitStringTail,
    NotOp,
    RecordGraph,
    ScalarDatatype,
    Tail,
    TernaryOp,
    UnaryOp,
    Variable,
    VarRef,
    VarTail,
)

from ..core.call_signatures import resolve_call_signature
from ..resolution import (
    AccessKind,
    ScopeContext,
    expand_leaf_paths_for,
    resolve_record_type,
    varname_base,
)
from ..utils.casefolding import identifier_key
from .shared._array_builtins import get_dynamic_array_builtin_spec

_VARIABLE_COPY_BUILTINS = frozenset({identifier_key("copyvariable"), identifier_key("copyvarnosort")})
_INIT_VARIABLE_BUILTIN = identifier_key("initvariable")


class SameCycleWalkHost(Protocol):
    record_graph: RecordGraph

    def _mark_ref_access(
        self,
        full_ref: str,
        context: ScopeContext,
        path: list[str],
        kind: AccessKind,
        *,
        is_ui_read: bool = False,
        state_access: str | None = None,
    ) -> None: ...

    def _mark_var_by_basename(
        self,
        base_name: str | None,
        env: dict[str, Variable],
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None: ...


def _var_name_of(value: object) -> str | None:
    if isinstance(value, VarRef):
        return value.name or None
    return None


def _walk_tail(
    host: SameCycleWalkHost,
    tail: VarTail | LitStringTail,
    context: ScopeContext,
    path: list[str],
) -> None:
    if not isinstance(tail, VarTail):
        return
    if isinstance(tail.value, LitStringTail):
        return
    name = tail.bound_name
    if not name:
        return
    if tail.direction == "out":
        host._mark_ref_access(name, context, path, AccessKind.WRITE)
        return
    resolved_var, _field_path, _decl_path, _display = context.resolve_variable(name)
    if resolved_var is not None:
        host._mark_ref_access(name, context, path, AccessKind.READ)
        return
    host._mark_var_by_basename(name.split(".", 1)[0], context.env, path)


def _record_wide_access_refs(
    host: SameCycleWalkHost,
    syntactic_ref: str,
    *,
    fn_name: str,
    context: ScopeContext,
    path: list[str],
) -> list[str]:
    resolved_var, field_prefix, _decl_path, _display = context.resolve_variable(syntactic_ref)
    if resolved_var is None:
        raise ValueError(
            f"{fn_name}: at {' -> '.join(path)}: cannot resolve variable reference "
            f"{syntactic_ref!r} for record-wide access."
        )
    datatype: ScalarDatatype | str = resolved_var.datatype
    library = getattr(context, "current_library", None)
    for segment in tuple(filter(None, field_prefix.split("."))):
        if isinstance(datatype, ScalarDatatype):
            break
        record = resolve_record_type(host.record_graph, str(datatype), library=library)
        if record is None:
            break
        field = record.field(segment)
        if field is None:
            break
        datatype = field.datatype
        library = record.owner.library
    leaves = expand_leaf_paths_for(host.record_graph, datatype, library=library)
    return [syntactic_ref if not leaf else f"{syntactic_ref}.{'.'.join(leaf)}" for leaf in leaves]


def _mark_record_wide_builtin_access(
    host: SameCycleWalkHost,
    syntactic_ref: str,
    *,
    kind: AccessKind,
    fn_name: str,
    context: ScopeContext,
    path: list[str],
) -> None:
    for reference in _record_wide_access_refs(
        host,
        syntactic_ref,
        fn_name=fn_name,
        context=context,
        path=path,
    ):
        host._mark_ref_access(reference, context, path, kind)


def _mark_status_argument(
    host: SameCycleWalkHost,
    argument: Tail,
    context: ScopeContext,
    path: list[str],
) -> None:
    name = _var_name_of(argument)
    if name is None:
        walk_stmt_or_expr(host, argument, context, path)
        return
    host._mark_ref_access(name, context, path, AccessKind.WRITE)


def _walk_extra_call_arguments(
    host: SameCycleWalkHost,
    args: Sequence[Tail],
    start_index: int,
    context: ScopeContext,
    path: list[str],
) -> None:
    for argument in args[start_index:]:
        if isinstance(argument, VarTail):
            _walk_tail(host, argument, context, path)
        else:
            walk_stmt_or_expr(host, argument, context, path)


def _handle_function_call(  # noqa: PLR0915
    host: SameCycleWalkHost,
    fn_name: str | None,
    args: Sequence[Tail],
    context: ScopeContext,
    path: list[str],
) -> None:
    """Record call argument reads and writes with builtin direction rules."""
    if not fn_name:
        for argument in args or []:
            walk_stmt_or_expr(host, argument, context, path)
        return

    signature = resolve_call_signature(fn_name)
    fn_key = identifier_key(fn_name)

    if fn_key in _VARIABLE_COPY_BUILTINS:
        if len(args or []) < 2:
            raise ValueError(f"{fn_name}: expected at least 2 arguments (Source, Destination)")
        src_name = _var_name_of(args[0])
        dst_name = _var_name_of(args[1])
        if src_name is None:
            raise ValueError(f"{fn_name}: Source must be a variable reference")
        if dst_name is None:
            raise ValueError(f"{fn_name}: Destination must be a variable reference")
        _mark_record_wide_builtin_access(
            host,
            src_name,
            kind=AccessKind.READ,
            fn_name=fn_name,
            context=context,
            path=path,
        )
        _mark_record_wide_builtin_access(
            host,
            dst_name,
            kind=AccessKind.WRITE,
            fn_name=fn_name,
            context=context,
            path=path,
        )
        if len(args) >= 3:
            _mark_status_argument(host, args[2], context, path)
        if len(args) > 3:
            _walk_extra_call_arguments(host, args, 3, context, path)
        return

    if fn_key == _INIT_VARIABLE_BUILTIN:
        if len(args or []) < 1:
            raise ValueError(f"{fn_name}: expected at least 1 argument (Rec)")
        rec_name = _var_name_of(args[0])
        if rec_name is None:
            raise ValueError(f"{fn_name}: Rec must be a variable reference")
        _mark_record_wide_builtin_access(
            host,
            rec_name,
            kind=AccessKind.WRITE,
            fn_name=fn_name,
            context=context,
            path=path,
        )
        if len(args) >= 2:
            init_name = _var_name_of(args[1])
            if init_name is not None:
                resolved, _prefix, _decl_path, _display = context.resolve_variable(init_name)
                if resolved is not None:
                    _mark_record_wide_builtin_access(
                        host,
                        init_name,
                        kind=AccessKind.READ,
                        fn_name=fn_name,
                        context=context,
                        path=path,
                    )
                else:
                    walk_stmt_or_expr(host, args[1], context, path)
            else:
                walk_stmt_or_expr(host, args[1], context, path)
        if len(args) >= 3:
            _mark_status_argument(host, args[2], context, path)
        if len(args) > 3:
            _walk_extra_call_arguments(host, args, 3, context, path)
        return

    array_spec = get_dynamic_array_builtin_spec(fn_name)
    if array_spec is not None:
        handled_indexes: set[int] = set()
        if len(args or []) > array_spec.array_index:
            array_arg = args[array_spec.array_index]
            array_name = _var_name_of(array_arg)
            handled_indexes.add(array_spec.array_index)
            if array_name is not None:
                for access_kind in array_spec.array_accesses:
                    host._mark_ref_access(array_name, context, path, access_kind)
            else:
                walk_stmt_or_expr(host, array_arg, context, path)
        if len(args or []) > array_spec.element_index:
            element_arg = args[array_spec.element_index]
            element_name = _var_name_of(element_arg)
            handled_indexes.add(array_spec.element_index)
            if element_name is not None:
                _mark_record_wide_builtin_access(
                    host,
                    element_name,
                    kind=array_spec.element_access,
                    fn_name=fn_name,
                    context=context,
                    path=path,
                )
            else:
                walk_stmt_or_expr(host, element_arg, context, path)
        if array_spec.status_index is not None and len(args or []) > array_spec.status_index:
            handled_indexes.add(array_spec.status_index)
            _mark_status_argument(host, args[array_spec.status_index], context, path)
        for index, argument in enumerate(args or []):
            if index in handled_indexes:
                continue
            walk_stmt_or_expr(host, argument, context, path)
        return

    if signature is None:
        for argument in args or []:
            walk_stmt_or_expr(host, argument, context, path)
        return

    for index, argument in enumerate(args or []):
        parameter = signature.parameters[index] if index < len(signature.parameters) else None
        direction = parameter.direction if parameter is not None else "in"
        full_name = _var_name_of(argument)
        if full_name is not None:
            if direction == "out":
                host._mark_ref_access(full_name, context, path, AccessKind.WRITE)
            elif direction == "inout":
                host._mark_ref_access(full_name, context, path, AccessKind.READ)
                host._mark_ref_access(full_name, context, path, AccessKind.WRITE)
            else:
                host._mark_ref_access(full_name, context, path, AccessKind.READ)
        else:
            walk_stmt_or_expr(host, argument, context, path)


def walk_stmt_or_expr(
    host: SameCycleWalkHost,
    obj: object,
    context: ScopeContext,
    path: list[str],
) -> None:
    if obj is None:
        return

    if isinstance(obj, VarTail | LitStringTail):
        _walk_tail(host, obj, context, path)
        return

    if isinstance(obj, IfStmt):
        for condition, statements in obj.branches or []:
            walk_stmt_or_expr(host, condition, context, path)
            for statement in statements or []:
                walk_stmt_or_expr(host, statement, context, path)
        for statement in obj.else_block or []:
            walk_stmt_or_expr(host, statement, context, path)
        return

    if isinstance(obj, Assignment):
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
                host._mark_ref_access(full_name, context, path, AccessKind.WRITE)
        walk_stmt_or_expr(host, obj.value, context, path)
        return

    if isinstance(obj, FuncCallStmt):
        _handle_function_call(host, obj.call.name, obj.call.args, context, path)
        return

    if isinstance(obj, VarRef):
        full_name = _var_name_of(obj)
        if full_name is not None:
            host._mark_ref_access(full_name, context, path, AccessKind.READ, state_access=obj.state)
        return

    if isinstance(obj, BoolOp):
        for operand in obj.operands or []:
            walk_stmt_or_expr(host, operand, context, path)
        return

    if isinstance(obj, NotOp):
        walk_stmt_or_expr(host, obj.operand, context, path)
        return

    if isinstance(obj, Compare):
        walk_stmt_or_expr(host, obj.left, context, path)
        walk_stmt_or_expr(host, obj.right, context, path)
        return

    if isinstance(obj, BinOp):
        walk_stmt_or_expr(host, obj.left, context, path)
        walk_stmt_or_expr(host, obj.right, context, path)
        return

    if isinstance(obj, UnaryOp):
        walk_stmt_or_expr(host, obj.operand, context, path)
        return

    if isinstance(obj, TernaryOp):
        for condition, then_expr in obj.branches or []:
            walk_stmt_or_expr(host, condition, context, path)
            walk_stmt_or_expr(host, then_expr, context, path)
        if obj.else_expr is not None:
            walk_stmt_or_expr(host, obj.else_expr, context, path)
        return

    if isinstance(obj, FuncCall):
        _handle_function_call(host, obj.name, obj.args, context, path)
        return

    if isinstance(obj, IntLiteral | FloatLiteral):
        return

    if isinstance(obj, list | tuple):
        for item in cast(list[object] | tuple[object, ...], obj):
            walk_stmt_or_expr(host, item, context, path)


__all__ = ["SameCycleWalkHost", "walk_stmt_or_expr"]

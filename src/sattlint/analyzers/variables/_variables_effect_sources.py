"""Pure helpers for effect-flow source collection."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import cast

from sattlint.parser_api import (
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    LitStringTail,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarRef,
    VarTail,
    walk,
)
from sattlint.resolution.scope import ScopeContext

from ...core.call_signatures import resolve_call_signature
from ...utils.casefolding import identifier_key

EffectKey = tuple[str, ...]
ResolveEffectKey = Callable[[str, ScopeContext], EffectKey | None]

_VARIABLE_COPY_BUILTINS = frozenset({identifier_key("copyvariable"), identifier_key("copyvarnosort")})
_INIT_VARIABLE_BUILTIN = identifier_key("initvariable")


def _var_name_from_mapping(node: object) -> str | None:
    if isinstance(node, VarRef):
        return node.name or None
    return None


def collect_function_input_effect_keys(
    fn_name: str | None,
    args: Sequence[object],
    context: ScopeContext,
    *,
    resolve_effect_key: ResolveEffectKey,
) -> set[EffectKey]:
    """Collect source-side effect keys for a builtin or expression call."""
    if not fn_name:
        input_sources: set[EffectKey] = set()
        for arg in args:
            input_sources.update(
                collect_expression_effect_sources(
                    arg,
                    context,
                    resolve_effect_key=resolve_effect_key,
                )
            )
        return input_sources

    fn_key = identifier_key(fn_name)
    if fn_key in _VARIABLE_COPY_BUILTINS:
        full_ref = _var_name_from_mapping(args[0]) if args else None
        if full_ref is not None:
            key = resolve_effect_key(full_ref, context)
            return {key} if key is not None else set()
        return set()

    if fn_key == _INIT_VARIABLE_BUILTIN:
        full_ref = _var_name_from_mapping(args[1]) if len(args) >= 2 else None
        if full_ref is not None:
            key = resolve_effect_key(full_ref, context)
            return {key} if key is not None else set()
        return set()

    signature = resolve_call_signature(fn_name)
    if signature is None:
        fallback_sources: set[EffectKey] = set()
        for arg in args:
            fallback_sources.update(
                collect_expression_effect_sources(
                    arg,
                    context,
                    resolve_effect_key=resolve_effect_key,
                )
            )
        return fallback_sources

    signature_sources: set[EffectKey] = set()
    for idx, arg in enumerate(args):
        parameter = signature.parameters[idx] if idx < len(signature.parameters) else None
        if parameter is not None and not parameter.is_input:
            continue
        signature_sources.update(
            collect_expression_effect_sources(
                arg,
                context,
                resolve_effect_key=resolve_effect_key,
            )
        )
    return signature_sources


def _collect_reference_sources(
    obj: object,
    context: ScopeContext,
    *,
    resolve_effect_key: ResolveEffectKey,
    sources: set[EffectKey],
) -> None:
    """Collect every VarRef effect source under an expression node.

    This mirrors the generic AST walk's VarRef nodes for the typed expression
    nodes the traversal produces, avoiding the reflection walk per expression.
    """
    if obj is None or isinstance(obj, (str, int, float, bool, LitStringTail, VarTail)):
        return

    if isinstance(obj, VarRef):
        full_ref = obj.name
        if full_ref:
            key = resolve_effect_key(full_ref, context)
            if key is not None:
                sources.add(key)
        return

    if isinstance(obj, FuncCall):
        for arg in obj.args:
            _collect_reference_sources(
                arg,
                context,
                resolve_effect_key=resolve_effect_key,
                sources=sources,
            )
        return

    if isinstance(obj, BinOp | Compare):
        _collect_reference_sources(
            obj.left,
            context,
            resolve_effect_key=resolve_effect_key,
            sources=sources,
        )
        _collect_reference_sources(
            obj.right,
            context,
            resolve_effect_key=resolve_effect_key,
            sources=sources,
        )
        return

    if isinstance(obj, BoolOp):
        for operand in obj.operands:
            _collect_reference_sources(
                operand,
                context,
                resolve_effect_key=resolve_effect_key,
                sources=sources,
            )
        return

    if isinstance(obj, NotOp | UnaryOp):
        _collect_reference_sources(
            obj.operand,
            context,
            resolve_effect_key=resolve_effect_key,
            sources=sources,
        )
        return

    if isinstance(obj, TernaryOp):
        for condition, then_expr in obj.branches:
            _collect_reference_sources(
                condition,
                context,
                resolve_effect_key=resolve_effect_key,
                sources=sources,
            )
            _collect_reference_sources(
                then_expr,
                context,
                resolve_effect_key=resolve_effect_key,
                sources=sources,
            )
        if obj.else_expr is not None:
            _collect_reference_sources(
                obj.else_expr,
                context,
                resolve_effect_key=resolve_effect_key,
                sources=sources,
            )
        return

    if isinstance(obj, list | tuple):
        for item in cast(list[object] | tuple[object, ...], obj):
            _collect_reference_sources(
                item,
                context,
                resolve_effect_key=resolve_effect_key,
                sources=sources,
            )
        return

    for event in walk(obj):
        node = event.node
        if not isinstance(node, VarRef):
            continue
        full_ref = node.name
        if not full_ref:
            continue
        key = resolve_effect_key(full_ref, context)
        if key is not None:
            sources.add(key)


def collect_expression_effect_sources(
    obj: object,
    context: ScopeContext,
    *,
    resolve_effect_key: ResolveEffectKey,
) -> set[EffectKey]:
    """Recursively collect effect keys from an expression tree."""
    if obj is None:
        return set()

    if isinstance(obj, FuncCall):
        return collect_function_input_effect_keys(
            obj.name,
            list(obj.args),
            context,
            resolve_effect_key=resolve_effect_key,
        )

    sources: set[EffectKey] = set()
    _collect_reference_sources(
        obj,
        context,
        resolve_effect_key=resolve_effect_key,
        sources=sources,
    )
    return sources

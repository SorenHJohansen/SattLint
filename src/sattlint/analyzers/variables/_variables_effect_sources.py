"""Pure helpers for effect-flow source collection."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from sattlint.parser_api import FuncCall, VarRef, walk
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


def collect_expression_effect_sources(
    obj: object,
    context: ScopeContext,
    *,
    resolve_effect_key: ResolveEffectKey,
) -> set[EffectKey]:
    """Recursively collect effect keys from an expression tree."""
    sources: set[EffectKey] = set()

    if obj is None:
        return sources

    if isinstance(obj, FuncCall):
        return collect_function_input_effect_keys(
            obj.name,
            list(obj.args),
            context,
            resolve_effect_key=resolve_effect_key,
        )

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

    return sources

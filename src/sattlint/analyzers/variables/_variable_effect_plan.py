# pyright: reportPrivateUsage=false
"""Compiled context-independent effect-source and call-effect plans."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Literal, Protocol, cast

from sattlint.parser_api import (
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    LitStringTail,
    NotOp,
    Tail,
    TernaryOp,
    UnaryOp,
    VarRef,
    VarTail,
    walk,
)
from sattlint.resolution import ScopeContext

from ...core.call_signatures import CallSignature, resolve_call_signature
from ...utils.casefolding import identifier_key
from ..shared._array_builtins import ArrayBuiltinSpec, get_dynamic_array_builtin_spec

type EffectKey = tuple[str, ...]

_VARIABLE_COPY_BUILTINS = frozenset({identifier_key("copyvariable"), identifier_key("copyvarnosort")})
_INIT_VARIABLE_BUILTIN = identifier_key("initvariable")
_POSITIONAL_RECORD_COMPONENT_BUILTINS: dict[str, str] = {
    identifier_key("getrecordcomponent"): "reads",
    identifier_key("getrecordcompnosort"): "reads",
    identifier_key("putrecordcomponent"): "writes",
    identifier_key("putrecordcompnosort"): "writes",
}


@dataclass(frozen=True, slots=True)
class CallSemantics:
    """Resolved call metadata that does not depend on a scope."""

    fn_name: str | None
    fn_key: str
    signature: CallSignature | None
    array_spec: ArrayBuiltinSpec | None
    is_copy: bool
    is_init: bool
    record_component_action: str | None


def prepare_call_semantics(fn_name: str | None) -> CallSemantics:
    if not fn_name:
        return CallSemantics(None, "", None, None, False, False, None)
    fn_key = identifier_key(fn_name)
    return CallSemantics(
        fn_name=fn_name,
        fn_key=fn_key,
        signature=resolve_call_signature(fn_name),
        array_spec=get_dynamic_array_builtin_spec(fn_name),
        is_copy=fn_key in _VARIABLE_COPY_BUILTINS,
        is_init=fn_key == _INIT_VARIABLE_BUILTIN,
        record_component_action=_POSITIONAL_RECORD_COMPONENT_BUILTINS.get(fn_key),
    )


@dataclass(frozen=True, slots=True)
class EffectSourceRefsPlan:
    refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class EffectSourceCallPlan:
    mode: Literal["children", "ref", "empty"]
    ref: str | None
    arguments: tuple[EffectSourcePlan, ...]


type EffectSourcePlan = EffectSourceRefsPlan | EffectSourceCallPlan


@dataclass(frozen=True, slots=True)
class CallEffectEmptyPlan:
    pass


@dataclass(frozen=True, slots=True)
class CallEffectDirectPlan:
    source_ref: str
    target_ref: str


@dataclass(frozen=True, slots=True)
class CallEffectSignaturePlan:
    input_plans: tuple[EffectSourcePlan, ...]
    output_refs: tuple[str, ...]


type CallEffectFlowPlan = CallEffectEmptyPlan | CallEffectDirectPlan | CallEffectSignaturePlan


class EffectKeyResolver(Protocol):
    def resolve_effect_key(self, full_ref: str, context: ScopeContext) -> EffectKey | None: ...


class EffectFlowRecorder(EffectKeyResolver, Protocol):
    @property
    def enabled(self) -> bool: ...

    def record_effect_flow(self, source_key: EffectKey | None, target_key: EffectKey | None) -> None: ...

    def conditional_effect_sources(self, sources: set[EffectKey]) -> AbstractContextManager[None]: ...


def _var_ref_text(value: Tail | None) -> str | None:
    if isinstance(value, VarRef):
        return value.name or None
    if isinstance(value, str):
        return value or None
    return None


def _var_name_only(value: Tail | None) -> str | None:
    if isinstance(value, VarRef):
        return value.name or None
    return None


def _collect_reference_names(node: object, out: list[str]) -> None:
    if node is None or isinstance(node, (str, int, float, bool, LitStringTail, VarTail)):
        return
    if isinstance(node, VarRef):
        if node.name:
            out.append(node.name)
        return
    if isinstance(node, FuncCall):
        for arg in node.args:
            _collect_reference_names(arg, out)
        return
    if isinstance(node, BinOp | Compare):
        _collect_reference_names(node.left, out)
        _collect_reference_names(node.right, out)
        return
    if isinstance(node, BoolOp):
        for operand in node.operands:
            _collect_reference_names(operand, out)
        return
    if isinstance(node, NotOp | UnaryOp):
        _collect_reference_names(node.operand, out)
        return
    if isinstance(node, TernaryOp):
        for condition, then_expr in node.branches:
            _collect_reference_names(condition, out)
            _collect_reference_names(then_expr, out)
        if node.else_expr is not None:
            _collect_reference_names(node.else_expr, out)
        return
    if isinstance(node, list | tuple):
        for item in cast(list[object] | tuple[object, ...], node):
            _collect_reference_names(item, out)
        return
    for event in walk(node):
        if isinstance(event.node, VarRef) and event.node.name:
            out.append(event.node.name)


def compile_effect_source_plan(node: object) -> EffectSourcePlan:
    if node is None:
        return EffectSourceRefsPlan(())
    if isinstance(node, FuncCall):
        return _compile_function_effect_plan(node.name, tuple(node.args))
    return compile_reference_effect_plan(node)


def compile_reference_effect_plan(node: object) -> EffectSourcePlan:
    refs: list[str] = []
    _collect_reference_names(node, refs)
    return EffectSourceRefsPlan(tuple(refs))


def _compile_function_effect_plan(fn_name: str | None, args: tuple[Tail, ...]) -> EffectSourcePlan:
    if not fn_name:
        return EffectSourceCallPlan(
            mode="children",
            ref=None,
            arguments=tuple(compile_effect_source_plan(arg) for arg in args),
        )
    fn_key = identifier_key(fn_name)
    if fn_key in _VARIABLE_COPY_BUILTINS:
        ref = _var_name_only(args[0]) if args else None
        return EffectSourceCallPlan(mode="ref", ref=ref, arguments=()) if ref is not None else _empty_call_plan()
    if fn_key == _INIT_VARIABLE_BUILTIN:
        ref = _var_name_only(args[1]) if len(args) >= 2 else None
        return EffectSourceCallPlan(mode="ref", ref=ref, arguments=()) if ref is not None else _empty_call_plan()
    signature = resolve_call_signature(fn_name)
    if signature is None:
        return EffectSourceCallPlan(
            mode="children",
            ref=None,
            arguments=tuple(compile_effect_source_plan(arg) for arg in args),
        )
    arguments: list[EffectSourcePlan] = []
    for idx, arg in enumerate(args):
        parameter = signature.parameters[idx] if idx < len(signature.parameters) else None
        if parameter is not None and not parameter.is_input:
            continue
        arguments.append(compile_effect_source_plan(arg))
    return EffectSourceCallPlan(mode="children", ref=None, arguments=tuple(arguments))


def _empty_call_plan() -> EffectSourceCallPlan:
    return EffectSourceCallPlan(mode="empty", ref=None, arguments=())


def resolve_effect_source_plan(
    plan: EffectSourcePlan,
    resolver: EffectKeyResolver,
    context: ScopeContext,
) -> set[EffectKey]:
    if isinstance(plan, EffectSourceRefsPlan):
        sources: set[EffectKey] = set()
        for ref in plan.refs:
            key = resolver.resolve_effect_key(ref, context)
            if key is not None:
                sources.add(key)
        return sources
    if plan.mode == "empty":
        return set()
    if plan.mode == "ref":
        if plan.ref is None:
            return set()
        key = resolver.resolve_effect_key(plan.ref, context)
        return {key} if key is not None else set()
    sources = set()
    for argument_plan in plan.arguments:
        sources.update(resolve_effect_source_plan(argument_plan, resolver, context))
    return sources


def compile_call_effect_flow_plan(
    fn_name: str | None,
    args: tuple[Tail, ...],
    semantics: CallSemantics | None = None,
) -> CallEffectFlowPlan:
    if not fn_name:
        return CallEffectEmptyPlan()
    resolved = semantics if semantics is not None else prepare_call_semantics(fn_name)
    array_spec = resolved.array_spec
    if array_spec is not None:
        return _compile_array_effect_plan(args, array_spec)
    if resolved.is_copy:
        if len(args) < 2:
            return CallEffectEmptyPlan()
        source_ref = _var_ref_text(args[0])
        target_ref = _var_ref_text(args[1])
        if source_ref is None or target_ref is None:
            return CallEffectEmptyPlan()
        return CallEffectDirectPlan(source_ref=source_ref, target_ref=target_ref)
    if resolved.is_init:
        if len(args) < 2:
            return CallEffectEmptyPlan()
        source_ref = _var_ref_text(args[1])
        target_ref = _var_ref_text(args[0])
        if source_ref is None or target_ref is None:
            return CallEffectEmptyPlan()
        return CallEffectDirectPlan(source_ref=source_ref, target_ref=target_ref)
    signature = resolved.signature
    if signature is None:
        return CallEffectEmptyPlan()
    input_plans: list[EffectSourcePlan] = []
    output_refs: list[str] = []
    for idx, arg in enumerate(args):
        parameter = signature.parameters[idx] if idx < len(signature.parameters) else None
        if parameter is None or parameter.is_input:
            input_plans.append(compile_effect_source_plan(arg))
        if parameter is not None and parameter.is_output:
            arg_ref = _var_ref_text(arg)
            if arg_ref is not None:
                output_refs.append(arg_ref)
    return CallEffectSignaturePlan(input_plans=tuple(input_plans), output_refs=tuple(output_refs))


def _compile_array_effect_plan(args: tuple[Tail, ...], array_spec: ArrayBuiltinSpec) -> CallEffectFlowPlan:
    if len(args) <= max(array_spec.array_index, array_spec.element_index):
        return CallEffectEmptyPlan()
    array_ref = _var_ref_text(args[array_spec.array_index])
    element_ref = _var_ref_text(args[array_spec.element_index])
    if array_ref is None or element_ref is None:
        return CallEffectEmptyPlan()
    if array_spec.effect_source == "element":
        return CallEffectDirectPlan(source_ref=element_ref, target_ref=array_ref)
    return CallEffectDirectPlan(source_ref=array_ref, target_ref=element_ref)


def record_call_effect_flow_plan(
    plan: CallEffectFlowPlan,
    tracker: EffectFlowRecorder,
    context: ScopeContext,
) -> None:
    if not tracker.enabled or isinstance(plan, CallEffectEmptyPlan):
        return
    if isinstance(plan, CallEffectDirectPlan):
        tracker.record_effect_flow(
            tracker.resolve_effect_key(plan.source_ref, context),
            tracker.resolve_effect_key(plan.target_ref, context),
        )
        return
    input_keys: set[EffectKey] = set()
    for input_plan in plan.input_plans:
        input_keys.update(resolve_effect_source_plan(input_plan, tracker, context))
    output_keys: set[EffectKey] = set()
    for output_ref in plan.output_refs:
        key = tracker.resolve_effect_key(output_ref, context)
        if key is not None:
            output_keys.add(key)
    for output_key in output_keys:
        for input_key in input_keys:
            tracker.record_effect_flow(input_key, output_key)


__all__ = [
    "CallEffectDirectPlan",
    "CallEffectEmptyPlan",
    "CallEffectFlowPlan",
    "CallEffectSignaturePlan",
    "CallSemantics",
    "EffectFlowRecorder",
    "EffectKey",
    "EffectKeyResolver",
    "EffectSourceCallPlan",
    "EffectSourcePlan",
    "EffectSourceRefsPlan",
    "compile_call_effect_flow_plan",
    "compile_effect_source_plan",
    "compile_reference_effect_plan",
    "prepare_call_semantics",
    "record_call_effect_flow_plan",
    "resolve_effect_source_plan",
]

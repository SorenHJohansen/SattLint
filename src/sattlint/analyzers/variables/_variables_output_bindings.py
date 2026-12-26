# pyright: reportPrivateUsage=false
"""Output-binding helpers for variable analysis."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

from sattlint.parser_api import Variable, VarRef

from ...core.call_signatures import CallSignature, resolve_call_signature
from ...resolution import ScopeContext
from ...utils.casefolding import identifier_key
from ._variables_mapping_refs import ordered_alias_links

if TYPE_CHECKING:
    from . import VariablesAnalyzer


_IGNORABLE_OUTPUT_PARAMETERS: dict[str, frozenset[str]] = {
    # SearchRecComponent returns the boolean success signal directly.
    # The FoundRec out slot is required by the builtin signature, but callers
    # commonly use it as a scratch sink when they only care whether a match exists.
    identifier_key("searchreccomponent"): frozenset({identifier_key("foundrec")}),
}


def _record_status_bindings(
    self: VariablesAnalyzer,
    fn_name: str,
    args: Sequence[object],
    context: ScopeContext,
    *,
    signature: CallSignature | None = None,
    signature_resolved: bool = False,
) -> None:
    """Remember variables written by a builtin status channel.

    The procedure-status finding was retired, but these sinks are still
    recognised so they are not re-reported as ordinary never-read or
    write-without-effect variables.
    """
    if not signature_resolved:
        signature = resolve_call_signature(fn_name)
    if signature is None:
        return

    for index, parameter in enumerate(signature.parameters):
        if not parameter.is_status_channel or index >= len(args):
            continue
        argument = args[index]
        if not isinstance(argument, VarRef):
            continue
        resolved_var, _field_path, _decl_path, _decl_display = context.resolve_variable(argument.name)
        if resolved_var is not None:
            self.status_channel_variable_ids.add(id(resolved_var))


def _propagate_status_bindings(self: VariablesAnalyzer) -> None:
    if not self.status_channel_variable_ids:
        return
    ordered_links = getattr(self, "_ordered_alias_link_cache", None)
    if ordered_links is None:
        ordered_links = tuple(ordered_alias_links(self.alias_links))
        self._ordered_alias_link_cache = ordered_links
    for source_var, target_var, _mapping_name in ordered_links:
        if id(target_var) in self.status_channel_variable_ids:
            self.status_channel_variable_ids.add(id(source_var))


def _has_status_channel_binding(self: VariablesAnalyzer, variable: Variable) -> bool:
    return id(variable) in self.status_channel_variable_ids


def _bind_ignorable_output(
    self: VariablesAnalyzer,
    full_ref: str,
    *,
    context: ScopeContext,
) -> None:
    resolved_var, _resolved_field_path, _decl_path, _decl_display = context.resolve_variable(full_ref)
    if resolved_var is None:
        return

    self.ignorable_output_variable_ids.add(id(resolved_var))


def _record_ignorable_output_bindings(
    self: VariablesAnalyzer,
    fn_name: str,
    args: Sequence[object],
    context: ScopeContext,
    *,
    signature: CallSignature | None = None,
    signature_resolved: bool = False,
) -> None:
    if not signature_resolved:
        signature = resolve_call_signature(fn_name)
    if signature is None:
        return

    ignorable_parameters = _IGNORABLE_OUTPUT_PARAMETERS.get(identifier_key(fn_name))
    if not ignorable_parameters:
        return

    for index, parameter in enumerate(signature.parameters):
        if index >= len(args):
            continue
        if not parameter.is_output:
            continue
        if identifier_key(parameter.name) not in ignorable_parameters:
            continue

        argument = args[index]
        if isinstance(argument, VarRef):
            full_ref = argument.name
        else:
            continue
        self.bind_ignorable_output(full_ref, context=context)


def _has_ignorable_output_binding(self: VariablesAnalyzer, variable: Variable) -> bool:
    return id(variable) in self.ignorable_output_variable_ids


def _has_out_of_origin_consumer(self: VariablesAnalyzer, variable: Variable) -> bool:
    """Whether a child outside the analyzed origin consumes this variable's value.

    A mapping actual is proof of use even when the child's parameters never appear
    in its body: the contract is real but its definition is not the analyzed origin,
    so the analyzer cannot see the read.
    """
    variable_ids = getattr(self, "out_of_origin_consumer_variable_ids", None)
    return variable_ids is not None and id(variable) in variable_ids


class VariablesOutputBindingMixin(Protocol):
    def _record_status_bindings(
        self: VariablesAnalyzer,
        fn_name: str,
        args: Sequence[object],
        context: ScopeContext,
        *,
        signature: CallSignature | None = None,
        signature_resolved: bool = False,
    ) -> None:
        _record_status_bindings(
            self,
            fn_name,
            args,
            context,
            signature=signature,
            signature_resolved=signature_resolved,
        )

    def _propagate_status_bindings(self: VariablesAnalyzer) -> None:
        _propagate_status_bindings(self)

    def _has_status_channel_binding(self: VariablesAnalyzer, variable: Variable) -> bool:
        return _has_status_channel_binding(self, variable)

    def _bind_ignorable_output(
        self: VariablesAnalyzer,
        full_ref: str,
        *,
        context: ScopeContext,
    ) -> None:
        _bind_ignorable_output(self, full_ref, context=context)

    def _record_ignorable_output_bindings(
        self: VariablesAnalyzer,
        fn_name: str,
        args: Sequence[object],
        context: ScopeContext,
        *,
        signature: CallSignature | None = None,
        signature_resolved: bool = False,
    ) -> None:
        _record_ignorable_output_bindings(
            self,
            fn_name,
            args,
            context,
            signature=signature,
            signature_resolved=signature_resolved,
        )

    def _has_ignorable_output_binding(self: VariablesAnalyzer, variable: Variable) -> bool:
        return _has_ignorable_output_binding(self, variable)

    def _has_out_of_origin_consumer(self: VariablesAnalyzer, variable: Variable) -> bool:
        return _has_out_of_origin_consumer(self, variable)


bind_ignorable_output = _bind_ignorable_output
has_ignorable_output_binding = _has_ignorable_output_binding
has_out_of_origin_consumer = _has_out_of_origin_consumer
has_status_channel_binding = _has_status_channel_binding
propagate_status_bindings = _propagate_status_bindings
record_ignorable_output_bindings = _record_ignorable_output_bindings
record_status_bindings = _record_status_bindings

__all__ = [
    "VariablesOutputBindingMixin",
    "bind_ignorable_output",
    "has_ignorable_output_binding",
    "has_out_of_origin_consumer",
    "has_status_channel_binding",
    "propagate_status_bindings",
    "record_ignorable_output_bindings",
    "record_status_bindings",
]

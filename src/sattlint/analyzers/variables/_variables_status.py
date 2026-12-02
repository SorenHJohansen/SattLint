"""Procedure-status helpers for variable analysis."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from sattlint.parser_api import Variable, VarRef

from ...core.call_signatures import CallParameter, resolve_call_signature
from ...models.usage import VariableUsage
from ...resolution.scope import ScopeContext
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


@dataclass(frozen=True)
class _ProcedureStatusBinding:
    call_name: str
    parameter_name: str
    channel_kind: str
    field_path: str | None = None


def _bind_procedure_status(
    self: VariablesAnalyzer,
    full_ref: str,
    *,
    call_name: str,
    parameter: CallParameter,
    context: ScopeContext,
) -> None:
    resolved_var, resolved_field_path, _decl_path, _decl_display = context.resolve_variable(full_ref)
    if resolved_var is None:
        return

    binding = _ProcedureStatusBinding(
        call_name=call_name,
        parameter_name=parameter.name,
        channel_kind=parameter.channel_kind or "status",
        field_path=resolved_field_path or None,
    )
    bindings = self.procedure_status_bindings[id(resolved_var)]
    if binding not in bindings:
        bindings.append(binding)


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


def _record_procedure_status_bindings(
    self: VariablesAnalyzer,
    fn_name: str,
    args: Sequence[object],
    context: ScopeContext,
) -> None:
    signature = resolve_call_signature(fn_name)
    if signature is None:
        return

    for index, parameter in enumerate(signature.parameters):
        if not parameter.is_status_channel or index >= len(args):
            continue
        argument = args[index]
        if isinstance(argument, VarRef):
            full_ref = argument.name
        else:
            continue
        self.bind_procedure_status(
            full_ref,
            call_name=fn_name,
            parameter=parameter,
            context=context,
        )


def _record_ignorable_output_bindings(
    self: VariablesAnalyzer,
    fn_name: str,
    args: Sequence[object],
    context: ScopeContext,
) -> None:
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


def _propagate_procedure_status_bindings(self: VariablesAnalyzer) -> None:
    for source_var, target_var, mapping_name in ordered_alias_links(self.alias_links):
        propagated: list[_ProcedureStatusBinding] = []
        for binding in self.procedure_status_bindings.get(id(target_var), []):
            field_path = binding.field_path
            if mapping_name and field_path:
                field_path = f"{mapping_name}.{field_path}"
            elif mapping_name:
                field_path = mapping_name
            propagated.append(
                _ProcedureStatusBinding(
                    call_name=binding.call_name,
                    parameter_name=binding.parameter_name,
                    channel_kind=binding.channel_kind,
                    field_path=field_path,
                )
            )

        if not propagated:
            continue

        source_bindings = self.procedure_status_bindings[id(source_var)]
        for binding in propagated:
            if binding not in source_bindings:
                source_bindings.append(binding)


def _binding_source_label(binding: _ProcedureStatusBinding) -> str:
    return f"{binding.call_name!r} parameter {binding.parameter_name!r}"


def _procedure_status_issue(
    self: VariablesAnalyzer,
    variable: Variable,
    usage: VariableUsage,
) -> tuple[str, str | None] | None:
    bindings = self.procedure_status_bindings.get(id(variable), [])
    if not bindings or not usage.written:
        return None
    if usage.non_ui_read:
        return None

    channel_label = (
        "procedure status output"
        if any(binding.channel_kind == "status" for binding in bindings)
        else "procedure async-operation handle"
    )
    sources = ", ".join(_binding_source_label(binding) for binding in bindings)
    field_path = next((binding.field_path for binding in bindings if binding.field_path), None)
    if usage.ui_read:
        return (
            f"{channel_label} from {sources} is only surfaced through UI wiring and is not checked in control logic.",
            field_path,
        )
    return (
        f"{channel_label} from {sources} is ignored after the procedure writes it.",
        field_path,
    )


def _has_procedure_status_binding(self: VariablesAnalyzer, variable: Variable) -> bool:
    return bool(self.procedure_status_bindings.get(id(variable)))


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


class VariablesStatusMixin(Protocol):
    def _bind_procedure_status(
        self: VariablesAnalyzer,
        full_ref: str,
        *,
        call_name: str,
        parameter: CallParameter,
        context: ScopeContext,
    ) -> None:
        _bind_procedure_status(self, full_ref, call_name=call_name, parameter=parameter, context=context)

    def _bind_ignorable_output(
        self: VariablesAnalyzer,
        full_ref: str,
        *,
        context: ScopeContext,
    ) -> None:
        _bind_ignorable_output(self, full_ref, context=context)

    def _record_procedure_status_bindings(
        self: VariablesAnalyzer,
        fn_name: str,
        args: Sequence[object],
        context: ScopeContext,
    ) -> None:
        _record_procedure_status_bindings(self, fn_name, args, context)

    def _record_ignorable_output_bindings(
        self: VariablesAnalyzer,
        fn_name: str,
        args: Sequence[object],
        context: ScopeContext,
    ) -> None:
        _record_ignorable_output_bindings(self, fn_name, args, context)

    def _propagate_procedure_status_bindings(self: VariablesAnalyzer) -> None:
        _propagate_procedure_status_bindings(self)

    def _procedure_status_issue(
        self: VariablesAnalyzer,
        variable: Variable,
        usage: VariableUsage,
    ) -> tuple[str, str | None] | None:
        return _procedure_status_issue(self, variable, usage)

    def _has_procedure_status_binding(self: VariablesAnalyzer, variable: Variable) -> bool:
        return _has_procedure_status_binding(self, variable)

    def _has_ignorable_output_binding(self: VariablesAnalyzer, variable: Variable) -> bool:
        return _has_ignorable_output_binding(self, variable)

    def _has_out_of_origin_consumer(self: VariablesAnalyzer, variable: Variable) -> bool:
        return _has_out_of_origin_consumer(self, variable)


ProcedureStatusBinding = _ProcedureStatusBinding
bind_ignorable_output = _bind_ignorable_output
bind_procedure_status = _bind_procedure_status
has_ignorable_output_binding = _has_ignorable_output_binding
has_out_of_origin_consumer = _has_out_of_origin_consumer
has_procedure_status_binding = _has_procedure_status_binding
procedure_status_issue = _procedure_status_issue
propagate_procedure_status_bindings = _propagate_procedure_status_bindings
record_ignorable_output_bindings = _record_ignorable_output_bindings
record_procedure_status_bindings = _record_procedure_status_bindings

__all__ = [
    "ProcedureStatusBinding",
    "VariablesStatusMixin",
    "bind_ignorable_output",
    "bind_procedure_status",
    "has_ignorable_output_binding",
    "has_out_of_origin_consumer",
    "has_procedure_status_binding",
    "procedure_status_issue",
    "propagate_procedure_status_bindings",
    "record_ignorable_output_bindings",
    "record_procedure_status_bindings",
]

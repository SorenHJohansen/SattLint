"""Continuous write sites of a dependency module type's parameters.

A dependency module type is not walked into the analyzed picture, so the only
evidence of what it does with an instance's mapped sources is the usage of its
parameters. A flat "this parameter is written" fact treats every write as if it
ran on every scan. Where in the module type the write happens is what decides
whether it can share a scan with another write, so this module records the
site, the owning sequence, and the guard facts of the branch conditions the
write sits under.

A write that cannot be bounded, such as one in a step's enter or exit phase or
one whose guard is not understood, is recorded as an unconditional site. An
unconditional site is compared against every other continuous write, which
under-suppresses exclusivity and never hides a real conflict.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sattlint.parser_api import (
    Assignment,
    CodeItem,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    ModuleTypeDef,
    ParameterMapping,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SLExpression,
    Variable,
    VarRef,
    walk,
)

from ...core.call_signatures import resolve_call_signature
from ...resolution.common import varname_full
from ...resolution.scope import ScopeContext
from ...utils.casefolding import identifier_key
from .guard_constraints import GuardConstraint, extract_guard_constraints

#: The dataflow site label for an unbounded dependency write. It is active in
#: every scan, which matches how a dependency write was treated before real
#: sites were recorded.
UNCONDITIONAL_SITE = "INSTANCE"

#: Guard symbols carry the kind of target they resolved to, so the instance
#: can rebind a parameter guard to the mapped source and keep a local guard
#: inside the instance it belongs to.
_PARAMETER_GUARD_MARKER = "param"
_LOCAL_GUARD_MARKER = "local"


@dataclass(frozen=True, slots=True)
class DependencyWriteSite:
    """One continuous site where a dependency module type writes a parameter.

    ``parameter`` is the language identity key of the parameter. ``sequence_key``
    is the sequence suffix inside the module type, without the instance path,
    because the fact is cached per module type and shared by every instance.
    ``continuous_site`` is ``None`` for an unconditional site, where the write
    may run every scan and the other site fields carry no proof.
    """

    parameter: str
    continuous_site: str | None
    sequence_key: tuple[str, ...] | None
    guard_facts: frozenset[GuardConstraint]
    conditional: bool


def unconditional_write_site(parameter: str) -> DependencyWriteSite:
    return DependencyWriteSite(
        parameter=parameter,
        continuous_site=None,
        sequence_key=None,
        guard_facts=frozenset(),
        conditional=False,
    )


def dependency_write_sites(moduletype: ModuleTypeDef) -> frozenset[DependencyWriteSite]:
    """Return every continuous write site of the module type's parameters."""
    # A Variable is unhashable, and the declaration object is the identity a
    # reference resolves to, so the parameter map is keyed by that identity.
    parameters = {id(variable): identifier_key(variable.name) for variable in moduletype.moduleparameters or []}
    if not parameters:
        return frozenset()

    context = _typedef_context(moduletype)
    sites: set[DependencyWriteSite] = set()
    modulecode = moduletype.modulecode
    if modulecode is None:
        return frozenset()

    for equation in modulecode.equationblocks or []:
        label = f"EQ:{getattr(equation, 'name', '<unnamed>')}"
        for statement in equation.code or []:
            _walk_statement(statement, context, parameters, label, None, frozenset(), sites)

    for sequence_index, sequence in enumerate(modulecode.sequences or []):
        sequence_name = getattr(sequence, "name", "<unnamed>")
        sequence_key = (f"SQ:{sequence_index}:{sequence_name}",)
        _walk_sequence_nodes(
            sequence.code or [],
            context,
            parameters,
            sequence_key,
            sites,
        )

    return frozenset(sites)


def _typedef_context(moduletype: ModuleTypeDef) -> ScopeContext:
    env = {identifier_key(variable.name): variable for variable in moduletype.moduleparameters or []}
    env.update({identifier_key(variable.name): variable for variable in moduletype.localvariables or []})
    path = ["TypeDef", moduletype.name]
    return ScopeContext(
        env=env,
        param_mappings={},
        module_path=path,
        display_module_path=path,
        moduleparameter_keys=frozenset(identifier_key(variable.name) for variable in moduletype.moduleparameters or []),
        current_library=moduletype.origin_lib,
        current_file=moduletype.origin_file,
    )


def _walk_sequence_nodes(
    nodes: Sequence[SFCBodyItem],
    context: ScopeContext,
    parameters: dict[int, str],
    sequence_key: tuple[str, ...],
    sites: set[DependencyWriteSite],
) -> None:
    for index, node in enumerate(nodes):
        if isinstance(node, SFCStep):
            # Only the active phase runs on every scan while the step is
            # active. Enter and exit run once, so a write there cannot share a
            # scan with another continuous write and stays unconditional.
            label = f"STEP:{node.name}:ACTIVE"
            for statement in node.code.active or []:
                _walk_statement(statement, context, parameters, label, sequence_key, frozenset(), sites)
            for statement in [*(node.code.enter or []), *(node.code.exit or [])]:
                _walk_statement(statement, context, parameters, None, sequence_key, frozenset(), sites)
            continue
        if isinstance(node, SFCTransition):
            continue
        if isinstance(node, SFCAlternative):
            for branch in node.branches or []:
                _walk_sequence_nodes(branch or [], context, parameters, sequence_key, sites)
            continue
        if isinstance(node, SFCParallel):
            # Parallel branches run together, so each one gets its own key.
            # Alternative branches keep the key they share with their siblings.
            for branch_index, branch in enumerate(node.branches or []):
                branch_key = (*sequence_key, f"PAR:{index}:{branch_index}")
                _walk_sequence_nodes(branch or [], context, parameters, branch_key, sites)
            continue
        if isinstance(node, SFCSubsequence | SFCTransitionSub):
            _walk_sequence_nodes(node.body or [], context, parameters, sequence_key, sites)


def _walk_statement(
    statement: CodeItem,
    context: ScopeContext,
    parameters: dict[int, str],
    continuous_site: str | None,
    sequence_key: tuple[str, ...] | None,
    guard_facts: frozenset[GuardConstraint],
    sites: set[DependencyWriteSite],
) -> None:
    if isinstance(statement, IfStmt):
        for condition, branch_statements in statement.branches:
            _walk_expression_writes(
                condition,
                context,
                parameters,
                continuous_site,
                sequence_key,
                guard_facts,
                sites,
            )
            branch_facts = guard_facts | _condition_guard_facts(condition, context, parameters)
            for branch_statement in branch_statements:
                _walk_statement(
                    branch_statement,
                    context,
                    parameters,
                    continuous_site,
                    sequence_key,
                    branch_facts,
                    sites,
                )
        else_facts = guard_facts
        for condition, _branch_statements in statement.branches:
            else_facts |= _condition_guard_facts(condition, context, parameters, negated=True)
        for else_statement in statement.else_block or ():
            _walk_statement(
                else_statement,
                context,
                parameters,
                continuous_site,
                sequence_key,
                else_facts,
                sites,
            )
        return

    if isinstance(statement, Assignment):
        _record_parameter_write(
            statement.target,
            context,
            parameters,
            continuous_site,
            sequence_key,
            guard_facts,
            sites,
        )
        _walk_expression_writes(
            statement.value,
            context,
            parameters,
            continuous_site,
            sequence_key,
            guard_facts,
            sites,
        )
        return

    if isinstance(statement, FuncCallStmt):
        _record_call_writes(
            statement.call,
            context,
            parameters,
            continuous_site,
            sequence_key,
            guard_facts,
            sites,
        )
        return

    _walk_expression_writes(statement, context, parameters, continuous_site, sequence_key, guard_facts, sites)


def _walk_expression_writes(
    node: object,
    context: ScopeContext,
    parameters: dict[int, str],
    continuous_site: str | None,
    sequence_key: tuple[str, ...] | None,
    guard_facts: frozenset[GuardConstraint],
    sites: set[DependencyWriteSite],
) -> None:
    for event in walk(node, prune=lambda current: isinstance(current, FuncCall)):
        if isinstance(event.node, FuncCall):
            _record_call_writes(
                event.node,
                context,
                parameters,
                continuous_site,
                sequence_key,
                guard_facts,
                sites,
            )


def _record_call_writes(
    call: FuncCall,
    context: ScopeContext,
    parameters: dict[int, str],
    continuous_site: str | None,
    sequence_key: tuple[str, ...] | None,
    guard_facts: frozenset[GuardConstraint],
    sites: set[DependencyWriteSite],
) -> None:
    signature = resolve_call_signature(call.name)
    for index, argument in enumerate(call.args):
        parameter = signature.parameters[index] if signature is not None and index < len(signature.parameters) else None
        if parameter is not None and parameter.is_output:
            _record_parameter_write(
                argument,
                context,
                parameters,
                continuous_site,
                sequence_key,
                guard_facts,
                sites,
            )


def _record_parameter_write(
    ref: SLExpression,
    context: ScopeContext,
    parameters: dict[int, str],
    continuous_site: str | None,
    sequence_key: tuple[str, ...] | None,
    guard_facts: frozenset[GuardConstraint],
    sites: set[DependencyWriteSite],
) -> None:
    parameter = _parameter_key(ref, context, parameters)
    if parameter is None:
        return
    if continuous_site is None:
        sites.add(unconditional_write_site(parameter))
        return
    if sequence_key is None and not guard_facts:
        # An unguarded equation write runs every scan, so the unconditional
        # site describes it exactly and keeps the recorded site unchanged.
        sites.add(unconditional_write_site(parameter))
        return
    sites.add(
        DependencyWriteSite(
            parameter=parameter,
            continuous_site=continuous_site,
            sequence_key=sequence_key,
            guard_facts=guard_facts,
            conditional=True,
        )
    )


def _parameter_key(
    ref: SLExpression,
    context: ScopeContext,
    parameters: dict[int, str],
) -> str | None:
    if not isinstance(ref, VarRef):
        return None
    variable, _field_path, _decl_path, _display = context.resolve_variable(ref.name)
    if variable is None:
        return None
    return parameters.get(id(variable))


def _condition_guard_facts(
    condition: SLExpression,
    context: ScopeContext,
    parameters: dict[int, str],
    *,
    negated: bool = False,
) -> frozenset[GuardConstraint]:
    def resolve_symbol(expr: SLExpression) -> tuple[str, ...] | None:
        if not isinstance(expr, VarRef):
            return None
        variable, field_path, _decl_path, _display = context.resolve_variable(expr.name)
        if variable is None:
            return None
        field_keys = tuple(identifier_key(part) for part in field_path.split(".") if part)
        parameter = parameters.get(id(variable))
        if parameter is not None:
            return (_PARAMETER_GUARD_MARKER, parameter, *field_keys)
        return (_LOCAL_GUARD_MARKER, identifier_key(variable.name), *field_keys)

    return extract_guard_constraints(condition, resolve_symbol, negated=negated)


def instance_guard_facts(
    guard_facts: frozenset[GuardConstraint],
    mappings_by_target: Mapping[str, ParameterMapping],
    parent_context: ScopeContext,
    instance_path: Sequence[str],
) -> frozenset[GuardConstraint]:
    """Rebind a module type's guard symbols to the instance's surroundings.

    A guard on a mapped parameter constrains the mapped source, so its symbol
    is resolved again in the parent scope. A guard on the module type's own
    local is prefixed with the instance path, so two instances never look like
    they share a local, while two sites inside one instance still can.
    """
    if not guard_facts:
        return frozenset()
    return frozenset(
        GuardConstraint(
            symbol=_instance_guard_symbol(fact.symbol, mappings_by_target, parent_context, instance_path),
            operator=fact.operator,
            value=fact.value,
        )
        for fact in guard_facts
    )


def _instance_guard_symbol(
    symbol: tuple[str, ...],
    mappings_by_target: Mapping[str, ParameterMapping],
    parent_context: ScopeContext,
    instance_path: Sequence[str],
) -> tuple[str, ...]:
    if symbol and symbol[0] == _PARAMETER_GUARD_MARKER:
        parameter = symbol[1]
        field_keys = symbol[2:]
        mapping = mappings_by_target.get(parameter)
        source_ref = varname_full(mapping.source) if mapping is not None else None
        if mapping is not None and source_ref:
            if field_keys:
                source_ref = ".".join([source_ref, *field_keys])
            variable: Variable | None
            field_path: str
            decl_path: list[str]
            if mapping.is_source_global:
                # A GLOBAL source names the declaration directly, so a parent
                # parameter alias with the same name must not capture it. This
                # matches how the dataflow write target resolves a GLOBAL.
                base, _, field_path = source_ref.partition(".")
                variable, decl_path, _display = parent_context.resolve_global_name(base)
            else:
                variable, field_path, decl_path, _display = parent_context.resolve_variable(source_ref)
            if variable is not None:
                return (
                    *(identifier_key(segment) for segment in decl_path),
                    identifier_key(variable.name),
                    *(identifier_key(part) for part in field_path.split(".") if part),
                )
    return (*(identifier_key(segment) for segment in instance_path), *symbol)


__all__ = [
    "UNCONDITIONAL_SITE",
    "DependencyWriteSite",
    "dependency_write_sites",
    "instance_guard_facts",
    "unconditional_write_site",
]

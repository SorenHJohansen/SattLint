"""Alarm-path traversal helpers for boolean write collection."""

from __future__ import annotations

from dataclasses import dataclass, field

from sattlint.parser_api import (
    Assignment,
    CodeItem,
    FuncCallStmt,
    IfStmt,
    ModuleCode,
    Sequence,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransitionSub,
    SLExpression,
    Variable,
)

from ..resolution.common import varname_full
from ..utils.casefolding import identifier_key

_SET_BOOLEAN_VALUE = identifier_key("setbooleanvalue")
_BOOLEAN_TYPE_KEY = identifier_key("boolean")
_ALARM_TOKEN = identifier_key("alarm")


def _empty_bool_values() -> set[bool]:
    return set()


@dataclass
class AlarmBooleanWriteSummary:
    display: str
    values: set[bool] = field(default_factory=_empty_bool_values)


def collect_alarm_boolean_writes(
    modulecode: ModuleCode,
    env: dict[str, Variable],
) -> dict[str, AlarmBooleanWriteSummary]:
    writes: dict[str, AlarmBooleanWriteSummary] = {}
    for statement in iter_modulecode_statements(modulecode):
        collect_boolean_writes(statement, env, writes)
    return writes


def collect_boolean_literal_writes(
    modulecode: ModuleCode | None,
    env: dict[str, Variable],
) -> dict[str, AlarmBooleanWriteSummary]:
    """Every boolean literal write, whatever the target is named."""
    writes: dict[str, AlarmBooleanWriteSummary] = {}
    for statement in iter_modulecode_statements(modulecode) if modulecode is not None else ():
        collect_boolean_writes(statement, env, writes, alarm_only=False)
    return writes


def iter_modulecode_statements(modulecode: ModuleCode) -> list[CodeItem]:
    statements: list[CodeItem] = []
    for equation in modulecode.equationblocks or []:
        statements.extend(equation.code or [])
    for sequence in modulecode.sequences or []:
        statements.extend(iter_sequence_statements(sequence))
    return statements


def iter_sequence_statements(sequence: Sequence) -> list[CodeItem]:
    statements: list[CodeItem] = []
    for node in sequence.code or []:
        statements.extend(iter_sequence_node_statements(node))
    return statements


def iter_sequence_node_statements(node: SFCBodyItem) -> list[CodeItem]:
    if isinstance(node, SFCStep):
        return [*(node.code.enter or []), *(node.code.active or []), *(node.code.exit or [])]
    if isinstance(node, SFCAlternative | SFCParallel):
        branch_statements: list[CodeItem] = []
        for branch in node.branches or []:
            for child in branch:
                branch_statements.extend(iter_sequence_node_statements(child))
        return branch_statements
    if isinstance(node, SFCSubsequence | SFCTransitionSub):
        nested_statements: list[CodeItem] = []
        for child in node.body or []:
            nested_statements.extend(iter_sequence_node_statements(child))
        return nested_statements
    return []


def collect_boolean_writes(
    obj: CodeItem | SLExpression | None,
    env: dict[str, Variable],
    writes: dict[str, AlarmBooleanWriteSummary],
    *,
    alarm_only: bool = True,
) -> None:
    if obj is None:
        return

    if isinstance(obj, Assignment):
        record_boolean_write(obj.target, obj.value, env, writes, alarm_only=alarm_only)
        collect_boolean_writes(obj.value, env, writes, alarm_only=alarm_only)
        return

    if isinstance(obj, FuncCallStmt):
        call = obj.call
        if identifier_key(call.name) == _SET_BOOLEAN_VALUE and len(call.args) >= 2:
            record_boolean_write(call.args[0], call.args[1], env, writes, alarm_only=alarm_only)
        for argument in call.args:
            collect_boolean_writes(argument, env, writes, alarm_only=alarm_only)
        return

    if isinstance(obj, IfStmt):
        for condition, branch_statements in obj.branches:
            collect_boolean_writes(condition, env, writes, alarm_only=alarm_only)
            for statement in branch_statements:
                collect_boolean_writes(statement, env, writes, alarm_only=alarm_only)
        for statement in obj.else_block or ():
            collect_boolean_writes(statement, env, writes, alarm_only=alarm_only)


def record_boolean_write(
    target: SLExpression,
    expr: SLExpression,
    env: dict[str, Variable],
    writes: dict[str, AlarmBooleanWriteSummary],
    *,
    alarm_only: bool = True,
) -> None:
    target_ref = varname_full(target)
    if not target_ref:
        return
    if alarm_only and not looks_like_alarm_reference(target_ref, env):
        return
    bool_value = as_bool_literal(expr)
    if bool_value is None:
        return

    entry = writes.setdefault(
        identifier_key(target_ref),
        AlarmBooleanWriteSummary(display=target_ref),
    )
    entry.values.add(bool_value)


def looks_like_alarm_reference(
    target_ref: str,
    env: dict[str, Variable],
) -> bool:
    base_name = target_ref.split(".", 1)[0]
    variable = env.get(identifier_key(base_name))
    if variable is None:
        return False
    datatype_text = identifier_key(variable.datatype_text)
    if datatype_text != _BOOLEAN_TYPE_KEY:
        return False
    return _ALARM_TOKEN in identifier_key(target_ref)


def as_bool_literal(expr: SLExpression) -> bool | None:
    if isinstance(expr, bool):
        return expr
    return None


__all__ = [
    "AlarmBooleanWriteSummary",
    "as_bool_literal",
    "collect_alarm_boolean_writes",
    "collect_boolean_literal_writes",
    "collect_boolean_writes",
    "iter_modulecode_statements",
    "iter_sequence_node_statements",
    "iter_sequence_statements",
    "looks_like_alarm_reference",
    "record_boolean_write",
]

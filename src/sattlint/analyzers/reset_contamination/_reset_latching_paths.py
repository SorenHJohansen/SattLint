"""Path-state helpers for boolean latch detection."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from sattlint.parser_api import (
    Assignment,
    CodeItem,
    FuncCallStmt,
    IfStmt,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    Variable,
    VarRef,
)

from ...utils.casefolding import identifier_key
from ..shared.ast_node_helpers import is_object_sequence
from ._reset_path_state import WriteKey, WriteMap

_SET_BOOLEAN_VALUE = identifier_key("setbooleanvalue")
_BOOLEAN_TYPE_KEY = identifier_key("boolean")


def _new_boolean_write_map() -> dict[WriteKey, tuple[Variable, str]]:
    return {}


@dataclass
class BooleanPathState:
    true_writes: dict[WriteKey, tuple[Variable, str]] = field(default_factory=_new_boolean_write_map)
    false_writes: dict[WriteKey, tuple[Variable, str]] = field(default_factory=_new_boolean_write_map)

    def clone(self) -> BooleanPathState:
        return BooleanPathState(
            true_writes=dict(self.true_writes),
            false_writes=dict(self.false_writes),
        )


def all_boolean_paths_cover_false(states: list[BooleanPathState], key: WriteKey) -> bool:
    return bool(states) and all(boolean_path_covers_false(state.false_writes, key) for state in states)


def boolean_path_covers_false(false_writes: WriteMap, key: WriteKey) -> bool:
    variable_key, _field_key = key
    return key in false_writes or (variable_key, "") in false_writes


def collect_boolean_stmt_block_paths(
    statements: Sequence[CodeItem],
    env: dict[str, Variable],
    states: list[BooleanPathState],
) -> list[BooleanPathState]:
    next_states = states
    for statement in statements:
        next_states = compact_boolean_path_states(collect_boolean_stmt_paths(statement, env, next_states))
    return next_states


def collect_boolean_stmt_paths(
    obj: object,
    env: dict[str, Variable],
    states: list[BooleanPathState],
) -> list[BooleanPathState]:
    if obj is None:
        return states

    if isinstance(obj, IfStmt):
        branch_states: list[BooleanPathState] = []
        for state in states:
            for _condition, branch_statements in obj.branches or []:
                branch_states.extend(
                    collect_boolean_stmt_block_paths(
                        list(branch_statements) or [],
                        env,
                        [state.clone()],
                    )
                )
            if obj.else_block:
                branch_states.extend(
                    collect_boolean_stmt_block_paths(
                        list(obj.else_block) or [],
                        env,
                        [state.clone()],
                    )
                )
            else:
                branch_states.append(state.clone())
        return compact_boolean_path_states(branch_states) or states

    if isinstance(obj, Assignment):
        assigned_states: list[BooleanPathState] = []
        for state in states:
            next_state = state.clone()
            record_boolean_assignment(obj.target, obj.value, env, next_state)
            assigned_states.append(next_state)
        return assigned_states or states

    if isinstance(obj, FuncCallStmt):
        call_states: list[BooleanPathState] = []
        for state in states:
            next_state = state.clone()
            record_boolean_function_call(obj.call.name, list(obj.call.args), env, next_state)
            call_states.append(next_state)
        return call_states or states

    if is_object_sequence(obj):
        next_states = states
        for item in obj:
            next_states = collect_boolean_stmt_paths(item, env, next_states)
        return next_states

    return states


def collect_boolean_seq_block_paths(
    nodes: Sequence[SFCBodyItem],
    env: dict[str, Variable],
    states: list[BooleanPathState],
) -> list[BooleanPathState]:
    next_states = states
    for node in nodes:
        next_states = compact_boolean_path_states(collect_boolean_seq_node_paths(node, env, next_states))
    return next_states


def collect_boolean_seq_node_paths(
    node: object,
    env: dict[str, Variable],
    states: list[BooleanPathState],
) -> list[BooleanPathState]:
    if isinstance(node, SFCStep):
        next_states = collect_boolean_stmt_block_paths(node.code.enter or [], env, states)
        next_states = collect_boolean_stmt_block_paths(node.code.active or [], env, next_states)
        return collect_boolean_stmt_block_paths(node.code.exit or [], env, next_states)

    if isinstance(node, SFCTransition):
        return states

    if isinstance(node, SFCAlternative):
        if not node.branches:
            return states
        alternative_states: list[BooleanPathState] = []
        for state in states:
            for branch in node.branches or []:
                alternative_states.extend(
                    collect_boolean_seq_block_paths(
                        branch or [],
                        env,
                        [state.clone()],
                    )
                )
        return compact_boolean_path_states(alternative_states) or states

    if isinstance(node, SFCParallel):
        if not node.branches:
            return states
        parallel_states: list[BooleanPathState] = []
        for state in states:
            branch_results = [
                collect_boolean_seq_block_paths(
                    branch or [],
                    env,
                    [state.clone()],
                )
                for branch in node.branches or []
            ]
            parallel_states.extend(merge_boolean_parallel_branch_results(branch_results))
        return parallel_states or states

    if isinstance(node, SFCSubsequence | SFCTransitionSub):
        return collect_boolean_seq_block_paths(node.body or [], env, states)

    return states


_LATCH_FRONTIER_LIMIT = 64


def _boolean_write_fingerprint(
    bucket: dict[WriteKey, tuple[Variable, str]],
) -> tuple[tuple[WriteKey, str, str], ...]:
    return tuple(sorted((key, identifier_key(entry[0].name), entry[1]) for key, entry in bucket.items()))


def _boolean_state_fingerprint(
    state: BooleanPathState,
) -> tuple[tuple[tuple[WriteKey, str, str], ...], tuple[tuple[WriteKey, str, str], ...]]:
    return (
        _boolean_write_fingerprint(state.true_writes),
        _boolean_write_fingerprint(state.false_writes),
    )


def compact_boolean_path_states(
    states: list[BooleanPathState],
    *,
    limit: int = _LATCH_FRONTIER_LIMIT,
) -> list[BooleanPathState]:
    if len(states) <= 1:
        return states

    distinct: dict[
        tuple[tuple[tuple[WriteKey, str, str], ...], tuple[tuple[WriteKey, str, str], ...]],
        BooleanPathState,
    ] = {}
    for state in states:
        distinct.setdefault(_boolean_state_fingerprint(state), state)

    exact_states = list(distinct.values())
    if len(exact_states) <= limit:
        return exact_states

    # A fan-out of this size is unusual. Collapsing the frontier keeps the
    # analysis bounded. A true write is a may fact: it survives if any path
    # writes it. A false write is a must fact: it survives only if every path
    # writes it, otherwise a genuine latch on another path would be hidden.
    merged = BooleanPathState(true_writes={}, false_writes=dict(exact_states[0].false_writes))
    for state in exact_states:
        merged.true_writes.update(state.true_writes)
        merged.false_writes = {key: entry for key, entry in merged.false_writes.items() if key in state.false_writes}
    return [merged]


def merge_boolean_parallel_branch_results(
    branch_results: list[list[BooleanPathState]],
    *,
    limit: int = _LATCH_FRONTIER_LIMIT,
) -> list[BooleanPathState]:
    if not branch_results:
        return []

    frontier = compact_boolean_path_states(branch_results[0], limit=limit)
    for branch in branch_results[1:]:
        branch_frontier = compact_boolean_path_states(branch, limit=limit)
        next_frontier: list[BooleanPathState] = []
        for left in frontier:
            for right in branch_frontier:
                merged = left.clone()
                merged.true_writes.update(right.true_writes)
                merged.false_writes.update(right.false_writes)
                next_frontier.append(merged)
        frontier = compact_boolean_path_states(next_frontier, limit=limit)
        if not frontier:
            break
    return frontier


def record_boolean_assignment(
    target: object,
    expr: object,
    env: dict[str, Variable],
    state: BooleanPathState,
) -> None:
    bool_value = literal_boolean(expr)
    if bool_value is None:
        clear_boolean_write(target, env, state)
        return
    if bool_value:
        _record_and_clear_opposite(target, env, state.true_writes, state.false_writes)
    else:
        _record_and_clear_opposite(target, env, state.false_writes, state.true_writes)


def _record_and_clear_opposite(
    target: object,
    env: dict[str, Variable],
    bucket: WriteMap,
    opposite: WriteMap,
) -> None:
    key = record_boolean_write(target, env, bucket)
    if key is not None:
        opposite.pop(key, None)


def clear_boolean_write(target: object, env: dict[str, Variable], state: BooleanPathState) -> None:
    """Forget both verdicts for a non-literal write, so a prior fact cannot win."""
    key = boolean_write_key(target, env)
    if key is None:
        return
    state.true_writes.pop(key, None)
    state.false_writes.pop(key, None)


def record_boolean_function_call(
    function_name: str,
    args: Sequence[object],
    env: dict[str, Variable],
    state: BooleanPathState,
) -> None:
    if identifier_key(function_name) != _SET_BOOLEAN_VALUE or len(args) < 2:
        return
    bool_value = literal_boolean(args[1])
    if bool_value is None:
        clear_boolean_write(args[0], env, state)
        return
    if bool_value:
        _record_and_clear_opposite(args[0], env, state.true_writes, state.false_writes)
    else:
        _record_and_clear_opposite(args[0], env, state.false_writes, state.true_writes)


def literal_boolean(expr: object) -> bool | None:
    if isinstance(expr, bool):
        return expr
    return None


def _as_var_ref(target: object) -> VarRef | None:
    return target if isinstance(target, VarRef) else None


def boolean_write_key(target: object, env: dict[str, Variable]) -> WriteKey | None:
    var_ref = _as_var_ref(target)
    if var_ref is None:
        return None
    full_ref = var_ref.name
    if not full_ref:
        return None
    base, field_path = split_var_ref(full_ref)
    if not base:
        return None
    variable = env.get(identifier_key(base))
    if variable is None:
        return None
    if not field_path and identifier_key(variable.datatype_text) != _BOOLEAN_TYPE_KEY:
        return None
    return (identifier_key(variable.name), identifier_key(field_path))


def record_boolean_write(target: object, env: dict[str, Variable], out: WriteMap) -> WriteKey | None:
    var_ref = _as_var_ref(target)
    if var_ref is None:
        return None
    key = boolean_write_key(var_ref, env)
    if key is None:
        return None
    base, field_path = split_var_ref(var_ref.name)
    variable = env.get(identifier_key(base))
    if variable is None:  # pragma: no cover - boolean_write_key already resolved it
        return None
    out[key] = (variable, field_path)
    return key


def split_var_ref(var_ref: str) -> tuple[str, str]:
    if not var_ref:
        return "", ""
    base, _, field_path = var_ref.partition(".")
    return base, field_path


__all__ = [
    "BooleanPathState",
    "all_boolean_paths_cover_false",
    "boolean_path_covers_false",
    "boolean_write_key",
    "clear_boolean_write",
    "collect_boolean_seq_block_paths",
    "collect_boolean_seq_node_paths",
    "collect_boolean_stmt_block_paths",
    "collect_boolean_stmt_paths",
    "compact_boolean_path_states",
    "literal_boolean",
    "merge_boolean_parallel_branch_results",
    "record_boolean_assignment",
    "record_boolean_function_call",
    "record_boolean_write",
]

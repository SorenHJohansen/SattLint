# pyright: reportUnusedFunction=false

"""SFC guard normalization and transition logic analysis."""

from __future__ import annotations

from collections.abc import Sequence as SequenceABC
from typing import TypedDict

from sattlint.parser_api import (
    BasePicture,
    CodeComment,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    format_expr,
)

from ...resolution.paths import CanonicalPath
from ...utils.casefolding import identifier_key
from ..framework import AnalysisSharedArtifacts, Issue, iter_modulecodes_shared
from ..shared.ast_node_helpers import is_object_sequence, is_object_tuple
from ..shared.target_origin import TargetOriginFilter

GuardLiteral = bool | int | float | str


class _DuplicateTransition(TypedDict):
    name: str
    condition: str
    normalized_guard: str


def _tuple_parts(value: object) -> tuple[object, ...] | None:
    if is_object_tuple(value):
        return value
    return None


def _iter_values(value: object) -> list[object]:
    if is_object_sequence(value):
        return value if isinstance(value, list) else list(value)
    return []


def paths_conflict(a: CanonicalPath, b: CanonicalPath) -> bool:
    a_key = a.key()
    b_key = b.key()
    if len(a_key) <= len(b_key):
        return b_key[: len(a_key)] == a_key
    return a_key[: len(b_key)] == b_key


def conflict_rep(a: CanonicalPath, b: CanonicalPath) -> CanonicalPath:
    if len(a.segments) <= len(b.segments):
        return a
    return b


def _expr_text(expr: object) -> str:
    return " ".join(format_expr(expr).split())


def _signature_sort_key(signature: object) -> str:
    return repr(signature)


def _invert_compare_operator(operator: str) -> str:
    return {
        "<": ">",
        ">": "<",
        "<=": ">=",
        ">=": "<=",
    }.get(operator, operator)


def _signature_literal_value(signature: object) -> GuardLiteral | None:
    parts = _tuple_parts(signature)
    if parts is None or len(parts) != 2:
        return None
    tag = parts[0]
    value = parts[1]
    if tag in {"bool", "int", "float", "str"} and isinstance(value, bool | int | float | str):
        return value
    return None


def _compare_literal_values(
    left: bool | int | float | str,
    operator: str,
    right: bool | int | float | str,
) -> bool | None:
    try:
        if operator == "==":
            return left == right
        if operator == "<>":
            return left != right
        if operator == "<":
            return left < right  # type: ignore[operator]
        if operator == ">":
            return left > right  # type: ignore[operator]
        if operator == "<=":
            return left <= right  # type: ignore[operator]
        if operator == ">=":
            return left >= right  # type: ignore[operator]
    except TypeError:
        return None
    return None


def _complement_signature(signature: object) -> object:
    if signature == ("bool", True):
        return ("bool", False)
    if signature == ("bool", False):
        return ("bool", True)
    parts = _tuple_parts(signature)
    if parts:
        tag = parts[0]
        if tag == "not" and len(parts) == 2:
            return parts[1]
        if tag == "compare" and len(parts) == 4:
            operator = parts[1]
            left = parts[2]
            right = parts[3]
            if not isinstance(operator, str):
                return ("not", signature)
            if operator == "==":
                return ("compare", "<>", left, right)
            if operator == "<>":
                return ("compare", "==", left, right)
            if operator == "<":
                return ("compare", ">=", left, right)
            if operator == ">":
                return ("compare", "<=", left, right)
            if operator == "<=":
                return ("compare", ">", left, right)
            if operator == ">=":
                return ("compare", "<", left, right)
    return ("not", signature)


def _normalize_logical_guard(kind: str, parts: list[object]) -> object:
    flattened: list[object] = []
    for part in parts:
        part_tuple = _tuple_parts(part)
        if part_tuple is not None and len(part_tuple) == 2 and part_tuple[0] == kind:
            flattened.extend(_iter_values(part_tuple[1]))
        else:
            flattened.append(part)

    if kind == "and":
        if any(part == ("bool", False) for part in flattened):
            return ("bool", False)
        flattened = [part for part in flattened if part != ("bool", True)]
    else:
        if any(part == ("bool", True) for part in flattened):
            return ("bool", True)
        flattened = [part for part in flattened if part != ("bool", False)]

    normalized: list[object] = []
    seen: set[str] = set()
    for part in flattened:
        complement = _complement_signature(part)
        if repr(complement) in seen:
            return ("bool", False) if kind == "and" else ("bool", True)
        part_key = repr(part)
        if part_key in seen:
            continue
        seen.add(part_key)
        normalized.append(part)

    if not normalized:
        return ("bool", True) if kind == "and" else ("bool", False)
    if len(normalized) == 1:
        return normalized[0]

    normalized.sort(key=_signature_sort_key)
    return (kind, tuple(normalized))


def _normalize_compare_guard(left: object, operator: str, right: object) -> object:
    left_signature = _normalize_guard_signature(left)
    right_signature = _normalize_guard_signature(right)

    left_literal = _signature_literal_value(left_signature)
    right_literal = _signature_literal_value(right_signature)
    if left_literal is not None and right_literal is not None:
        folded = _compare_literal_values(left_literal, operator, right_literal)
        if folded is not None:
            return ("bool", folded)

    if left_signature == right_signature:
        if operator in {"==", "<=", ">="}:
            return ("bool", True)
        if operator in {"<>", "<", ">"}:
            return ("bool", False)

    normalized_operator = operator
    if operator in {"==", "<>"}:
        ordered = sorted([left_signature, right_signature], key=_signature_sort_key)
        left_signature, right_signature = ordered
    elif _signature_sort_key(left_signature) > _signature_sort_key(right_signature):
        left_signature, right_signature = right_signature, left_signature
        normalized_operator = _invert_compare_operator(operator)

    return ("compare", normalized_operator, left_signature, right_signature)


def _normalize_guard_signature(expr: object) -> object:
    from sattlint.parser_api import BoolOp, Compare, NotOp, VarRef  # noqa: PLC0415

    if isinstance(expr, bool):
        return ("bool", expr)
    if isinstance(expr, int) and not isinstance(expr, bool):
        return ("int", int(expr))
    if isinstance(expr, float):
        return ("float", float(expr))
    if isinstance(expr, str):
        return ("str", expr)

    if isinstance(expr, VarRef):
        full_name = expr.name
        state_access = getattr(expr, "state", None)
        if full_name:
            if isinstance(state_access, str) and state_access:
                return ("var", identifier_key(full_name), state_access.casefold())
            return ("var", identifier_key(full_name))
        return ("text", _expr_text(expr).casefold())

    if isinstance(expr, Compare):
        return _normalize_compare_guard(expr.left, expr.op, expr.right)

    if isinstance(expr, NotOp):
        return _complement_signature(_normalize_guard_signature(expr.operand))

    if isinstance(expr, BoolOp):
        logical_kind = "and" if expr.op == "AND" else "or"
        return _normalize_logical_guard(
            logical_kind,
            [_normalize_guard_signature(part) for part in expr.operands],
        )

    return ("text", _expr_text(expr).casefold())


def _leading_transition(branch: SequenceABC[SFCBodyItem]) -> SFCTransition | None:
    """The entry transition of an alternative branch, if it starts with one."""
    for node in branch:
        if isinstance(node, CodeComment):
            continue
        return node if isinstance(node, SFCTransition) else None
    return None


def _collect_transition_logic_issues(
    base_picture: BasePicture,
    *,
    moduletype_filter: TargetOriginFilter | None = None,
    shared_artifacts: AnalysisSharedArtifacts | None = None,
) -> list[Issue]:
    issues: list[Issue] = []

    def inspect_alternative(
        alternative: SFCAlternative,
        module_path: list[str],
        sequence_name: str,
        branch_path: tuple[int, ...],
    ) -> None:
        duplicate_groups: dict[str, list[tuple[int, _DuplicateTransition]]] = {}
        for branch_index, branch in enumerate(alternative.branches or []):
            transition = _leading_transition(branch)
            if transition is None:
                continue
            signature = _normalize_guard_signature(transition.condition)
            entry = _DuplicateTransition(
                name=transition.name or f"<unnamed branch {branch_index + 1}>",
                condition=_expr_text(transition.condition),
                normalized_guard=repr(signature),
            )
            duplicate_groups.setdefault(repr(signature), []).append((branch_index, entry))

        for duplicates in duplicate_groups.values():
            if len(duplicates) < 2:
                continue
            transition_names = [item["name"] for _branch_index, item in duplicates]
            branch_indices = [branch_index for branch_index, _item in duplicates]
            issues.append(
                Issue(
                    kind="sfc_duplicate_transition_guard",
                    message=(
                        f"Sequence {sequence_name!r}{_format_branch_path(branch_path)} has sibling alternative branches "
                        f"with equivalent entry guards: {', '.join(repr(name) for name in transition_names)}."
                    ),
                    module_path=module_path.copy(),
                    data={
                        "sequence": sequence_name,
                        "branch_path": list(branch_path),
                        "branch_indices": [index + 1 for index in branch_indices],
                        "transition_names": transition_names,
                        "conditions": [item["condition"] for _branch_index, item in duplicates],
                        "normalized_guard": duplicates[0][1]["normalized_guard"],
                        "site": f"SQ:{sequence_name}{_format_branch_path(branch_path)}",
                        "context": " OR ".join(item["condition"] for _branch_index, item in duplicates),
                    },
                )
            )

    def inspect_nodes(
        nodes: SequenceABC[SFCBodyItem] | None,
        module_path: list[str],
        sequence_name: str,
        branch_path: tuple[int, ...] = (),
    ) -> None:
        for node in nodes or []:
            if isinstance(node, SFCAlternative):
                inspect_alternative(node, module_path, sequence_name, branch_path)
                for branch_index, branch in enumerate(node.branches or []):
                    inspect_nodes(branch, module_path, sequence_name, (*branch_path, branch_index))
                continue

            if isinstance(node, SFCParallel):
                for branch_index, branch in enumerate(node.branches or []):
                    inspect_nodes(branch, module_path, sequence_name, (*branch_path, branch_index))
                continue

            if isinstance(node, SFCSubsequence | SFCTransitionSub):
                inspect_nodes(node.body, module_path, sequence_name, branch_path)

    for module_path, modulecode in iter_modulecodes_shared(
        base_picture,
        shared_artifacts=shared_artifacts,
        moduletype_filter=moduletype_filter,
    ):
        if modulecode is None:
            continue
        for sequence in modulecode.sequences or []:
            inspect_nodes(sequence.code, module_path, sequence.name or "")

    return issues


def _format_branch_path(branch_path: tuple[int, ...]) -> str:
    if not branch_path:
        return ""
    return " branch " + ".".join(str(index + 1) for index in branch_path)

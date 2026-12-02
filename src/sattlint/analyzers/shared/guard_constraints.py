"""Conservative guard facts extracted from branch conditions.

A guard fact states one simple requirement a branch condition places on a
symbol, such as ``Mode == 1``. Two branches whose guard facts constrain the
same symbol with disjoint values cannot both run in one scan, so write sites
inside them cannot lose one another's value.

The extractor understands comparisons against literals, their negated forms,
and conjunctions of those. A disjunction proves nothing about a single branch,
so it contributes no facts, and an unrecognized expression contributes none
either. No facts means no proof, which keeps the result conservative.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from sattlint.parser_api import BoolOp, Compare, NotOp, SLExpression, VarRef

type GuardOperator = Literal["==", "!=", "<", "<=", ">", ">="]
type GuardValue = bool | int | float | str
type GuardSymbolResolver = Callable[[SLExpression], tuple[str, ...] | None]

_OPERATOR_ALIASES: dict[str, GuardOperator] = {
    "=": "==",
    "==": "==",
    "<>": "!=",
    "!=": "!=",
    "<": "<",
    "<=": "<=",
    ">": ">",
    ">=": ">=",
}

_NEGATED_OPERATORS: dict[GuardOperator, GuardOperator] = {
    "==": "!=",
    "!=": "==",
    "<": ">=",
    "<=": ">",
    ">": "<=",
    ">=": "<",
}

_INVERTED_OPERATORS: dict[GuardOperator, GuardOperator] = {
    "<": ">",
    "<=": ">=",
    ">": "<",
    ">=": "<=",
}


@dataclass(frozen=True, slots=True)
class GuardConstraint:
    """One simple requirement a branch condition places on a symbol.

    ``symbol`` is an identifier-key path, ``operator`` describes how the
    symbol is constrained, and ``value`` is the literal it is compared with.
    A bare boolean reference is expressed as ``== True`` or ``== False``.
    """

    symbol: tuple[str, ...]
    operator: GuardOperator
    value: GuardValue


def extract_guard_constraints(
    condition: SLExpression,
    resolve_symbol: GuardSymbolResolver,
    *,
    negated: bool = False,
) -> frozenset[GuardConstraint]:
    """Return the constraints ``condition`` proves when it holds.

    ``negated`` asks for the constraints that hold when the condition is
    false, which describes an else branch. Disjunctions always return no
    facts: a true disjunction does not say which operand holds, and a false
    one is a conjunction the simple form does not model either.
    """
    if isinstance(condition, NotOp):
        return extract_guard_constraints(condition.operand, resolve_symbol, negated=not negated)

    if isinstance(condition, BoolOp):
        if condition.op != "AND" or negated:
            return frozenset()
        facts: set[GuardConstraint] = set()
        for operand in condition.operands:
            facts.update(extract_guard_constraints(operand, resolve_symbol, negated=negated))
        return frozenset(facts)

    if isinstance(condition, Compare):
        constraint = _compare_constraint(condition, resolve_symbol, negated=negated)
        return frozenset() if constraint is None else frozenset({constraint})

    if isinstance(condition, VarRef):
        symbol = _guard_symbol(condition, resolve_symbol)
        if symbol is None:
            return frozenset()
        return frozenset({GuardConstraint(symbol=symbol, operator="==", value=not negated)})

    return frozenset()


def guard_sets_are_exclusive(
    left: frozenset[GuardConstraint],
    right: frozenset[GuardConstraint],
) -> bool:
    """Whether the two guard sets cannot both hold in the same scan."""
    return any(
        left_constraint.symbol == right_constraint.symbol
        and _constraints_are_disjoint(left_constraint, right_constraint)
        for left_constraint in left
        for right_constraint in right
    )


def _compare_constraint(
    condition: Compare,
    resolve_symbol: GuardSymbolResolver,
    *,
    negated: bool,
) -> GuardConstraint | None:
    operator = _OPERATOR_ALIASES.get(condition.op)
    if operator is None:
        return None

    left_symbol = _guard_symbol(condition.left, resolve_symbol)
    right_symbol = _guard_symbol(condition.right, resolve_symbol)
    left_value = _literal_value(condition.left)
    right_value = _literal_value(condition.right)

    if left_symbol is not None and right_symbol is None and right_value is not None:
        symbol = left_symbol
        value = right_value
    elif right_symbol is not None and left_symbol is None and left_value is not None:
        symbol = right_symbol
        value = left_value
        operator = _INVERTED_OPERATORS.get(operator, operator)
    else:
        return None

    if negated:
        operator = _NEGATED_OPERATORS[operator]
    return GuardConstraint(symbol=symbol, operator=operator, value=value)


def _guard_symbol(expr: SLExpression, resolve_symbol: GuardSymbolResolver) -> tuple[str, ...] | None:
    # A state-qualified read observes the previous scan, so a guard on it says
    # nothing about the current value the branch would act on.
    if isinstance(expr, VarRef) and expr.state is not None:
        return None
    return resolve_symbol(expr)


def _literal_value(expr: SLExpression) -> GuardValue | None:
    # bool is an int subclass, so it has to be recognized before the numeric
    # literals to keep True and 1 distinguishable where that matters.
    if isinstance(expr, bool):
        return expr
    if isinstance(expr, int | float | str):
        return expr
    return None


def _constraints_are_disjoint(left: GuardConstraint, right: GuardConstraint) -> bool:
    if left.operator == "==" and right.operator == "==":
        return not _values_equal(left.value, right.value)

    if {left.operator, right.operator} == {"==", "!="}:
        return _values_equal(left.value, right.value)

    # Two inequality constraints never contradict on their own: a third value
    # can satisfy both.
    return _complementary_comparisons(left, right)


def _complementary_comparisons(left: GuardConstraint, right: GuardConstraint) -> bool:
    operators = {left.operator, right.operator}
    if operators == {"<", ">="} or operators == {"<=", ">"}:
        return _values_equal(left.value, right.value)
    return False


def _values_equal(left: GuardValue, right: GuardValue) -> bool:
    return left == right


__all__ = [
    "GuardConstraint",
    "GuardOperator",
    "GuardSymbolResolver",
    "GuardValue",
    "extract_guard_constraints",
    "guard_sets_are_exclusive",
]

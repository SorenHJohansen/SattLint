"""Unit coverage for the conservative guard fact extractor."""

from __future__ import annotations

import pytest
from sattline_parser.models.expressions import BoolOp, Compare, NotOp, SLExpression, VarRef

from sattlint.analyzers.shared.guard_constraints import (
    GuardConstraint,
    GuardOperator,
    extract_guard_constraints,
    guard_sets_are_exclusive,
)
from sattlint.utils.casefolding import identifier_key


def _resolve(expr: SLExpression) -> tuple[str, ...] | None:
    if isinstance(expr, VarRef) and expr.state is None:
        return tuple(identifier_key(segment) for segment in expr.name.split("."))
    return None


def _key(name: str) -> str:
    return identifier_key(name)


def _facts(condition: SLExpression, *, negated: bool = False) -> frozenset[GuardConstraint]:
    return extract_guard_constraints(condition, _resolve, negated=negated)


def _compare(left: SLExpression, operator: str, right: SLExpression) -> Compare:
    return Compare(left=left, op=operator, right=right)


@pytest.mark.parametrize(
    ("operator", "expected_operator"),
    [("==", "=="), ("=", "=="), ("<>", "!="), ("!=", "!="), ("<", "<"), ("<=", "<="), (">", ">"), (">=", ">=")],
)
def test_comparison_operator_spellings_are_normalized(
    operator: str,
    expected_operator: GuardOperator,
) -> None:
    facts = _facts(_compare(VarRef(name="Mode"), operator, 1))

    assert facts == frozenset({GuardConstraint((_key("Mode"),), expected_operator, 1)})


def test_a_boolean_literal_is_kept_as_a_boolean() -> None:
    facts = _facts(_compare(VarRef(name="Ready"), "==", True))

    assert facts == frozenset({GuardConstraint((_key("Ready"),), "==", True)})


def test_a_literal_on_the_left_inverts_the_operator() -> None:
    facts = _facts(_compare(3, "<", VarRef(name="Mode")))

    assert facts == frozenset({GuardConstraint((_key("Mode"),), ">", 3)})


def test_a_bare_reference_states_the_value_it_must_have() -> None:
    assert _facts(VarRef(name="Ready")) == frozenset({GuardConstraint((_key("Ready"),), "==", True)})
    assert _facts(VarRef(name="Ready"), negated=True) == frozenset({GuardConstraint((_key("Ready"),), "==", False)})


def test_not_toggles_the_constraint() -> None:
    facts = _facts(NotOp(operand=_compare(VarRef(name="Mode"), "==", 1)))

    assert facts == frozenset({GuardConstraint((_key("Mode"),), "!=", 1)})


def test_a_negated_comparison_inverts_its_operator() -> None:
    facts = _facts(_compare(VarRef(name="Mode"), "<", 1), negated=True)

    assert facts == frozenset({GuardConstraint((_key("Mode"),), ">=", 1)})


def test_a_conjunction_contributes_every_operand() -> None:
    condition = BoolOp(
        op="AND",
        operands=(_compare(VarRef(name="Mode"), "==", 1), _compare(VarRef(name="Other"), "!=", 2)),
    )

    facts = _facts(condition)

    assert facts == frozenset(
        {
            GuardConstraint((_key("Mode"),), "==", 1),
            GuardConstraint((_key("Other"),), "!=", 2),
        }
    )


@pytest.mark.parametrize("negated", [False, True])
def test_a_disjunction_contributes_nothing(negated: bool) -> None:
    condition = BoolOp(
        op="OR",
        operands=(_compare(VarRef(name="Mode"), "==", 1), _compare(VarRef(name="Other"), "==", 2)),
    )

    assert _facts(condition, negated=negated) == frozenset()


def test_a_negated_conjunction_contributes_nothing() -> None:
    condition = BoolOp(
        op="AND",
        operands=(_compare(VarRef(name="Mode"), "==", 1), _compare(VarRef(name="Other"), "==", 2)),
    )

    assert _facts(condition, negated=True) == frozenset()


@pytest.mark.parametrize(
    "condition",
    [
        _compare(VarRef(name="Mode"), "==", VarRef(name="Other")),
        _compare(VarRef(name="Mode"), "?=", 1),
        _compare(Compare(left=VarRef(name="Mode"), op="<", right=3), "<", 5),
        VarRef(name="Mode", state="old"),
        1,
    ],
)
def test_an_unsupported_condition_contributes_nothing(condition: SLExpression) -> None:
    assert _facts(condition) == frozenset()


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (GuardConstraint((_key("Mode"),), "==", 1), GuardConstraint((_key("Mode"),), "==", 2)),
        (GuardConstraint((_key("Mode"),), "==", 1), GuardConstraint((_key("Mode"),), "!=", 1)),
        (GuardConstraint((_key("Mode"),), "<", 1), GuardConstraint((_key("Mode"),), ">=", 1)),
        (GuardConstraint((_key("Mode"),), "<=", 1), GuardConstraint((_key("Mode"),), ">", 1)),
    ],
)
def test_disjoint_guards_are_exclusive(left: GuardConstraint, right: GuardConstraint) -> None:
    assert guard_sets_are_exclusive(frozenset({left}), frozenset({right}))


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (GuardConstraint((_key("Mode"),), "==", 1), GuardConstraint((_key("Mode"),), "==", 1)),
        (GuardConstraint((_key("Mode"),), "==", 1), GuardConstraint((_key("Other"),), "==", 2)),
        (GuardConstraint((_key("Mode"),), "!=", 1), GuardConstraint((_key("Mode"),), "!=", 2)),
        (GuardConstraint((_key("Mode"),), "<", 1), GuardConstraint((_key("Mode"),), "<=", 1)),
        (GuardConstraint((_key("Mode"),), "==", True), GuardConstraint((_key("Mode"),), "==", 1)),
    ],
)
def test_compatible_guards_are_not_exclusive(left: GuardConstraint, right: GuardConstraint) -> None:
    assert not guard_sets_are_exclusive(frozenset({left}), frozenset({right}))


def test_an_empty_guard_set_is_never_exclusive() -> None:
    facts = frozenset({GuardConstraint((_key("Mode"),), "==", 1)})

    assert not guard_sets_are_exclusive(frozenset(), facts)
    assert not guard_sets_are_exclusive(facts, frozenset())

# pyright: reportPrivateUsage=false, reportUnusedClass=false
from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, cast

from sattlint.parser_api import SLExpression

from ...resolution.scope import ScopeContext
from ._dataflow_common import ConditionFact, ScalarValue
from ._dataflow_condition_expr import compare_left, compare_parts, is_compare

if TYPE_CHECKING:
    from . import DataflowAnalyzer


# A Protocol base lets each method annotate ``self`` with the concrete analyzer.
class _DataflowConditionFactsMixin(Protocol):
    def _facts_contradict(self: DataflowAnalyzer, facts: list[ConditionFact]) -> bool | None:
        if not facts:
            return None

        bool_truths: dict[tuple[str, ...], set[bool]] = {}
        equals: dict[tuple[str, ...], set[ScalarValue]] = {}
        not_equals: dict[tuple[str, ...], set[ScalarValue]] = {}

        for fact in facts:
            kind = fact[0]
            key = fact[1]
            if kind == "bool":
                bool_truths.setdefault(key, set()).add(cast(bool, fact[2]))
                continue

            operator, literal = cast(tuple[str, ScalarValue], fact[2])
            if operator == "==":
                equals.setdefault(key, set()).add(literal)
            elif operator == "<>":  # pragma: no branch - compare facts are only == or <>
                not_equals.setdefault(key, set()).add(literal)

        if any(len(values) > 1 for values in bool_truths.values()):
            return False

        for key, equal_values in equals.items():
            if len(equal_values) > 1:
                return False
            if any(value in not_equals.get(key, set()) for value in equal_values):
                return False

        return None

    def _facts_form_tautology(self: DataflowAnalyzer, facts: list[ConditionFact]) -> bool | None:
        if not facts:
            return None

        bool_truths: dict[tuple[str, ...], set[bool]] = {}
        equals: dict[tuple[str, ...], set[ScalarValue]] = {}
        not_equals: dict[tuple[str, ...], set[ScalarValue]] = {}

        for fact in facts:
            kind = fact[0]
            key = fact[1]
            if kind == "bool":
                bool_truths.setdefault(key, set()).add(cast(bool, fact[2]))
                continue

            operator, literal = cast(tuple[str, ScalarValue], fact[2])
            if operator == "==":
                equals.setdefault(key, set()).add(literal)
            elif operator == "<>":  # pragma: no branch - compare facts are only == or <>
                not_equals.setdefault(key, set()).add(literal)

        if any(len(values) > 1 for values in bool_truths.values()):
            return True

        for key, equal_values in equals.items():
            if any(value in not_equals.get(key, set()) for value in equal_values):
                return True

        return None

    def _self_compare_truth(
        self: DataflowAnalyzer,
        condition: SLExpression | None,
        context: ScopeContext,
    ) -> bool | None:
        if is_compare(condition):
            pairs = compare_parts(condition)
            left = compare_left(condition)
            if pairs is None or len(pairs) != 1 or left is None:
                return None
            operator, right = pairs[0]
            left_ref = self._resolve_ref(left, context)
            right_ref = self._resolve_ref(right, context)
            if left_ref is None or right_ref is None or left_ref.key != right_ref.key:
                return None
            if operator in ("==", "<=", ">="):
                return True
            if operator in ("<>", "<", ">"):
                return False
            return None

        return None

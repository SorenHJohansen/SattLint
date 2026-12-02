"""Chained comparison evaluation in the dataflow condition reader.

The grammar admits a single comparison operator, so a chain such as
``a < b < c`` never comes from source. A nested ``Compare`` node can still be
built directly, and every link has to hold for the chain to be true.
"""

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
    IntLiteral,
    ModuleCode,
    ModuleHeader,
    ScalarDatatype,
    Variable,
)
from sattline_parser.models.expressions import Assignment, Compare, VarRef

from sattlint.analyzers.dataflow import DataflowAnalyzer
from sattlint.analyzers.dataflow._dataflow_condition_expr import compare_parts


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _analyzer() -> tuple[DataflowAnalyzer, list[Variable]]:
    variables = [Variable(name=name, datatype=ScalarDatatype.INTEGER) for name in ("A", "B", "C")]
    base_picture = BasePicture(
        header=_hdr("Root"),
        localvariables=variables,
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )
    return DataflowAnalyzer(base_picture), variables


def _chain_truth(first: int, second: int, third: int) -> bool | None:
    analyzer, variables = _analyzer()
    context = analyzer.build_scope_context(
        variables,
        param_mappings={},
        module_path=["Root"],
        current_library=None,
        parent_context=None,
    )
    assignments: list[CodeItem] = [
        Assignment(target=_varref("A"), value=IntLiteral(first)),
        Assignment(target=_varref("B"), value=IntLiteral(second)),
        Assignment(target=_varref("C"), value=IntLiteral(third)),
    ]
    state = analyzer.analyze_block(
        assignments,
        context,
        ["Root"],
        analyzer.seed_state({}, ["Root"], variables),
    )
    chain = Compare(
        left=Compare(left=_varref("A"), op="<", right=_varref("B")),
        op="<",
        right=_varref("C"),
    )
    return analyzer.evaluate_condition(chain, context, ["Root"], state)


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ((1, 2, 3), True),
        ((3, 2, 1), False),
        ((1, 3, 2), False),
        ((3, 1, 2), False),
    ],
)
def test_chained_compare_requires_every_link(values: tuple[int, int, int], expected: bool) -> None:
    assert _chain_truth(*values) is expected


def test_a_right_nested_compare_is_not_treated_as_a_chain() -> None:
    """Only left-nested chains are supported; a right-nested compare is refused."""
    chain = Compare(
        left=_varref("A"),
        op="<",
        right=Compare(left=_varref("B"), op="<", right=_varref("C")),
    )

    assert compare_parts(chain) is None

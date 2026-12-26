"""Engine paths that keep the inference state model fully exercised."""

from __future__ import annotations

from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    CodeItem,
    Equation,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ScalarDatatype,
    Variable,
)
from sattline_parser.models.expressions import BinOp, FuncCall, FuncCallStmt, VarRef

from sattlint.analyzers.string_inference import ExactStringInferenceEngine
from sattlint.config.string_capacities import STANDARD_STRING_CAPACITIES


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _base_picture(*, variables: list[Variable], code: list[CodeItem]) -> BasePicture:
    equation = Equation(name="Main", position=(0.0, 0.0), size=(1.0, 1.0), code=code)
    return BasePicture(
        header=_hdr("Root"),
        name="Root",
        localvariables=variables,
        submodules=[],
        moduletype_defs=[],
        datatype_defs=[],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(equationblocks=[equation]),
    )


def test_a_string_value_assigned_to_a_non_string_scalar_updates_the_string_state() -> None:
    bp = _base_picture(
        variables=[Variable(name="Ratio", datatype=ScalarDatatype.REAL)],
        code=[Assignment(target=VarRef(name="Ratio"), value="text")],
    )

    result = ExactStringInferenceEngine(bp, capacities=STANDARD_STRING_CAPACITIES).infer(
        "Ratio",
        module_path=("Root",),
    )

    assert result.texts == ("text",)


def test_an_integer_subtraction_expression_is_evaluated() -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Count", datatype=ScalarDatatype.INTEGER, init_value=5),
            Variable(name="Offset", datatype=ScalarDatatype.INTEGER),
            Variable(name="Tag", datatype=ScalarDatatype.STRING, init_value="abcdef"),
        ],
        code=[
            Assignment(
                target=VarRef(name="Offset"),
                value=BinOp(left=VarRef(name="Count"), op="-", right=2),
            ),
            FuncCallStmt(call=FuncCall(name="SetStringPos", args=(VarRef(name="Tag"), VarRef(name="Offset")))),
        ],
    )

    result = ExactStringInferenceEngine(bp, capacities=STANDARD_STRING_CAPACITIES).infer(
        "Tag",
        module_path=("Root",),
    )

    assert result.cursor_positions == (3,)

"""Cross-module dead-overwrite coverage for the dataflow analyzer."""

from __future__ import annotations

from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    Equation,
    IntLiteral,
    ModuleCode,
    ModuleHeader,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import Assignment, VarRef

from sattlint.analyzers.dataflow import analyze_dataflow


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _child(name: str, value: int) -> SingleModule:
    return SingleModule(
        header=_hdr(name),
        moduledef=None,
        moduleparameters=[Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Write",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=VarRef(name="SharedValue"), value=IntLiteral(value))],
                )
            ],
            sequences=[],
        ),
        parametermappings=[
            ParameterMapping(
                target=VarRef(name="SharedValue"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=VarRef(name="SharedValue"),
                source_literal=None,
            )
        ],
    )


def test_equation_writes_in_two_submodules_are_a_dead_overwrite() -> None:
    """The later child write replaces the earlier one in the same scan."""
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER, init_value=0)],
        submodules=[_child("WriterA", 1), _child("WriterB", 2)],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        moduledef=None,
    )

    report = analyze_dataflow(bp)

    issues = [issue for issue in report.issues if issue.kind == "dataflow.dead_overwrite"]
    assert len(issues) == 1

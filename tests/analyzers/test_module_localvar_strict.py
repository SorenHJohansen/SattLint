"""Tests for strict module-path local variable analysis."""

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    Equation,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import Assignment, FuncCall, FuncCallStmt, VarRef

from tests.helpers.variable_usage_reporting import report_module_localvar_fields


def _varref(s: str) -> VarRef:
    return VarRef(name=s)


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def test_module_localvar_strict_path_and_case_insensitive():
    # Define datatype for field resolution
    dt_dv = DataType(
        name="ApplDvType",
        description=None,
        datecode=None,
        var_list=[Variable(name="AckText", datatype=ScalarDatatype.STRING)],
    )

    # Typedef from a library
    mt_appltank = ModuleTypeDef(
        name="ApplTank",
        origin_lib="ApplLib",
        localvariables=[Variable(name="Dv", datatype="ApplDvType")],
        moduleparameters=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="E1",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[
                        Assignment(target=_varref("Dv.AckText"), value="Hello"),
                    ],
                )
            ]
        ),
    )

    inst = ModuleTypeInstance(header=_hdr("Unit251A"), moduletype_name="ApplTank")
    startmaster = SingleModule(
        header=_hdr("StartMaster"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[inst],
        modulecode=None,
        parametermappings=[],
    )

    bp = BasePicture(
        header=_hdr("BasePicture"),
        datatype_defs=[dt_dv],
        moduletype_defs=[mt_appltank],
        localvariables=[],
        submodules=[startmaster],
        modulecode=None,
        moduledef=None,
    )

    report = report_module_localvar_fields(bp, "StartMaster.Unit251A", "Dv", debug=False)
    assert "Module type: ApplLib:ApplTank" in report
    assert "FIELD-LEVEL ACCESSES" in report
    assert "acktext" in report.lower()

    # Case-insensitive path + variable
    report2 = report_module_localvar_fields(bp, "startmaster.unit251a", "dv", debug=False)
    assert "FIELD-LEVEL ACCESSES" in report2


def test_module_localvar_strict_path_fails_loudly():
    bp = BasePicture(
        header=_hdr("BasePicture"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )

    with pytest.raises(ValueError):
        report_module_localvar_fields(bp, "StartMaster.Unit251A", "Dv", debug=False)


def test_module_localvar_alias_prefix_uses_source_fields_only():
    # Parent module owns Dv; child module parameter 'control' is mapped to Dv.empty.
    # The child writes control.Cmd, which should be reported as Dv.empty.cmd.
    # It must NOT show up as Dv.control.*
    empty_record = DataType(
        name="EmptyRecord",
        description=None,
        datecode=None,
        var_list=[Variable(name="Cmd", datatype=ScalarDatatype.STRING)],
    )
    dv_record = DataType(
        name="DvRecord",
        description=None,
        datecode=None,
        var_list=[Variable(name="empty", datatype="EmptyRecord")],
    )

    child = SingleModule(
        header=_hdr("Child"),
        moduledef=None,
        moduleparameters=[Variable(name="control", datatype="EmptyRecord")],
        localvariables=[],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="E1",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[
                        Assignment(target=_varref("control.Cmd"), value="1"),
                    ],
                )
            ]
        ),
        parametermappings=[
            ParameterMapping(
                target=_varref("control"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("Dv.empty"),
                source_literal=None,
            )
        ],
    )

    parent = SingleModule(
        header=_hdr("StartMaster"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[Variable(name="Dv", datatype="DvRecord")],
        submodules=[child],
        modulecode=None,
        parametermappings=[],
    )

    bp = BasePicture(
        header=_hdr("BasePicture"),
        datatype_defs=[empty_record, dv_record],
        moduletype_defs=[],
        localvariables=[],
        submodules=[parent],
        modulecode=None,
        moduledef=None,
    )

    report = report_module_localvar_fields(bp, "StartMaster", "Dv", debug=False)
    assert "Dv.empty.cmd" in report
    assert "Dv.control" not in report


def test_module_localvar_param_mapping_does_not_override_localvariable_same_name():
    # Regression: if a child module has both a parameter and a localvariable with the
    # same name, and the parameter is mapped from the parent, references to the local
    # must NOT be resolved through the mapping.
    #
    # This matches the reported case where DV.* inside a CIP/XDilute module was being
    # resolved to the parent's Dv (wrong type), producing "unknown field" warnings.

    dt_parent = DataType(
        name="ApplDvType",
        description=None,
        datecode=None,
        var_list=[Variable(name="AlarmText", datatype=ScalarDatatype.STRING)],
    )

    dt_child = DataType(
        name="DVType",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="Active", datatype=ScalarDatatype.BOOLEAN),
            Variable(name="DefaultComm", datatype=ScalarDatatype.STRING),
        ],
    )

    dt_inlet = DataType(
        name="InletType",
        description=None,
        datecode=None,
        var_list=[Variable(name="Destination", datatype=ScalarDatatype.STRING)],
    )

    child = SingleModule(
        header=_hdr("Child"),
        moduledef=None,
        moduleparameters=[Variable(name="DV", datatype="ApplDvType")],
        localvariables=[
            Variable(name="DV", datatype="DVType"),
            Variable(name="Inlet1", datatype="InletType"),
            Variable(name="si", datatype=ScalarDatatype.BOOLEAN),
        ],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="E1",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[
                        FuncCallStmt(
                            call=FuncCall(
                                name="InitVariable",
                                args=(_varref("DV.Active"), _varref("InitVar"), _varref("si")),
                            )
                        ),
                        FuncCallStmt(
                            call=FuncCall(
                                name="CopyVariable",
                                args=(_varref("DV.DefaultComm"), _varref("Inlet1.Destination"), _varref("si")),
                            )
                        ),
                    ],
                )
            ]
        ),
        parametermappings=[
            ParameterMapping(
                target=_varref("DV"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("Dv"),
                source_literal=None,
            )
        ],
    )

    parent = SingleModule(
        header=_hdr("StartMaster"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[Variable(name="Dv", datatype="ApplDvType")],
        submodules=[child],
        modulecode=None,
        parametermappings=[],
    )

    bp = BasePicture(
        header=_hdr("BasePicture"),
        datatype_defs=[dt_parent, dt_child, dt_inlet],
        moduletype_defs=[],
        localvariables=[],
        submodules=[parent],
        modulecode=None,
        moduledef=None,
    )

    report = report_module_localvar_fields(bp, "StartMaster", "Dv", debug=False, fail_loudly=False)
    # The analysis should not produce "unknown field" warnings from the child module's
    # local variable DV (those should not be resolved to parent Dv via mapping).
    assert "unknown field 'Active'" not in report
    assert "unknown field 'DefaultComm'" not in report

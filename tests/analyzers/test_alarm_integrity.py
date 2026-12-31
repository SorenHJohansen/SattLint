# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

from collections.abc import Callable
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    Equation,
    FrameModule,
    FuncCall,
    FuncCallStmt,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import VarRef

from sattlint.analyzers import alarm_integrity as alarm_integrity_module
from sattlint.analyzers.alarm_integrity import analyze_alarm_integrity
from sattlint.analyzers.framework import AnalysisContext, Issue
from sattlint.analyzers.registry import get_default_analyzers
from sattlint.parser_api import ContractMapping, MappingSourceKind
from sattlint.utils.casefolding import identifier_key


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _event_detector_typedef(*, with_default_priority: bool) -> ModuleTypeDef:
    severity = Variable(name="Severity", datatype=ScalarDatatype.INTEGER)
    if with_default_priority:
        severity = Variable(name="Severity", datatype=ScalarDatatype.INTEGER, init_value=2)
    return ModuleTypeDef(
        name="EventDetector1",
        moduleparameters=[
            Variable(name="Tag", datatype=ScalarDatatype.TAGSTRING),
            severity,
            Variable(name="Condition", datatype=ScalarDatatype.BOOLEAN),
        ],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )


def _detector_instance(name: str, tag: str, condition: str) -> ModuleTypeInstance:
    return ModuleTypeInstance(
        header=_hdr(name),
        moduletype_name="EventDetector1",
        parametermappings=[
            ParameterMapping(
                target=_varref("Tag"),
                source_type=MappingSource.VALUE,
                is_duration=False,
                is_source_global=False,
                source_literal=tag,
            ),
            ParameterMapping(
                target=_varref("Condition"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref(condition),
                source_literal=None,
            ),
        ],
    )


def test_alarm_integrity_detects_duplicate_tags_across_instances() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="CondA", datatype=ScalarDatatype.BOOLEAN),
            Variable(name="CondB", datatype=ScalarDatatype.BOOLEAN),
        ],
        moduletype_defs=[_event_detector_typedef(with_default_priority=True)],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("AlarmA"),
                moduletype_name="EventDetector1",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Tag"),
                        source_type=MappingSource.VALUE,
                        is_duration=False,
                        is_source_global=False,
                        source_literal="Unit.Temp.High",
                    ),
                    ParameterMapping(
                        target=_varref("Condition"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("CondA"),
                        source_literal=None,
                    ),
                ],
            ),
            ModuleTypeInstance(
                header=_hdr("AlarmB"),
                moduletype_name="EventDetector1",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Tag"),
                        source_type=MappingSource.VALUE,
                        is_duration=False,
                        is_source_global=False,
                        source_literal="Unit.Temp.High",
                    ),
                    ParameterMapping(
                        target=_varref("Condition"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("CondB"),
                        source_literal=None,
                    ),
                ],
            ),
        ],
        origin_file="Root.s",
    )

    report = analyze_alarm_integrity(bp)

    duplicate_tag_issues = [issue for issue in report.issues if issue.kind == "alarm.duplicate_tag"]
    assert len(duplicate_tag_issues) == 2
    assert all("Unit.Temp.High" in issue.message for issue in duplicate_tag_issues)


def test_alarm_integrity_detects_duplicate_tags_for_shared_root_owned_moduletype() -> None:
    """Two instances of one root-owned type share the tag check across a nested parent."""
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="CondA", datatype=ScalarDatatype.BOOLEAN),
            Variable(name="CondB", datatype=ScalarDatatype.BOOLEAN),
        ],
        moduletype_defs=[_event_detector_typedef(with_default_priority=True)],
        submodules=[
            SingleModule(
                header=_hdr("Parent"),
                submodules=[
                    _detector_instance("AlarmA", "Unit.Temp.High", "CondA"),
                    _detector_instance("AlarmB", "Unit.Temp.High", "CondB"),
                ],
            )
        ],
        origin_file="Root.s",
    )

    report = analyze_alarm_integrity(bp)

    duplicate_tag_issues = [issue for issue in report.issues if issue.kind == "alarm.duplicate_tag"]
    assert len(duplicate_tag_issues) == 2
    assert {tuple(issue.module_path or []) for issue in duplicate_tag_issues} == {
        ("Root", "Parent", "AlarmA"),
        ("Root", "Parent", "AlarmB"),
    }


def test_alarm_integrity_detects_duplicate_conditions_across_instances() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="SharedCondition", datatype=ScalarDatatype.BOOLEAN)],
        moduletype_defs=[_event_detector_typedef(with_default_priority=True)],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("AlarmA"),
                moduletype_name="EventDetector1",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Tag"),
                        source_type=MappingSource.VALUE,
                        is_duration=False,
                        is_source_global=False,
                        source_literal="Unit.Temp.High",
                    ),
                    ParameterMapping(
                        target=_varref("Condition"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("SharedCondition"),
                        source_literal=None,
                    ),
                ],
            ),
            ModuleTypeInstance(
                header=_hdr("AlarmB"),
                moduletype_name="EventDetector1",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Tag"),
                        source_type=MappingSource.VALUE,
                        is_duration=False,
                        is_source_global=False,
                        source_literal="Unit.Temp.Low",
                    ),
                    ParameterMapping(
                        target=_varref("Condition"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("SharedCondition"),
                        source_literal=None,
                    ),
                ],
            ),
        ],
        origin_file="Root.s",
    )

    report = analyze_alarm_integrity(bp)

    duplicate_condition_issues = [issue for issue in report.issues if issue.kind == "alarm.duplicate_condition"]
    assert len(duplicate_condition_issues) == 2
    assert all("SharedCondition" in issue.message for issue in duplicate_condition_issues)


def test_alarm_integrity_detects_never_cleared_alarm_variable() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="AlarmTrip", datatype=ScalarDatatype.BOOLEAN)],
        moduletype_defs=[_event_detector_typedef(with_default_priority=True)],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("AlarmA"),
                moduletype_name="EventDetector1",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Tag"),
                        source_type=MappingSource.VALUE,
                        is_duration=False,
                        is_source_global=False,
                        source_literal="TRIP",
                    ),
                    ParameterMapping(
                        target=_varref("Condition"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("AlarmTrip"),
                        source_literal=None,
                    ),
                ],
            )
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("AlarmTrip"), True)))],
                )
            ]
        ),
    )

    report = analyze_alarm_integrity(bp)

    never_cleared_issues = [issue for issue in report.issues if issue.kind == "alarm.never_cleared"]
    assert len(never_cleared_issues) == 1
    assert "AlarmTrip" in never_cleared_issues[0].message


def test_frame_local_alarm_condition_is_not_merged_into_the_root_global() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="AlarmTrip", datatype=ScalarDatatype.BOOLEAN)],
        moduletype_defs=[_event_detector_typedef(with_default_priority=True)],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("AlarmA"),
                moduletype_name="EventDetector1",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Tag"),
                        source_type=MappingSource.VALUE,
                        is_duration=False,
                        is_source_global=False,
                        source_literal="TRIP",
                    ),
                    ParameterMapping(
                        target=_varref("Condition"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("AlarmTrip"),
                        source_literal=None,
                    ),
                ],
            ),
            FrameModule(
                header=_hdr("Frame"),
                moduleparameters=[],
                localvariables=[Variable(name="AlarmTrip", datatype=ScalarDatatype.BOOLEAN)],
                submodules=[],
                modulecode=ModuleCode(
                    equationblocks=[
                        Equation(
                            name="FrameMain",
                            position=(0.0, 0.0),
                            size=(1.0, 1.0),
                            code=[
                                FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("AlarmTrip"), True)))
                            ],
                        )
                    ]
                ),
            ),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("AlarmTrip"), False)))],
                )
            ]
        ),
    )

    report = analyze_alarm_integrity(bp)

    never_cleared_issues = [issue for issue in report.issues if issue.kind == "alarm.never_cleared"]
    assert len(never_cleared_issues) == 1
    assert never_cleared_issues[0].module_path == ["Root", "Frame"]


def _submodule_write_back_bp(*, submodule_writes_false: bool) -> BasePicture:
    write_value = not submodule_writes_false
    alarm_check = ModuleTypeDef(
        name="EventDetector1",
        moduleparameters=[
            Variable(name="Tag", datatype=ScalarDatatype.TAGSTRING),
            Variable(name="Severity", datatype=ScalarDatatype.INTEGER, init_value=2),
            Variable(name="Condition", datatype=ScalarDatatype.BOOLEAN),
        ],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Output",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("Condition"), value=write_value)],
                )
            ]
        ),
        origin_file="Root.s",
    )
    return BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="AlarmManStart", datatype=ScalarDatatype.BOOLEAN)],
        moduletype_defs=[alarm_check],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("AlarmManStart"), value=True)],
                )
            ]
        ),
        submodules=[
            ModuleTypeInstance(
                header=_hdr("AlarmManualCheck"),
                moduletype_name="EventDetector1",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Tag"),
                        source_type=MappingSource.VALUE,
                        is_duration=False,
                        is_source_global=False,
                        source_literal="MANUAL",
                    ),
                    ParameterMapping(
                        target=_varref("Condition"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("AlarmManStart"),
                        source_literal=None,
                    ),
                ],
            )
        ],
        origin_file="Root.s",
    )


def test_alarm_integrity_clears_alarm_through_submodule_parameter_write_back() -> None:
    report = analyze_alarm_integrity(_submodule_write_back_bp(submodule_writes_false=True))

    never_cleared_issues = [issue for issue in report.issues if issue.kind == "alarm.never_cleared"]
    assert never_cleared_issues == []


def test_alarm_integrity_keeps_finding_when_submodule_never_writes_parameter_false() -> None:
    report = analyze_alarm_integrity(_submodule_write_back_bp(submodule_writes_false=False))

    never_cleared_issues = [issue for issue in report.issues if issue.kind == "alarm.never_cleared"]
    assert len(never_cleared_issues) == 1
    assert "AlarmManStart" in never_cleared_issues[0].message


def test_alarm_integrity_analyzer_is_enabled_by_default() -> None:
    specs = {spec.key: spec for spec in get_default_analyzers()}

    assert "alarm-integrity" in specs
    assert specs["alarm-integrity"].enabled is True


def test_alarm_integrity_report_summary_covers_empty_and_populated_reports() -> None:
    empty_report = alarm_integrity_module.AlarmIntegrityReport(basepicture_name="Root", issues=[])

    assert empty_report.name == "Root"
    empty_summary = empty_report.summary()
    assert "No alarm integrity issues found." in empty_summary

    populated_report = alarm_integrity_module.AlarmIntegrityReport(
        basepicture_name="Root",
        issues=[
            Issue(kind="alarm.never_cleared", message="later", module_path=None),
            Issue(kind="alarm.duplicate_tag", message="first", module_path=["Root", "B"]),
            Issue(kind="alarm.duplicate_tag", message="second", module_path=["Root", "A"]),
        ],
    )

    summary = populated_report.summary()
    assert "Duplicate alarm tags: 2" in summary
    assert "Never-cleared alarm writes: 1" in summary
    assert summary.index("[Root.A] second") < summary.index("[Root.B] first")
    assert "[Root] later" in summary


def _root_alarm_analyzer() -> alarm_integrity_module.AlarmIntegrityAnalyzer:
    return alarm_integrity_module.AlarmIntegrityAnalyzer(
        BasePicture(
            header=_hdr("Root"),
            origin_file="Root.s",
            localvariables=[Variable(name="AlarmFlag", datatype=ScalarDatatype.BOOLEAN, init_value=True)],
        )
    )


def _mapped_detector_instance() -> ModuleTypeInstance:
    return ModuleTypeInstance(
        header=_hdr("AlarmA"),
        moduletype_name="EventDetector1",
        parametermappings=[
            ParameterMapping(
                target=_varref("Tag"),
                source_type=MappingSource.VALUE,
                is_duration=False,
                is_source_global=False,
                source_literal=" Area.Alarm ",
            ),
            ParameterMapping(
                target=_varref("Condition"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=True,
                source=_varref("GlobalCondition"),
                source_literal=None,
            ),
        ],
    )


def test_alarm_integrity_identifies_root_origin_and_merges_scope_variables() -> None:
    analyzer = _root_alarm_analyzer()

    assert analyzer._is_from_root_origin(None) is True
    assert analyzer._is_from_root_origin("Root.x") is True
    assert analyzer._is_from_root_origin("Other.s") is False
    analyzer.bp.origin_file = None
    assert analyzer._is_from_root_origin("Root.s") is False
    analyzer.bp.origin_file = "Root.s"

    merged_env = analyzer._merge_env(
        {"existing": Variable(name="Existing", datatype=ScalarDatatype.INTEGER)},
        analyzer.bp.localvariables,
    )
    assert set(merged_env) == {"existing", identifier_key("AlarmFlag")}


def test_alarm_integrity_resolves_parser_parameter_contracts_and_defaults() -> None:
    typedef = _event_detector_typedef(with_default_priority=True)
    instance = _mapped_detector_instance()
    init_instance = ModuleTypeInstance(
        header=_hdr("AlarmInit"),
        moduletype_name="EventDetector1",
        parametermappings=[
            ParameterMapping(
                target=_varref("Tag"),
                source_type=MappingSource.VALUE,
                is_duration=False,
                is_source_global=False,
                source_literal="INIT",
            ),
            ParameterMapping(
                target=_varref("Condition"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("AlarmFlag"),
                source_literal=None,
            ),
        ],
    )
    dotted_instance = ModuleTypeInstance(
        header=_hdr("AlarmDotted"),
        moduletype_name="EventDetector1",
        parametermappings=[
            ParameterMapping(
                target=_varref("Condition"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("Alarm.Flag"),
                source_literal=None,
            )
        ],
    )
    unresolved_instance = ModuleTypeInstance(
        header=_hdr("AlarmB"),
        moduletype_name="EventDetector1",
        parametermappings=[
            ParameterMapping(
                target=_varref("Condition"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=None,
                source_literal=None,
            )
        ],
    )
    default_instance = ModuleTypeInstance(header=_hdr("AlarmC"), moduletype_name="EventDetector1", parametermappings=[])
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        localvariables=[Variable(name="AlarmFlag", datatype=ScalarDatatype.BOOLEAN, init_value=True)],
        moduletype_defs=[typedef],
        submodules=[instance, init_instance, dotted_instance, unresolved_instance, default_instance],
    )
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)
    merged_env = analyzer._merge_env({}, bp.localvariables)

    assert analyzer._parameter_names(instance, typedef) == {
        identifier_key("tag"),
        identifier_key("severity"),
        identifier_key("condition"),
    }
    assert analyzer._pick_parameter_name({"tag", "condition"}, ("priority", "condition")) == "condition"
    assert analyzer._pick_parameter_name({"tag"}, ("priority",)) is None

    literal_value = analyzer._get_parameter_value(
        instance,
        typedef,
        merged_env,
        "tag",
        module_path=["Root", "AlarmA"],
    )
    assert literal_value == alarm_integrity_module._ParameterValue(
        status="resolved",
        value=" Area.Alarm ",
        source="literal parameter mapping",
        signature="literal:area.alarm",
    )
    reference_value = analyzer._get_parameter_value(
        instance,
        typedef,
        merged_env,
        "condition",
        module_path=["Root", "AlarmA"],
    )
    assert reference_value == alarm_integrity_module._ParameterValue(
        status="reference",
        source="GLOBAL GlobalCondition",
        signature=identifier_key("GlobalCondition"),
        reference_kind="global",
    )
    init_value = analyzer._get_parameter_value(
        init_instance,
        typedef,
        merged_env,
        "condition",
        module_path=["Root", "AlarmInit"],
    )
    assert init_value == alarm_integrity_module._ParameterValue(
        status="resolved",
        value=True,
        source="init value of variable AlarmFlag",
        signature=identifier_key("AlarmFlag"),
        reference_kind="local",
    )
    dotted_value = analyzer._get_parameter_value(
        dotted_instance,
        typedef,
        merged_env,
        "condition",
        module_path=["Root", "AlarmDotted"],
    )
    assert dotted_value == alarm_integrity_module._ParameterValue(
        status="reference",
        source="mapped variable reference Alarm.Flag",
        signature=identifier_key("Alarm.Flag"),
        reference_kind="local",
    )
    unresolved_value = analyzer._get_parameter_value(
        unresolved_instance,
        typedef,
        merged_env,
        "condition",
        module_path=["Root", "AlarmB"],
    )
    assert unresolved_value.status == "unresolved_mapping"
    assert (
        analyzer._get_parameter_value(
            instance,
            None,
            merged_env,
            "tag",
            module_path=["Root", "AlarmA"],
        ).status
        == "resolved"
    )
    assert (
        analyzer._get_parameter_value(
            instance,
            None,
            merged_env,
            "severity",
            module_path=["Root", "AlarmA"],
        ).status
        == "unknown"
    )
    default_value = analyzer._get_parameter_value(
        default_instance,
        typedef,
        merged_env,
        "severity",
        module_path=["Root", "AlarmC"],
    )
    assert default_value == alarm_integrity_module._ParameterValue(
        status="resolved",
        value=2,
        source="default parameter value on EventDetector1",
        signature="literal:2",
    )


def test_alarm_integrity_parameter_contract_handles_missing_formals_and_unset_defaults() -> None:
    typedef = ModuleTypeDef(
        name="EventDetector1",
        moduleparameters=[
            Variable(name="Tag", datatype=ScalarDatatype.TAGSTRING),
            Variable(name="Condition", datatype=ScalarDatatype.TAGSTRING, init_value="  Area.Alarm  "),
        ],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    instance = ModuleTypeInstance(header=_hdr("AlarmA"), moduletype_name="EventDetector1", parametermappings=[])
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        moduletype_defs=[typedef],
        submodules=[instance],
    )
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)
    module_path = ["Root", "AlarmA"]

    missing = analyzer._get_parameter_value(instance, typedef, {}, "Missing", module_path=module_path)
    assert missing == alarm_integrity_module._ParameterValue(status="unknown")

    unset = analyzer._get_parameter_value(instance, typedef, {}, "Tag", module_path=module_path)
    assert unset == alarm_integrity_module._ParameterValue(status="not_configured")

    defaulted = analyzer._get_parameter_value(instance, typedef, {}, "Condition", module_path=module_path)
    assert defaulted == alarm_integrity_module._ParameterValue(
        status="resolved",
        value="  Area.Alarm  ",
        source="default parameter value on EventDetector1",
        signature="literal:area.alarm",
    )

    assert analyzer._get_parameter_value(
        instance, None, {}, "Condition", module_path=module_path
    ) == alarm_integrity_module._ParameterValue(status="unknown")
    assert analyzer._get_parameter_value(
        instance, None, {}, "Tag", module_path=module_path
    ) == alarm_integrity_module._ParameterValue(status="unknown")
    assert analyzer._get_parameter_value(instance, typedef, {}, "Tag") == alarm_integrity_module._ParameterValue(
        status="unknown"
    )


def test_alarm_integrity_contract_mapping_value_handles_literal_and_reference_edges() -> None:
    analyzer = _root_alarm_analyzer()

    def mapping(
        *,
        source_kind: MappingSourceKind,
        source_path: tuple[str, ...] = (),
        source_text: str | None = None,
        literal_value: object | None = None,
        source_literal: object | None = None,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            source_kind=source_kind,
            source_path=source_path,
            source_text=source_text,
            literal_value=literal_value,
            source_literal=source_literal,
        )

    empty_literal = analyzer._contract_mapping_value(
        cast(ContractMapping, mapping(source_kind=MappingSourceKind.LITERAL)),
        {},
    )
    assert empty_literal == alarm_integrity_module._ParameterValue(status="unresolved_mapping")

    empty_reference = analyzer._contract_mapping_value(
        cast(ContractMapping, mapping(source_kind=MappingSourceKind.VARIABLE)),
        {},
    )
    assert empty_reference == alarm_integrity_module._ParameterValue(status="unresolved_mapping")

    local_variable = Variable(name="AlarmFlag", datatype=ScalarDatatype.BOOLEAN, init_value=True)
    env = {identifier_key("AlarmFlag"): local_variable}
    from_initializer = analyzer._contract_mapping_value(
        cast(
            ContractMapping,
            mapping(source_kind=MappingSourceKind.VARIABLE, source_text="AlarmFlag"),
        ),
        env,
    )
    assert from_initializer.status == "resolved"
    assert from_initializer.value is True
    assert from_initializer.source == "init value of variable AlarmFlag"
    assert from_initializer.reference_kind == "local"

    dotted_reference = analyzer._contract_mapping_value(
        cast(
            ContractMapping,
            mapping(source_kind=MappingSourceKind.VARIABLE, source_text="Alarm.Flag"),
        ),
        env,
    )
    assert dotted_reference.status == "reference"
    assert dotted_reference.source == "mapped variable reference Alarm.Flag"
    assert dotted_reference.signature == identifier_key("Alarm.Flag")
    assert dotted_reference.reference_kind == "local"


def test_alarm_integrity_formats_tag_priority_and_condition_labels() -> None:
    analyzer = _root_alarm_analyzer()

    assert (
        analyzer._tag_key(alarm_integrity_module._ParameterValue(status="resolved", value="  Alarm.Tag  "))
        == "tag:alarm.tag"
    )
    assert analyzer._tag_key(alarm_integrity_module._ParameterValue(status="reference", signature="sig")) == "ref:sig"
    assert analyzer._tag_key(alarm_integrity_module._ParameterValue(status="unknown")) is None
    assert (
        analyzer._tag_display(alarm_integrity_module._ParameterValue(status="resolved", value="  Alarm.Tag  "))
        == "Alarm.Tag"
    )
    assert (
        analyzer._tag_display(
            alarm_integrity_module._ParameterValue(status="reference", source="mapped variable reference A")
        )
        == "mapped variable reference A"
    )
    assert analyzer._tag_display(alarm_integrity_module._ParameterValue(status="reference", signature="sig")) == "sig"
    assert analyzer._priority_key(alarm_integrity_module._ParameterValue(status="resolved", value=2)) == "literal:2"
    assert analyzer._priority_key(alarm_integrity_module._ParameterValue(status="unknown")) is None
    assert (
        analyzer._condition_key(alarm_integrity_module._ParameterValue(status="reference", signature="literal:true"))
        is None
    )
    assert (
        analyzer._condition_key(alarm_integrity_module._ParameterValue(status="reference", signature="cond.ref"))
        == "cond.ref"
    )
    assert (
        analyzer._condition_display(
            alarm_integrity_module._ParameterValue(status="reference", source="mapped variable reference A")
        )
        == "mapped variable reference A"
    )
    assert (
        analyzer._condition_display(alarm_integrity_module._ParameterValue(status="reference", signature="cond.ref"))
        == "cond.ref"
    )
    assert analyzer._value_display(alarm_integrity_module._ParameterValue(status="resolved", value=2)) == "2"
    assert analyzer._value_display(alarm_integrity_module._ParameterValue(status="reference", source="src")) == "src"
    assert analyzer._literal_signature("  Alarm.Tag  ") == "literal:alarm.tag"
    assert analyzer._literal_signature(None) == "literal:None"


def test_alarm_integrity_treats_unresolvable_moduletypes_as_not_an_alarm() -> None:
    def _missing_moduletype(*_args: object, **_kwargs: object) -> ModuleTypeDef:
        raise ValueError("missing")

    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(
        BasePicture(header=_hdr("Root"), origin_file="Root.s"),
        resolve_moduletype_fn=_missing_moduletype,
    )
    instance = _mapped_detector_instance()
    assert analyzer._resolve_moduletype(instance, None) is None


def test_alarm_integrity_resolves_moduletype_via_semantic_session_when_default_fn_used() -> None:
    """When resolve_moduletype_def_strict is the default, _resolve_moduletype
    falls through to self._semantic.resolve_moduletype() (the production path).
    """
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        moduletype_defs=[_event_detector_typedef(with_default_priority=True)],
        submodules=[],
    )
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)
    instance = ModuleTypeInstance(
        header=_hdr("AlarmA"),
        moduletype_name="EventDetector1",
        parametermappings=[],
    )

    # Default path: resolve_moduletype_def_strict is _default_resolve_moduletype_def_strict,
    # so the semantic session resolves the moduletype from the base picture.
    assert (
        alarm_integrity_module.resolve_moduletype_def_strict
        is alarm_integrity_module._default_resolve_moduletype_def_strict
    )
    result = analyzer._resolve_moduletype(instance, None)
    assert result is not None
    assert result.name == "EventDetector1"


def test_alarm_integrity_skips_candidates_without_a_tag_or_condition_signal() -> None:
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(BasePicture(header=_hdr("Root"), origin_file="Root.s"))
    env = {identifier_key("CondA"): Variable(name="CondA", datatype=ScalarDatatype.BOOLEAN, init_value=True)}

    no_tag_instance = ModuleTypeInstance(
        header=_hdr("NoTag"),
        moduletype_name="EventDetector1",
        parametermappings=[
            ParameterMapping(
                target=_varref("Condition"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("CondA"),
                source_literal=None,
            )
        ],
    )
    assert analyzer._collect_alarm_candidate(no_tag_instance, ["Root", "NoTag"], env, None) is None

    no_signal_instance = ModuleTypeInstance(
        header=_hdr("NoSignal"),
        moduletype_name="EventDetector1",
        parametermappings=[
            ParameterMapping(
                target=_varref("Tag"),
                source_type=MappingSource.VALUE,
                is_duration=False,
                is_source_global=False,
                source_literal="Alarm.Tag",
            )
        ],
    )
    assert analyzer._collect_alarm_candidate(no_signal_instance, ["Root", "NoSignal"], env, None) is None


def test_alarm_integrity_candidate_labels_and_unknown_moduletypes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = {identifier_key("CondA"): Variable(name="CondA", datatype=ScalarDatatype.BOOLEAN, init_value=True)}
    typedef = _event_detector_typedef(with_default_priority=True)
    instance = ModuleTypeInstance(
        header=_hdr("AlarmA"),
        moduletype_name="EventDetector1",
        parametermappings=[
            ParameterMapping(
                target=_varref("Tag"),
                source_type=MappingSource.VALUE,
                is_duration=False,
                is_source_global=False,
                source_literal="Alarm.Tag",
            ),
            ParameterMapping(
                target=_varref("Condition"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("CondA"),
                source_literal=None,
            ),
        ],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        moduletype_defs=[typedef],
        submodules=[instance],
    )
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)

    def _resolve_to_typedef(_inst: ModuleTypeInstance, _current_library: str | None) -> ModuleTypeDef | None:
        return typedef

    monkeypatch.setattr(analyzer, "_resolve_moduletype", _resolve_to_typedef)
    candidate = analyzer._collect_alarm_candidate(instance, ["Root", "AlarmA"], env, None)
    assert candidate is not None
    assert candidate.moduletype_label == "EventDetector1"
    assert candidate.tag_key == "tag:alarm.tag"
    assert candidate.priority_display == "2"
    assert candidate.condition_display == "init value of variable CondA"
    unknown_type_instance = ModuleTypeInstance(
        header=_hdr("AlarmUnknown"),
        moduletype_name="MissingType",
        parametermappings=[
            ParameterMapping(
                target=_varref("Tag"),
                source_type=MappingSource.VALUE,
                is_duration=False,
                is_source_global=False,
                source_literal="Alarm.Unknown",
            ),
            ParameterMapping(
                target=_varref("Condition"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("CondA"),
                source_literal=None,
            ),
        ],
    )

    def _resolve_to_none(_inst: ModuleTypeInstance, _current_library: str | None) -> ModuleTypeDef | None:
        return None

    monkeypatch.setattr(analyzer, "_resolve_moduletype", _resolve_to_none)
    unknown_candidate = analyzer._collect_alarm_candidate(unknown_type_instance, ["Root", "AlarmUnknown"], env, None)
    assert unknown_candidate is None
    suppressed_candidate = analyzer._collect_alarm_candidate(
        ModuleTypeInstance(
            header=_hdr("Suppressed"),
            moduletype_name="MissingType",
            parametermappings=[
                ParameterMapping(
                    target=_varref("Tag"),
                    source_type=MappingSource.VARIABLE,
                    is_duration=False,
                    is_source_global=False,
                    source=None,
                    source_literal=None,
                ),
                ParameterMapping(
                    target=_varref("Condition"),
                    source_type=MappingSource.VARIABLE,
                    is_duration=False,
                    is_source_global=False,
                    source=None,
                    source_literal=None,
                ),
            ],
        ),
        ["Root", "Suppressed"],
        env,
        None,
    )
    assert suppressed_candidate is None
    assert (
        analyzer._get_parameter_value(instance, typedef, env, "missing", module_path=["Root", "AlarmA"]).status
        == "unknown"
    )
    assert analyzer._condition_key(alarm_integrity_module._ParameterValue(status="unknown")) is None
    assert (
        analyzer._condition_key(alarm_integrity_module._ParameterValue(status="reference", signature="literal:none"))
        is None
    )


def _duplicate_candidates() -> list[alarm_integrity_module._AlarmCandidate]:
    return [
        alarm_integrity_module._AlarmCandidate(
            module_path=["Root", "Ignored"],
            instance_name="Ignored",
            moduletype_label="EventDetector1",
            tag_key="tag:ignored",
            tag_display="Ignored",
            priority_key=None,
            priority_display=None,
            condition_key="ref:ignored",
            condition_display="IgnoredCond",
        ),
        alarm_integrity_module._AlarmCandidate(
            module_path=["Root", "AlarmA"],
            instance_name="AlarmA",
            moduletype_label="EventDetector1",
            tag_key="tag:alarm.tag",
            tag_display="Alarm.Tag",
            priority_key="literal:1",
            priority_display="1",
            condition_key="ref:conda",
            condition_display="CondA",
        ),
        alarm_integrity_module._AlarmCandidate(
            module_path=["Root", "AlarmB"],
            instance_name="AlarmB",
            moduletype_label="EventDetector1",
            tag_key="tag:alarm.tag",
            tag_display=None,
            priority_key="literal:2",
            priority_display=None,
            condition_key="ref:conda",
            condition_display=None,
        ),
        alarm_integrity_module._AlarmCandidate(
            module_path=["Root", "AlarmC"],
            instance_name="AlarmC",
            moduletype_label="EventDetector1",
            tag_key=None,
            tag_display=None,
            priority_key="literal:3",
            priority_display="3",
            condition_key="ref:missingdisplay",
            condition_display=None,
        ),
        alarm_integrity_module._AlarmCandidate(
            module_path=["Root", "AlarmD"],
            instance_name="AlarmD",
            moduletype_label="EventDetector1",
            tag_key=None,
            tag_display=None,
            priority_key="literal:4",
            priority_display="4",
            condition_key="ref:missingdisplay",
            condition_display=None,
        ),
        alarm_integrity_module._AlarmCandidate(
            module_path=["Root", "AlarmA"],
            instance_name="AlarmAClone",
            moduletype_label="EventDetector1",
            tag_key="tag:alarm.alt",
            tag_display="Alarm.Alt",
            priority_key="literal:5",
            priority_display="5",
            condition_key=None,
            condition_display=None,
        ),
        alarm_integrity_module._AlarmCandidate(
            module_path=["Root", "AlarmB"],
            instance_name="AlarmBClone",
            moduletype_label="EventDetector1",
            tag_key="tag:alarm.alt",
            tag_display="Alarm.Alt",
            priority_key="literal:6",
            priority_display="6",
            condition_key=None,
            condition_display=None,
        ),
    ]


def test_alarm_integrity_duplicate_emitters_report_locations_and_messages() -> None:
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(BasePicture(header=_hdr("Root"), origin_file="Root.s"))
    analyzer._candidates = _duplicate_candidates()

    analyzer._emit_duplicate_tag_issues()
    analyzer._emit_duplicate_condition_issues()

    tag_issues = [issue for issue in analyzer.issues if issue.kind == "alarm.duplicate_tag"]
    condition_issues = [issue for issue in analyzer.issues if issue.kind == "alarm.duplicate_condition"]
    assert len(tag_issues) == 4
    assert len(condition_issues) == 4
    assert {issue.data["tag"] for issue in tag_issues if issue.data} == {"Alarm.Tag", "Alarm.Alt"}
    assert {issue.data["condition"] for issue in condition_issues if issue.data} == {"CondA", "<unresolved condition>"}
    assert all(
        issue.data is not None and issue.data["locations"] == ["Root.AlarmA", "Root.AlarmB"] for issue in tag_issues
    )
    assert [issue.data["locations"] for issue in condition_issues if issue.data] == [
        ["Root.AlarmA", "Root.AlarmB"],
        ["Root.AlarmA", "Root.AlarmB"],
        ["Root.AlarmC", "Root.AlarmD"],
        ["Root.AlarmC", "Root.AlarmD"],
    ]
    assert all("is configured more than once" in issue.message for issue in tag_issues)
    assert all("is reused by multiple alarm sources" in issue.message for issue in condition_issues)
    assert analyzer._location_list(analyzer._candidates) == [
        "Root.AlarmA",
        "Root.AlarmB",
        "Root.AlarmC",
        "Root.AlarmD",
        "Root.Ignored",
    ]


def test_alarm_integrity_only_accepts_known_eventlib_detector_moduletypes(monkeypatch: pytest.MonkeyPatch) -> None:
    instance = ModuleTypeInstance(
        header=_hdr("Detector"),
        moduletype_name="Whatever",
        parametermappings=[
            ParameterMapping(
                target=_varref("Tag"),
                source_type=MappingSource.VALUE,
                is_duration=False,
                is_source_global=False,
                source_literal="Alarm.Tag",
            ),
            ParameterMapping(
                target=_varref("Condition"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("CondA"),
                source_literal=None,
            ),
        ],
    )

    def _typedef_for(name: str) -> ModuleTypeDef:
        return ModuleTypeDef(
            name=name,
            moduleparameters=[
                Variable(name="Tag", datatype=ScalarDatatype.TAGSTRING),
                Variable(name="Severity", datatype=ScalarDatatype.INTEGER, init_value=2),
                Variable(name="Condition", datatype=ScalarDatatype.BOOLEAN),
            ],
            localvariables=[],
            submodules=[],
            moduledef=None,
            modulecode=None,
            origin_file="Root.s",
        )

    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        moduletype_defs=[_typedef_for("Whatever")],
        submodules=[instance],
    )
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)
    env = {identifier_key("CondA"): Variable(name="CondA", datatype=ScalarDatatype.BOOLEAN, init_value=True)}

    known_detectors = {
        "Event1",
        "Event2",
        "Event1Advanced",
        "Event2Advanced",
        "EventDetector1",
        "EventDetector2",
    }

    def _resolver_for(candidate_name: str) -> Callable[[ModuleTypeInstance, str | None], ModuleTypeDef | None]:
        def _resolve(_inst: ModuleTypeInstance, _current_library: str | None) -> ModuleTypeDef | None:
            return _typedef_for(candidate_name)

        return _resolve

    for name in known_detectors:
        monkeypatch.setattr(analyzer, "_resolve_moduletype", _resolver_for(name))
        candidate = analyzer._collect_alarm_candidate(instance, ["Root", "Detector"], env, None)
        assert candidate is not None
        assert candidate.moduletype_label == name

    non_detectors = {
        "EventLine",
        "EventLineCore",
        "EventLogger",
        "EventLoggerMaster",
        "EventPrinter",
        "Alarm4RealS",
        "RelativeAlarm2",
        "EventAnnunciator",
    }
    for name in non_detectors:
        monkeypatch.setattr(analyzer, "_resolve_moduletype", _resolver_for(name))
        assert analyzer._collect_alarm_candidate(instance, ["Root", "Detector"], env, None) is None


def test_alarm_integrity_run_walks_supported_nodes_and_module_code_filters_clear_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    typedef = ModuleTypeDef(
        name="EventDetector1",
        moduleparameters=[
            Variable(name="Tag", datatype=ScalarDatatype.TAGSTRING),
            Variable(name="Severity", datatype=ScalarDatatype.INTEGER, init_value=2),
            Variable(name="Condition", datatype=ScalarDatatype.BOOLEAN),
        ],
        localvariables=[Variable(name="TypeFlag", datatype=ScalarDatatype.BOOLEAN)],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=[]),
        origin_file="Root.s",
    )
    foreign_typedef = ModuleTypeDef(
        name="ForeignDetector",
        moduleparameters=[Variable(name="Tag", datatype=ScalarDatatype.TAGSTRING)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=[]),
        origin_file="Other.s",
    )
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        localvariables=[Variable(name="RootFlag", datatype=ScalarDatatype.BOOLEAN)],
        submodules=[
            SingleModule(
                header=_hdr("Single"),
                moduledef=None,
                moduleparameters=[Variable(name="SingleParam", datatype=ScalarDatatype.INTEGER)],
                localvariables=[Variable(name="SingleLocal", datatype=ScalarDatatype.BOOLEAN)],
                submodules=[],
                modulecode=ModuleCode(equationblocks=[]),
                parametermappings=[],
            ),
            FrameModule(header=_hdr("Frame"), modulecode=ModuleCode(equationblocks=[]), submodules=[]),
            ModuleTypeInstance(
                header=_hdr("AlarmA"),
                moduletype_name="EventDetector1",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Tag"),
                        source_type=MappingSource.VALUE,
                        is_duration=False,
                        is_source_global=False,
                        source_literal="Alarm.Tag",
                    ),
                    ParameterMapping(
                        target=_varref("Condition"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("RootFlag"),
                        source_literal=None,
                    ),
                ],
            ),
        ],
        moduletype_defs=[typedef, foreign_typedef],
        modulecode=ModuleCode(equationblocks=[]),
    )
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)
    visited_paths: list[tuple[str, ...]] = []

    def _record_module_code(
        _modulecode: ModuleCode,
        module_path: list[str],
        _env: dict[str, Variable],
        *_args: object,
        **_kwargs: object,
    ) -> None:
        visited_paths.append(tuple(module_path))

    monkeypatch.setattr(analyzer, "_check_module_code", _record_module_code)

    def _stub_candidate(
        inst: ModuleTypeInstance,
        module_path: list[str],
        *_args: object,
        **_kwargs: object,
    ) -> alarm_integrity_module._AlarmCandidate:
        return alarm_integrity_module._AlarmCandidate(
            module_path=module_path.copy(),
            instance_name=inst.header.name,
            moduletype_label=inst.moduletype_name,
            tag_key="tag:alarm.tag",
            tag_display="Alarm.Tag",
            priority_key="literal:1",
            priority_display="1",
            condition_key="ref:rootflag",
            condition_display="RootFlag",
        )

    monkeypatch.setattr(analyzer, "_collect_alarm_candidate", _stub_candidate)
    monkeypatch.setattr(
        analyzer,
        "_emit_duplicate_tag_issues",
        lambda: analyzer._issues.append(Issue(kind="alarm.duplicate_tag", message="tag")),
    )
    monkeypatch.setattr(
        analyzer,
        "_emit_duplicate_condition_issues",
        lambda: analyzer._issues.append(Issue(kind="alarm.duplicate_condition", message="cond")),
    )

    issues = analyzer.run()

    assert [tuple(path) for path in visited_paths] == [
        ("Root",),
        ("Root", "Single"),
        ("Root", "Frame"),
        ("Root", "TypeDef:EventDetector1"),
    ]
    assert {issue.kind for issue in issues} == {
        "alarm.duplicate_tag",
        "alarm.duplicate_condition",
    }
    assert len(analyzer._candidates) == 1

    real_analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)

    def _boolean_write_entries(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "trip": type("Entry", (), {"values": {True}, "display": "RootFlag"})(),
            "cleared": type("Entry", (), {"values": {True, False}, "display": "OtherFlag"})(),
            "false_only": type("Entry", (), {"values": {False}, "display": "FalseOnly"})(),
        }

    monkeypatch.setattr(alarm_integrity_module, "_collect_boolean_literal_writes", _boolean_write_entries)
    real_analyzer._candidates = analyzer._candidates
    real_analyzer._check_module_code(None, ["Root"], {})
    real_analyzer._check_module_code(ModuleCode(equationblocks=[]), ["Root"], {})
    real_analyzer._emit_never_cleared_issues()
    assert [issue.kind for issue in real_analyzer.issues] == ["alarm.never_cleared"]


def _boolean_write_module(name: str, value: bool) -> SingleModule:
    return SingleModule(
        header=_hdr(name),
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("AlarmTrip"), value)))],
                )
            ]
        ),
    )


def test_alarm_integrity_merges_a_sibling_clear_of_a_root_alarm() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="AlarmTrip", datatype=ScalarDatatype.BOOLEAN)],
        moduletype_defs=[_event_detector_typedef(with_default_priority=True)],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("AlarmA"),
                moduletype_name="EventDetector1",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Tag"),
                        source_type=MappingSource.VALUE,
                        is_duration=False,
                        is_source_global=False,
                        source_literal="TRIP",
                    ),
                    ParameterMapping(
                        target=_varref("Condition"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("AlarmTrip"),
                        source_literal=None,
                    ),
                ],
            ),
            _boolean_write_module("Setter", True),
            _boolean_write_module("Clearer", False),
        ],
        origin_file="Root.s",
    )

    report = analyze_alarm_integrity(bp)

    never_cleared_issues = [issue for issue in report.issues if issue.kind == "alarm.never_cleared"]
    assert never_cleared_issues == []


def test_alarm_integrity_counts_a_clear_performed_in_a_nested_submodule() -> None:
    """A clear in a grandchild counts for a root-level alarm condition.

    The nested scope merges the parent environment, so a write there resolves
    to the same root variable object the alarm source maps.
    """
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="AlarmTrip", datatype=ScalarDatatype.BOOLEAN)],
        moduletype_defs=[_event_detector_typedef(with_default_priority=True)],
        submodules=[
            _detector_instance("AlarmA", "TRIP", "AlarmTrip"),
            SingleModule(
                header=_hdr("Outer"),
                submodules=[_boolean_write_module("Clearer", False)],
            ),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("AlarmTrip"), True)))],
                )
            ]
        ),
        origin_file="Root.s",
    )

    report = analyze_alarm_integrity(bp)

    assert [issue for issue in report.issues if issue.kind == "alarm.never_cleared"] == []


def _detector_typedef(parameter_names: tuple[str, ...]) -> ModuleTypeDef:
    datatypes = {
        identifier_key("tag"): ScalarDatatype.TAGSTRING,
        identifier_key("severity"): ScalarDatatype.INTEGER,
        identifier_key("condition"): ScalarDatatype.BOOLEAN,
    }
    return ModuleTypeDef(
        name="EventDetector1",
        moduleparameters=[Variable(name=name, datatype=datatypes[identifier_key(name)]) for name in parameter_names],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )


def _required_mapping(target: str, name: str) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref(name),
        source_literal=None,
    )


def test_alarm_integrity_requires_a_detector_to_declare_a_tag_parameter() -> None:
    typedef = _detector_typedef(("condition",))
    instance = ModuleTypeInstance(
        header=_hdr("NoTag"),
        moduletype_name="EventDetector1",
        parametermappings=[_required_mapping("Condition", "CondA")],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        localvariables=[Variable(name="CondA", datatype=ScalarDatatype.BOOLEAN)],
        moduletype_defs=[typedef],
        submodules=[instance],
    )

    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)
    env = analyzer._merge_env({}, bp.localvariables)

    assert analyzer._collect_alarm_candidate(instance, ["Root", "NoTag"], env, None) is None


def test_alarm_integrity_requires_a_priority_or_condition_parameter() -> None:
    typedef = _detector_typedef(("tag",))
    instance = ModuleTypeInstance(
        header=_hdr("TagOnly"),
        moduletype_name="EventDetector1",
        parametermappings=[
            ParameterMapping(
                target=_varref("Tag"),
                source_type=MappingSource.VALUE,
                is_duration=False,
                is_source_global=False,
                source_literal="Alarm.Tag",
            )
        ],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        localvariables=[Variable(name="CondA", datatype=ScalarDatatype.BOOLEAN)],
        moduletype_defs=[typedef],
        submodules=[instance],
    )

    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)
    env = analyzer._merge_env({}, bp.localvariables)

    assert analyzer._collect_alarm_candidate(instance, ["Root", "TagOnly"], env, None) is None


def test_alarm_integrity_skips_a_detector_whose_values_all_stay_unresolved() -> None:
    typedef = _detector_typedef(("tag", "severity", "condition"))
    instance = ModuleTypeInstance(header=_hdr("Unset"), moduletype_name="EventDetector1", parametermappings=[])
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        moduletype_defs=[typedef],
        submodules=[instance],
    )

    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)

    assert analyzer._collect_alarm_candidate(instance, ["Root", "Unset"], {}, None) is None


def test_alarm_integrity_parameter_names_without_a_resolved_moduletype() -> None:
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(BasePicture(header=_hdr("Root"), origin_file="Root.s"))
    instance = ModuleTypeInstance(
        header=_hdr("Unresolved"),
        moduletype_name="EventDetector1",
        parametermappings=[_required_mapping("", "CondA")],
    )

    assert analyzer._parameter_names(instance, None) == set()


def test_alarm_integrity_composite_candidates_need_a_resolved_moduletype() -> None:
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(BasePicture(header=_hdr("Root"), origin_file="Root.s"))
    instance = ModuleTypeInstance(header=_hdr("Message1"), moduletype_name="OpMessage", parametermappings=[])

    analyzer._collect_composite_tag_candidates(instance, ["Root", "Message1"], ("Root",), {}, None)

    assert analyzer._composite_tag_candidates == []


def test_alarm_integrity_composite_candidates_skip_incomplete_parameter_groups() -> None:
    typedef = ModuleTypeDef(
        name="OpMessage",
        moduleparameters=[Variable(name="TagPrefix", datatype=ScalarDatatype.TAGSTRING)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    instance = ModuleTypeInstance(header=_hdr("Message1"), moduletype_name="OpMessage", parametermappings=[])
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        moduletype_defs=[typedef],
        submodules=[instance],
    )
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)

    analyzer._collect_composite_tag_candidates(instance, ["Root", "Message1"], ("Root",), {}, None)

    assert analyzer._composite_tag_candidates == []


def _condition_candidate(
    condition_key: str | None,
    condition_display: str | None,
) -> alarm_integrity_module._AlarmCandidate:
    return alarm_integrity_module._AlarmCandidate(
        module_path=["Root", "AlarmA"],
        instance_name="AlarmA",
        moduletype_label="EventDetector1",
        tag_key="tag:alarm.tag",
        tag_display="Alarm.Tag",
        priority_key="literal:1",
        priority_display="1",
        condition_key=condition_key,
        condition_display=condition_display,
    )


def test_alarm_integrity_never_cleared_ignores_candidates_without_both_fields() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        localvariables=[Variable(name="AlarmCond", datatype=ScalarDatatype.BOOLEAN)],
    )
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)
    analyzer._candidates = [
        _condition_candidate(None, "AlarmCond"),
        _condition_candidate("ref:other", None),
    ]
    env = analyzer._merge_env({}, bp.localvariables)
    analyzer._check_module_code(
        ModuleCode(
            equationblocks=[
                Equation(
                    name="Set",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("AlarmCond"), True)))],
                )
            ]
        ),
        ["Root"],
        env,
    )

    analyzer._emit_never_cleared_issues()

    assert [issue.kind for issue in analyzer.issues] == ["alarm.never_cleared"]
    assert analyzer.issues[0].data is not None
    assert analyzer.issues[0].data["variable"] == "AlarmCond"


def test_alarm_integrity_never_cleared_skips_local_conditions_that_are_cleared() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        localvariables=[Variable(name="AlarmCond", datatype=ScalarDatatype.BOOLEAN)],
    )
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)
    analyzer._candidates = [_condition_candidate("ref:alarmcond", "AlarmCond")]
    cleared_env = {identifier_key("AlarmCond"): Variable(name="AlarmCond", datatype=ScalarDatatype.BOOLEAN)}
    analyzer._module_writes = [
        (["Root", "Setter"], cleared_env, _boolean_write_entries((True, False))),
        (["Root", "Trip"], cleared_env, _boolean_write_entries((True,))),
    ]

    analyzer._emit_never_cleared_issues()

    assert [issue.module_path for issue in analyzer.issues] == [["Root", "Trip"]]


def _boolean_write_entries(values: tuple[bool, ...]) -> dict[str, alarm_integrity_module._AlarmBooleanWriteSummary]:
    entry = alarm_integrity_module._AlarmBooleanWriteSummary(display="AlarmCond")
    entry.values.update(values)
    return {identifier_key("AlarmCond"): entry}


def test_alarm_integrity_submodule_clears_skip_unresolvable_children() -> None:
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(BasePicture(header=_hdr("Root"), origin_file="Root.s"))
    child = ModuleTypeInstance(header=_hdr("Unknown"), moduletype_name="MissingType", parametermappings=[])
    writes: dict[str, alarm_integrity_module._AlarmBooleanWriteSummary] = {}

    analyzer._record_submodule_clears(writes, [child], {}, None)

    assert writes == {}


def test_alarm_integrity_submodule_clears_only_accept_alarm_variable_mappings() -> None:
    writer = ModuleTypeDef(
        name="ClearWriter",
        moduleparameters=[Variable(name="Condition", datatype=ScalarDatatype.BOOLEAN)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Clear",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("Condition"), False)))],
                )
            ]
        ),
        origin_file="Root.s",
    )
    value_mapping = ParameterMapping(
        target=_varref("Condition"),
        source_type=MappingSource.VALUE,
        is_duration=False,
        is_source_global=False,
        source_literal="Ignored",
    )
    child = ModuleTypeInstance(
        header=_hdr("Writer"),
        moduletype_name="ClearWriter",
        parametermappings=[
            value_mapping,
            ParameterMapping(
                target=_varref("Condition"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=True,
                source=_varref("AlarmFlag"),
                source_literal=None,
            ),
            _required_mapping("Condition", ""),
            _required_mapping("Condition", "Counter"),
            _required_mapping("", "AlarmFlag"),
            _required_mapping("Condition", "AlarmFlag"),
        ],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        localvariables=[
            Variable(name="AlarmFlag", datatype=ScalarDatatype.BOOLEAN),
            Variable(name="Counter", datatype=ScalarDatatype.INTEGER),
        ],
        moduletype_defs=[writer],
    )
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(bp)
    env = analyzer._merge_env({}, bp.localvariables)
    writes: dict[str, alarm_integrity_module._AlarmBooleanWriteSummary] = {}

    analyzer._record_submodule_clears(writes, [child], env, None)

    assert set(writes) == {identifier_key("AlarmFlag")}
    assert writes[identifier_key("AlarmFlag")].values == {False}


def test_alarm_integrity_parameters_written_false_is_empty_without_boolean_parameters() -> None:
    analyzer = alarm_integrity_module.AlarmIntegrityAnalyzer(BasePicture(header=_hdr("Root"), origin_file="Root.s"))

    assert analyzer._parameters_written_false(_detector_typedef(("tag", "severity"))) == set()


def test_alarm_integrity_registry_runner_returns_a_report() -> None:
    bp = BasePicture(header=_hdr("Root"), origin_file="Root.s")

    report = alarm_integrity_module.run(AnalysisContext(bp))

    assert report.basepicture_name == "Root"
    assert report.issues == []

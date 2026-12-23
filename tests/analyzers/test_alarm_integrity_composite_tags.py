from __future__ import annotations

from collections.abc import Sequence

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import VarRef

from sattlint.analyzers import _alarm_composite_tags as composite_tags_module
from sattlint.analyzers.alarm_integrity import analyze_alarm_integrity
from sattlint.analyzers.framework import Issue


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _value_mapping(target: str, value: str) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source_type=MappingSource.VALUE,
        is_duration=False,
        is_source_global=False,
        source_literal=value,
    )


def _reference_mapping(target: str, source_name: str, *, is_global: bool = False) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=is_global,
        source=_varref(source_name),
        source_literal=None,
    )


def _opmessage_typedef(moduletype_name: str = "OpMessage") -> ModuleTypeDef:
    return ModuleTypeDef(
        name=moduletype_name,
        moduleparameters=[
            Variable(name="TagPrefix", datatype=ScalarDatatype.TAGSTRING),
            Variable(name="TagSuffixAck", datatype=ScalarDatatype.TAGSTRING),
            Variable(name="TagSuffixInfo", datatype=ScalarDatatype.TAGSTRING),
        ],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )


def _event_typedef(moduletype_name: str, *, with_delimiter: bool) -> ModuleTypeDef:
    parameters = [Variable(name="Prefix", datatype=ScalarDatatype.TAGSTRING)]
    if with_delimiter:
        parameters.append(Variable(name="Delimiter", datatype=ScalarDatatype.TAGSTRING))
    parameters.append(Variable(name="Name", datatype=ScalarDatatype.TAGSTRING))
    return ModuleTypeDef(
        name=moduletype_name,
        moduleparameters=parameters,
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )


def _opmessage_instance(
    name: str,
    *,
    moduletype_name: str = "OpMessage",
    prefix_literal: str | None = None,
    prefix_reference: str | None = None,
    prefix_is_global: bool = False,
    ack: str,
    info: str,
) -> ModuleTypeInstance:
    mappings = [_value_mapping("TagSuffixAck", ack), _value_mapping("TagSuffixInfo", info)]
    if prefix_reference is not None:
        mappings.insert(0, _reference_mapping("TagPrefix", prefix_reference, is_global=prefix_is_global))
    elif prefix_literal is not None:
        mappings.insert(0, _value_mapping("TagPrefix", prefix_literal))
    return ModuleTypeInstance(
        header=_hdr(name),
        moduletype_name=moduletype_name,
        parametermappings=mappings,
    )


def _event_instance(
    name: str,
    *,
    moduletype_name: str,
    prefix: str,
    event_name: str,
    delimiter: str | None = None,
) -> ModuleTypeInstance:
    mappings = [_value_mapping("Prefix", prefix)]
    if delimiter is not None:
        mappings.append(_value_mapping("Delimiter", delimiter))
    mappings.append(_value_mapping("Name", event_name))
    return ModuleTypeInstance(
        header=_hdr(name),
        moduletype_name=moduletype_name,
        parametermappings=mappings,
    )


def _issues(report_kind: str, bp: BasePicture) -> list[Issue]:
    report = analyze_alarm_integrity(bp)
    return [issue for issue in report.issues if issue.kind == report_kind]


def _typedef_scope(
    name: str,
    instances: Sequence[SingleModule | FrameModule | ModuleTypeInstance],
) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[],
        localvariables=[],
        submodules=[*instances],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )


@pytest.mark.parametrize(
    ("moduletype_name", "expected"),
    [
        (
            "OpMessage",
            (
                "message",
                "alarm.duplicate_message_tag",
                "Message",
                "_",
                (("tagprefix", "tagsuffixack"), ("tagprefix", "tagsuffixinfo")),
            ),
        ),
        (
            "OpMessage_2L",
            (
                "message",
                "alarm.duplicate_message_tag",
                "Message",
                "_",
                (("tagprefix", "tagsuffixack"), ("tagprefix", "tagsuffixinfo")),
            ),
        ),
        (
            "OpMessage_3L",
            (
                "message",
                "alarm.duplicate_message_tag",
                "Message",
                "_",
                (("tagprefix", "tagsuffixack"), ("tagprefix", "tagsuffixinfo")),
            ),
        ),
        (
            "ACS_OpMessage",
            (
                "message",
                "alarm.duplicate_message_tag",
                "Message",
                "_",
                (("tagprefix", "tagsuffixack"), ("tagprefix", "tagsuffixinfo")),
            ),
        ),
        (
            "EventP2",
            (
                "event",
                "alarm.duplicate_event_tag",
                "Event",
                "",
                (("prefix", "delimiter", "name"),),
            ),
        ),
        (
            "EventP3",
            (
                "event",
                "alarm.duplicate_event_tag",
                "Event",
                "",
                (("prefix", "delimiter", "name"),),
            ),
        ),
        (
            "RegularSystemAlarm",
            (
                "event",
                "alarm.duplicate_event_tag",
                "Event",
                "",
                (("prefix", "name"),),
            ),
        ),
    ],
)
def test_composite_tag_rules_map_supported_moduletypes(
    moduletype_name: str,
    expected: tuple[str, str, str, str, tuple[tuple[str, ...], ...]],
) -> None:
    rule = composite_tags_module.composite_tag_rule(moduletype_name)

    assert rule is not None
    assert (rule.kind, rule.issue_kind, rule.label, rule.separator, rule.groups) == expected


def test_composite_tag_rules_are_case_insensitive_and_leave_unlisted_types_alone() -> None:
    assert composite_tags_module.composite_tag_rule("opmessage") is not None

    for moduletype_name in ("MES_OpMessage", "MESACS_OpMessage", "DynamicAlarm", "NameSetup"):
        assert composite_tags_module.composite_tag_rule(moduletype_name) is None


def test_composite_tag_issue_labels_are_derived_from_the_rules() -> None:
    assert composite_tags_module.composite_tag_issue_labels() == {
        "alarm.duplicate_message_tag": "Duplicate message tags",
        "alarm.duplicate_event_tag": "Duplicate event tags",
    }


def test_composite_tag_helpers_cover_signatures_displays_and_fingerprint_fallbacks() -> None:
    assert composite_tags_module.literal_signature(" Area ") == "literal:area"
    assert composite_tags_module.literal_signature(3) == "literal:3"

    rule = composite_tags_module.composite_tag_rule("OpMessage")
    assert rule is not None
    reference_part = composite_tags_module.CompositeTagPart(
        status="reference",
        value=None,
        display=None,
        signature="sig",
    )
    assert composite_tags_module.composite_tag_fingerprint([reference_part]) == (("reference", "sig"),)
    assert composite_tags_module.composite_tag_display([reference_part], rule, all_literal=False) == "<unresolved>"
    assert composite_tags_module.composite_tag_fingerprint(
        [
            composite_tags_module.CompositeTagPart(
                status="reference",
                value=None,
                display="GLOBAL Prefix",
                signature="prefix",
                reference_kind="global",
            )
        ]
    ) == (("global", "prefix"),)
    assert composite_tags_module.composite_tag_fingerprint(
        [
            composite_tags_module.CompositeTagPart(
                status="reference",
                value=None,
                display="Prefix",
                signature="prefix",
                reference_kind="local",
            )
        ]
    ) == (("local", "prefix"),)
    unknown_part = composite_tags_module.CompositeTagPart(
        status="unknown",
        value=None,
        display=None,
        signature=None,
    )
    assert composite_tags_module.composite_tag_fingerprint([unknown_part]) is None


@pytest.mark.parametrize("moduletype_name", ["OpMessage", "OpMessage_2L", "OpMessage_3L", "ACS_OpMessage"])
def test_duplicate_message_tag_reports_every_supported_opmessage_type(moduletype_name: str) -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[_opmessage_typedef(moduletype_name)],
        submodules=[
            _opmessage_instance(
                "MsgA",
                moduletype_name=moduletype_name,
                prefix_literal="Area",
                ack="Alarm1",
                info="InfoA",
            ),
            _opmessage_instance(
                "MsgB",
                moduletype_name=moduletype_name,
                prefix_literal="Area",
                ack="Alarm1",
                info="InfoB",
            ),
        ],
        origin_file="Root.s",
    )

    issues = _issues("alarm.duplicate_message_tag", bp)

    assert len(issues) == 2
    for issue in issues:
        assert "Message tag 'Area_Alarm1' is used by more than one message source" in issue.message
        assert (issue.data or {})["tag"] == "Area_Alarm1"
        assert (issue.data or {})["locations"] == ["Root.MsgA", "Root.MsgB"]


def test_duplicate_message_tag_reports_a_shared_info_suffix() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[_opmessage_typedef()],
        submodules=[
            _opmessage_instance("MsgA", prefix_literal="Area", ack="Alarm1", info="Info"),
            _opmessage_instance("MsgB", prefix_literal="Area", ack="Alarm2", info="Info"),
        ],
        origin_file="Root.s",
    )

    issues = _issues("alarm.duplicate_message_tag", bp)

    assert len(issues) == 2
    for issue in issues:
        assert "Message tag 'Area_Info' is used by more than one message source" in issue.message


def test_duplicate_message_tag_reports_same_prefix_reference_and_same_suffix() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="UnitPrefix", datatype=ScalarDatatype.TAGSTRING)],
        moduletype_defs=[_opmessage_typedef()],
        submodules=[
            _opmessage_instance("MsgA", prefix_reference="UnitPrefix", ack="Alarm1", info="InfoA"),
            _opmessage_instance("MsgB", prefix_reference="UnitPrefix", ack="Alarm1", info="InfoB"),
        ],
        origin_file="Root.s",
    )

    issues = _issues("alarm.duplicate_message_tag", bp)

    assert len(issues) == 2
    for issue in issues:
        assert "'mapped variable reference UnitPrefix + Alarm1'" in issue.message
        assert "is used by more than one message source" in issue.message


def test_duplicate_message_tag_ignores_different_suffixes_with_the_same_prefix_reference() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="UnitPrefix", datatype=ScalarDatatype.TAGSTRING)],
        moduletype_defs=[_opmessage_typedef()],
        submodules=[
            _opmessage_instance("MsgA", prefix_reference="UnitPrefix", ack="Alarm1", info="InfoA"),
            _opmessage_instance("MsgB", prefix_reference="UnitPrefix", ack="Alarm2", info="InfoB"),
        ],
        origin_file="Root.s",
    )

    assert _issues("alarm.duplicate_message_tag", bp) == []


def test_duplicate_message_tag_ignores_different_prefix_references_with_the_same_suffix() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="UnitPrefixA", datatype=ScalarDatatype.TAGSTRING),
            Variable(name="UnitPrefixB", datatype=ScalarDatatype.TAGSTRING),
        ],
        moduletype_defs=[_opmessage_typedef()],
        submodules=[
            _opmessage_instance("MsgA", prefix_reference="UnitPrefixA", ack="Alarm1", info="InfoA"),
            _opmessage_instance("MsgB", prefix_reference="UnitPrefixB", ack="Alarm1", info="InfoB"),
        ],
        origin_file="Root.s",
    )

    assert _issues("alarm.duplicate_message_tag", bp) == []


def test_duplicate_message_tag_distinguishes_a_global_reference_from_a_local_one() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="UnitPrefix", datatype=ScalarDatatype.TAGSTRING)],
        moduletype_defs=[_opmessage_typedef()],
        submodules=[
            _opmessage_instance(
                "MsgA",
                prefix_reference="UnitPrefix",
                prefix_is_global=True,
                ack="Alarm1",
                info="InfoA",
            ),
            _opmessage_instance("MsgB", prefix_reference="UnitPrefix", ack="Alarm1", info="InfoB"),
        ],
        origin_file="Root.s",
    )

    assert _issues("alarm.duplicate_message_tag", bp) == []


def test_duplicate_message_tag_reports_fully_literal_tags_across_typedef_scopes() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[
            _opmessage_typedef(),
            _typedef_scope(
                "UnitA",
                [_opmessage_instance("MsgA", prefix_literal="Area", ack="Alarm1", info="InfoA")],
            ),
            _typedef_scope(
                "UnitB",
                [_opmessage_instance("MsgB", prefix_literal="Area", ack="Alarm1", info="InfoB")],
            ),
        ],
        submodules=[
            ModuleTypeInstance(header=_hdr("UnitAInst"), moduletype_name="UnitA", parametermappings=[]),
            ModuleTypeInstance(header=_hdr("UnitBInst"), moduletype_name="UnitB", parametermappings=[]),
        ],
        origin_file="Root.s",
    )

    issues = _issues("alarm.duplicate_message_tag", bp)

    assert len(issues) == 2
    for issue in issues:
        assert "Message tag 'Area_Alarm1' is used by more than one message source" in issue.message


def test_duplicate_message_tag_unions_locations_across_scope_and_picture_groups() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[
            _opmessage_typedef(),
            _typedef_scope(
                "UnitA",
                [
                    _opmessage_instance("MsgA", prefix_literal="Area", ack="Alarm1", info="InfoA"),
                    _opmessage_instance("MsgB", prefix_literal="Area", ack="Alarm1", info="InfoB"),
                ],
            ),
            _typedef_scope(
                "UnitB",
                [_opmessage_instance("MsgC", prefix_literal="Area", ack="Alarm1", info="InfoC")],
            ),
        ],
        submodules=[
            ModuleTypeInstance(header=_hdr("UnitAInst"), moduletype_name="UnitA", parametermappings=[]),
            ModuleTypeInstance(header=_hdr("UnitBInst"), moduletype_name="UnitB", parametermappings=[]),
        ],
        origin_file="Root.s",
    )

    issues = _issues("alarm.duplicate_message_tag", bp)
    expected_locations = [
        "Root.TypeDef:UnitA.MsgA",
        "Root.TypeDef:UnitA.MsgB",
        "Root.TypeDef:UnitB.MsgC",
    ]

    assert len(issues) == 3
    assert {issue.module_path[-1] for issue in issues if issue.module_path} == {"MsgA", "MsgB", "MsgC"}
    for issue in issues:
        assert (issue.data or {})["locations"] == expected_locations


def test_duplicate_message_tag_is_not_reported_twice_for_one_instance() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[_opmessage_typedef()],
        submodules=[
            _opmessage_instance("MsgA", prefix_literal="Area", ack="Alarm1", info="InfoA"),
            _opmessage_instance("MsgB", prefix_literal="Area", ack="Alarm1", info="InfoB"),
        ],
        origin_file="Root.s",
    )

    assert len(_issues("alarm.duplicate_message_tag", bp)) == 2


def test_duplicate_message_tag_keeps_typedef_local_prefixes_separate() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[
            _opmessage_typedef(),
            ModuleTypeDef(
                name="UnitA",
                moduleparameters=[],
                localvariables=[Variable(name="UnitPrefix", datatype=ScalarDatatype.TAGSTRING)],
                submodules=[
                    _opmessage_instance("MsgA", prefix_reference="UnitPrefix", ack="Alarm1", info="InfoA"),
                ],
                moduledef=None,
                modulecode=None,
                origin_file="Root.s",
            ),
            ModuleTypeDef(
                name="UnitB",
                moduleparameters=[],
                localvariables=[Variable(name="UnitPrefix", datatype=ScalarDatatype.TAGSTRING)],
                submodules=[
                    _opmessage_instance("MsgB", prefix_reference="UnitPrefix", ack="Alarm1", info="InfoB"),
                ],
                moduledef=None,
                modulecode=None,
                origin_file="Root.s",
            ),
        ],
        submodules=[
            ModuleTypeInstance(header=_hdr("UnitAInst"), moduletype_name="UnitA", parametermappings=[]),
            ModuleTypeInstance(header=_hdr("UnitBInst"), moduletype_name="UnitB", parametermappings=[]),
        ],
        origin_file="Root.s",
    )

    assert _issues("alarm.duplicate_message_tag", bp) == []


@pytest.mark.parametrize(
    ("moduletype_name", "delimiter", "expected_tag"),
    [
        ("EventP2", ".", "Area.Alarm1"),
        ("EventP3", ".", "Area.Alarm1"),
        ("RegularSystemAlarm", None, "AreaAlarm1"),
    ],
)
def test_duplicate_event_tag_reports_every_supported_event_type(
    moduletype_name: str,
    delimiter: str | None,
    expected_tag: str,
) -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[_event_typedef(moduletype_name, with_delimiter=delimiter is not None)],
        submodules=[
            _event_instance(
                "EventA",
                moduletype_name=moduletype_name,
                prefix="Area",
                delimiter=delimiter,
                event_name="Alarm1",
            ),
            _event_instance(
                "EventB",
                moduletype_name=moduletype_name,
                prefix="Area",
                delimiter=delimiter,
                event_name="Alarm1",
            ),
        ],
        origin_file="Root.s",
    )

    issues = _issues("alarm.duplicate_event_tag", bp)

    assert len(issues) == 2
    for issue in issues:
        assert f"Event tag '{expected_tag}' is used by more than one event source" in issue.message
        assert (issue.data or {})["tag"] == expected_tag
        assert (issue.data or {})["locations"] == ["Root.EventA", "Root.EventB"]


def test_duplicate_event_tag_ignores_different_event_names() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[_event_typedef("EventP2", with_delimiter=True)],
        submodules=[
            _event_instance("EventA", moduletype_name="EventP2", prefix="Area", delimiter=".", event_name="Alarm1"),
            _event_instance("EventB", moduletype_name="EventP2", prefix="Area", delimiter=".", event_name="Alarm2"),
        ],
        origin_file="Root.s",
    )

    assert _issues("alarm.duplicate_event_tag", bp) == []


def test_duplicate_message_tag_ignores_an_unmapped_prefix() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[_opmessage_typedef()],
        submodules=[
            _opmessage_instance("MsgA", ack="Alarm1", info="InfoA"),
            _opmessage_instance("MsgB", ack="Alarm1", info="InfoB"),
        ],
        origin_file="Root.s",
    )

    assert _issues("alarm.duplicate_message_tag", bp) == []


def test_duplicate_message_tag_composes_an_empty_literal_suffix() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[_opmessage_typedef()],
        submodules=[
            _opmessage_instance("MsgA", prefix_literal="Area", ack="", info="InfoA"),
            _opmessage_instance("MsgB", prefix_literal="Area", ack="", info="InfoB"),
        ],
        origin_file="Root.s",
    )

    issues = _issues("alarm.duplicate_message_tag", bp)

    assert len(issues) == 2
    for issue in issues:
        assert "Message tag 'Area_' is used by more than one message source" in issue.message
        assert "literal parameter mapping" not in issue.message

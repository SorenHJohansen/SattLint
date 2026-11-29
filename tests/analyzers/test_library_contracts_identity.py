# These tests build synthetic parsed AST values inline.
# pyright: reportPrivateUsage=false

from __future__ import annotations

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

from sattlint.analyzers.library_contracts import analyze_library_contracts
from sattlint.analyzers.library_contracts._mappings import ContractResolver
from sattlint.utils.casefolding import identifier_key

type NestedModule = SingleModule | FrameModule | ModuleTypeInstance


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


def _reference_mapping(target: str, source: str, *, is_global: bool = False) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=is_global,
        source=_varref(source),
        source_literal=None,
    )


def _moduletype(name: str, *, parameter_names: tuple[str, ...] = ("Name", "Usage")) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[
            Variable(name=parameter_name, datatype=ScalarDatatype.IDENTSTRING) for parameter_name in parameter_names
        ],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )


def _instance(
    name: str,
    moduletype_name: str,
    mappings: list[ParameterMapping] | None = None,
) -> ModuleTypeInstance:
    return ModuleTypeInstance(
        header=_hdr(name),
        moduletype_name=moduletype_name,
        parametermappings=mappings or [],
    )


def _picture(
    moduletype_defs: list[ModuleTypeDef],
    submodules: list[NestedModule] | None = None,
) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        moduletype_defs=moduletype_defs,
        submodules=submodules or [],
    )


# ---------------------------------------------------------------------------
# Check 4: PBIOLib hardware identity
# ---------------------------------------------------------------------------


def test_io_name_exact_match_passes() -> None:
    picture = _picture(
        [_moduletype("dim16")],
        [_instance("Slot3", "dim16", [_value_mapping("Name", "Slot3")])],
    )

    assert analyze_library_contracts(picture).issues == []


def test_io_name_case_insensitive_match_passes() -> None:
    picture = _picture(
        [_moduletype("dim16")],
        [_instance("Slot3", "dim16", [_value_mapping("Name", "slot3")])],
    )

    assert analyze_library_contracts(picture).issues == []


def test_io_name_different_literal_reports_one_issue() -> None:
    picture = _picture(
        [_moduletype("dim16")],
        [_instance("Slot3", "dim16", [_value_mapping("Name", "Slot4")])],
    )

    issues = analyze_library_contracts(picture).issues

    assert len(issues) == 1
    assert issues[0].kind == "library.io_name_mismatch"
    assert issues[0].message == (
        "I/O module name 'Slot4' does not match the instance name 'Slot3'; "
        "the rack will not find this module under that name."
    )
    assert issues[0].module_path == ["Root", "Slot3"]


def test_io_name_variable_mapping_passes() -> None:
    picture = _picture(
        [_moduletype("dim16")],
        [_instance("Slot3", "dim16", [_reference_mapping("Name", "ConfiguredName")])],
    )

    assert analyze_library_contracts(picture).issues == []


def test_io_name_global_mapping_passes() -> None:
    picture = _picture(
        [_moduletype("dim16")],
        [_instance("Slot3", "dim16", [_reference_mapping("Name", "ConfiguredName", is_global=True)])],
    )

    assert analyze_library_contracts(picture).issues == []


def test_io_name_without_mapping_passes() -> None:
    picture = _picture(
        [_moduletype("dim16")],
        [_instance("Slot3", "dim16")],
    )

    assert analyze_library_contracts(picture).issues == []


def test_non_pbiolib_type_with_name_parameter_passes() -> None:
    picture = _picture(
        [_moduletype("OpMessage")],
        [_instance("Slot3", "OpMessage", [_value_mapping("Name", "DifferentName")])],
    )

    assert analyze_library_contracts(picture).issues == []


# ---------------------------------------------------------------------------
# Check 5: DispHeader.Usage
# ---------------------------------------------------------------------------


def test_dispheader_control_passes() -> None:
    picture = _picture(
        [_moduletype("DispHeader")],
        [_instance("Header1", "DispHeader", [_value_mapping("Usage", "Control")])],
    )

    assert analyze_library_contracts(picture).issues == []


def test_dispheader_master_passes() -> None:
    picture = _picture(
        [_moduletype("DispHeader")],
        [_instance("Header1", "DispHeader", [_value_mapping("Usage", "Master")])],
    )

    assert analyze_library_contracts(picture).issues == []


def test_dispheader_empty_passes() -> None:
    picture = _picture(
        [_moduletype("DispHeader")],
        [_instance("Header1", "DispHeader", [_value_mapping("Usage", "")])],
    )

    assert analyze_library_contracts(picture).issues == []


def test_dispheader_invalid_usage_reports_one_issue() -> None:
    picture = _picture(
        [_moduletype("DispHeader")],
        [_instance("Header1", "DispHeader", [_value_mapping("Usage", "Status")])],
    )

    issues = analyze_library_contracts(picture).issues

    assert len(issues) == 1
    assert issues[0].kind == "library.usage_value_invalid"
    assert issues[0].message == ("DispHeader Usage 'Status' is not one of the documented values 'Control' or 'Master'.")
    assert issues[0].module_path == ["Root", "Header1"]


def test_dispheader_variable_mapping_passes() -> None:
    picture = _picture(
        [_moduletype("DispHeader")],
        [_instance("Header1", "DispHeader", [_reference_mapping("Usage", "ConfiguredUsage")])],
    )

    assert analyze_library_contracts(picture).issues == []


# ---------------------------------------------------------------------------
# Walk and report coverage
# ---------------------------------------------------------------------------


def test_instances_inside_modules_and_moduletype_defs_are_checked() -> None:
    panel = SingleModule(
        header=_hdr("Panel"),
        submodules=[_instance("Slot9", "dim16", [_value_mapping("Name", "Slot8")])],
    )
    rack = FrameModule(
        header=_hdr("Rack"),
        submodules=[_instance("Slot7", "dim16", [_value_mapping("Name", "Slot7")])],
    )
    moduletype = ModuleTypeDef(
        name="Container",
        moduleparameters=[],
        localvariables=[],
        submodules=[_instance("Slot5", "dim16", [_value_mapping("Name", "Slot4")])],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    picture = _picture([_moduletype("dim16"), moduletype], [panel, rack])

    issues = analyze_library_contracts(picture).issues

    assert [issue.module_path for issue in issues] == [
        ["Root", "Panel", "Slot9"],
        ["Root", "TypeDef:Container", "Slot5"],
    ]


def test_report_summary_counts_and_site() -> None:
    picture = _picture(
        [_moduletype("dim16"), _moduletype("DispHeader")],
        [
            _instance("Slot3", "dim16", [_value_mapping("Name", "Slot4")]),
            _instance("Header1", "DispHeader", [_value_mapping("Usage", "Status")]),
        ],
    )

    report = analyze_library_contracts(picture)
    summary = report.summary()

    assert report.name == "Root"
    assert "Report: Library contracts" in summary
    assert "Status: issues" in summary
    assert "library.io_name_mismatch: 1" in summary
    assert "library.usage_value_invalid: 1" in summary
    assert "[Root.Slot3]" in summary
    assert "[Root.Header1]" in summary


def test_report_summary_without_issues_reports_ok() -> None:
    report = analyze_library_contracts(_picture([]))

    summary = report.summary()

    assert "Status: ok" in summary
    assert "No library contract issues found." in summary


def test_moduletype_identity_keeps_casefold_collisions_in_their_own_library() -> None:
    lower = _moduletype("Straße")
    lower.origin_lib = "LibA"
    lower.origin_file = "LibA.s"
    upper = _moduletype("STRASSE")
    upper.origin_lib = "LibB"
    upper.origin_file = "LibB.s"
    picture = _picture([lower, upper])

    resolver = ContractResolver(picture)

    # The two spellings are distinct parser identities, so the resolver keeps
    # them in separate buckets instead of merging one library's type into the
    # other's.
    assert set(resolver._moduletype_index) == {identifier_key("Straße"), identifier_key("STRASSE")}
    assert resolver._moduletype_index[identifier_key("Straße")] == [lower]
    assert resolver._moduletype_index[identifier_key("STRASSE")] == [upper]

    instance = _instance("Slot", "Straße")
    assert resolver.resolve_moduletype(instance, current_library="LibA") is lower
    upper_instance = _instance("Slot", "STRASSE")
    assert resolver.resolve_moduletype(upper_instance, current_library="LibB") is upper

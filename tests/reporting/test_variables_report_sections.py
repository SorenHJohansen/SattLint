# pyright: reportPrivateUsage=false
"""Variable report sections must describe what they count."""

from __future__ import annotations

import pytest
from sattline_parser.models.ast_model import ScalarDatatype, Variable

from sattlint.reporting import _variables_report_rendering as rendering
from sattlint.reporting.target_report import normalize_report_target_name
from sattlint.reporting.variables_report import (
    _SECTION_RENDERERS,
    DEFAULT_VARIABLE_ANALYSIS_KINDS,
    RETIRED_VARIABLE_ANALYSIS_KINDS,
    DatatypeDuplicationIssue,
    IssueKind,
    MagicNumberIssue,
    MinMaxMappingMismatchIssue,
    NestedRecordCandidateIssue,
    ReadBeforeWriteIssue,
    RecordComponentOrderIssue,
    ResetContaminationIssue,
    UnknownParameterTargetIssue,
    UnusedDatatypeFieldIssue,
    UnusedDatatypeIssue,
    UnusedIssue,
    VariableIssue,
    VariablesReport,
)
from sattlint.types import VariableId


def _variable(name: str, datatype: str = "Integer") -> Variable:
    return Variable(name=name, datatype=datatype)


def test_every_issue_kind_has_a_section_renderer() -> None:
    assert set(_SECTION_RENDERERS) == set(IssueKind)


def test_default_visibility_includes_every_active_variable_kind() -> None:
    for kind in (
        IssueKind.WRITE_WITHOUT_EFFECT,
        IssueKind.GLOBAL_SCOPE_MINIMIZATION,
        IssueKind.HIDDEN_GLOBAL_COUPLING,
        IssueKind.HIGH_FAN_IN_OUT,
    ):
        assert kind in DEFAULT_VARIABLE_ANALYSIS_KINDS

    assert IssueKind.PROCEDURE_STATUS not in DEFAULT_VARIABLE_ANALYSIS_KINDS
    assert IssueKind.IMPLICIT_LATCH not in DEFAULT_VARIABLE_ANALYSIS_KINDS
    assert IssueKind.PROCEDURE_STATUS in RETIRED_VARIABLE_ANALYSIS_KINDS
    assert IssueKind.IMPLICIT_LATCH in RETIRED_VARIABLE_ANALYSIS_KINDS


def test_status_and_issue_count_describe_the_same_findings() -> None:
    report = VariablesReport(
        basepicture_name="BasePicture",
        issues=[UnusedIssue(module_path=["BasePicture"], variable=_variable("Hidden"))],
        visible_kinds=frozenset({IssueKind.MAGIC_NUMBER}),
    )

    summary = report.summary()

    assert "Status: ok" in summary
    assert "Issues: 0" in summary
    assert "Status: issues" not in summary


def test_min_max_table_keeps_columns_aligned_for_missing_variables() -> None:
    issues = [
        MinMaxMappingMismatchIssue(
            module_path=["BasePicture", "Wrapper", "LongerLeaf"],
            variable=_variable("LevelMax"),
            source_variable=_variable("LevelMin"),
            role="moduleparameter",
        ),
        MinMaxMappingMismatchIssue(
            module_path=["BasePicture", "Leaf"],
            variable=_variable("TargetB"),
            role="moduleparameter",
        ),
    ]

    lines: list[str] = []
    rendering.render_table_issue_rows(lines, issues, True, include_target_type=False)

    header, separator, first_row, second_row = lines
    assert len(separator) == len(header.strip()) + len("        ")
    assert first_row.index("LevelMin") == header.index("Source Var")
    assert second_row.index("?") == header.index("Source Var")
    assert first_row.index("LevelMax") == header.index("Target Var")
    assert second_row.index("TargetB") == header.index("Target Var")


def test_empty_module_path_uses_one_label() -> None:
    assert rendering.format_location([]) == "?"


def test_table_locations_use_one_path_spelling() -> None:
    issues = [
        MinMaxMappingMismatchIssue(
            module_path=["BasePicture", "TypeDef:PicklistType"],
            variable=_variable("Target"),
            source_variable=_variable("Source"),
            role="moduleparameter",
        )
    ]

    moduletype_lines: list[str] = []
    rendering.render_table_issue_rows(moduletype_lines, issues, True, include_target_type=False)
    singlemodule_lines: list[str] = []
    rendering.render_table_issue_rows(singlemodule_lines, issues, False, include_target_type=False)

    assert "BasePicture.TypeDef:PicklistType" in moduletype_lines[2]
    assert "BasePicture.PicklistType" in singlemodule_lines[2]
    assert "BasePicture.TypeDef:PicklistType" not in singlemodule_lines[2]


def test_duplicated_datatype_rows_sort_case_insensitively() -> None:
    issues: list[DatatypeDuplicationIssue | NestedRecordCandidateIssue] = [
        DatatypeDuplicationIssue(
            module_path=["BasePicture", "A"],
            variable=_variable("One", "BetaType"),
            duplicate_count=2,
            duplicate_locations=[],
        ),
        DatatypeDuplicationIssue(
            module_path=["BasePicture", "B"],
            variable=_variable("Two", "alphaType"),
            duplicate_count=2,
            duplicate_locations=[],
        ),
    ]

    lines: list[str] = []
    rendering.render_datatype_duplication_rows(lines, issues, True)

    assert "alphaType" in lines[0]
    assert "BetaType" in lines[2]


def test_sorting_sensitive_datatypes_collapse_case_variants() -> None:
    issues: list[VariableIssue] = [
        RecordComponentOrderIssue(
            module_path=["BasePicture", "A"],
            variable=_variable("Recipe"),
            datatype_name="RecipeType",
        ),
        RecordComponentOrderIssue(
            module_path=["BasePicture", "B"],
            variable=_variable("Recipe"),
            datatype_name="recipetype",
        ),
    ]

    report = VariablesReport(basepicture_name="BasePicture", issues=issues)

    summary = report.summary()

    assert summary.count("      * ") == 1


def test_target_name_normalization_renames_both_label_shapes() -> None:
    class _NameOnlyReport:
        def __init__(self) -> None:
            self.name = "BasePicture"

    report = VariablesReport(basepicture_name="BasePicture", issues=[])
    named_report = _NameOnlyReport()

    assert normalize_report_target_name(report, "Demo") is report
    assert report.basepicture_name == "Demo"
    assert normalize_report_target_name(named_report, "Demo") is named_report
    assert named_report.name == "Demo"
    assert normalize_report_target_name("plain", "Demo") == "plain"
    assert normalize_report_target_name(report, "") is report
    assert report.basepicture_name == "Demo"


def test_min_max_table_with_target_types_reports_declared_and_missing_types() -> None:
    issues = [
        MinMaxMappingMismatchIssue(
            module_path=["BasePicture", "TypeDef:PicklistType"],
            variable=_variable("LevelMax", "real"),
            source_variable=_variable("LevelMin", "integer"),
            role="moduleparameter",
        ),
        MinMaxMappingMismatchIssue(
            module_path=["BasePicture", "Leaf"],
            variable=_variable("TargetB", "real"),
            role="moduleparameter",
        ),
    ]

    lines: list[str] = []
    rendering.render_table_issue_rows(lines, issues, True, include_target_type=True)

    header, separator, first_row, second_row = lines
    assert header.startswith("        Location")
    assert "Source Var  Type" in header
    assert "Target Var  Type" in header
    assert len(separator) == len(header.strip()) + len("        ")
    assert first_row.split() == [
        "BasePicture.TypeDef:PicklistType",
        "LevelMin",
        "integer",
        "=>",
        "LevelMax",
        "real",
    ]
    assert second_row.split() == ["BasePicture.Leaf", "?", "?", "=>", "TargetB", "real"]
    assert first_row.index("LevelMin") == header.index("Source Var")
    assert first_row.index("integer") == header.index("Type")
    assert first_row.index("LevelMax") == header.index("Target Var")
    target_type_column = header.index("Type", header.index("Target Var"))
    assert first_row.index("real") == target_type_column
    assert second_row.index("real") == target_type_column


@pytest.mark.parametrize(
    ("init_value", "init_is_duration", "expected_init_text"),
    [
        ({"Time_Value": "12:00"}, False, "'12:00'"),
        ({"Time_Value": None}, False, "{'Time_Value': None}"),
        ({"Other": "1"}, False, "{'Other': '1'}"),
        ("Draft", False, "'Draft'"),
        ("5s", True, "5s"),
    ],
)
def test_local_variable_init_values_render_literals_and_duration_text(
    init_value: dict[str, str | None] | str,
    init_is_duration: bool,
    expected_init_text: str,
) -> None:
    variable = Variable(
        name="Count",
        datatype=ScalarDatatype.INTEGER,
        init_value=init_value,
        init_is_duration=init_is_duration,
    )
    issue = UnusedIssue(module_path=["BasePicture", "Unit"], variable=variable, role="localvariable")

    assert (
        rendering.format_issue(issue) == f"BasePicture.Unit :: localvariable Count (integer, init={expected_init_text})"
    )


def test_reset_contamination_issue_appends_sequence_and_reset_variable() -> None:
    issue = ResetContaminationIssue(
        module_path=["BasePicture", "Unit"],
        variable=_variable("Counter"),
        role="state",
        sequence_name="Fill",
        reset_variable=VariableId("ResetValue"),
    )

    assert rendering.format_issue(issue) == (
        "BasePicture.Unit :: Counter (integer) | state | sequence=Fill | reset=ResetValue"
    )


def test_datatype_issues_render_field_and_whole_type_names() -> None:
    lines: list[str] = []
    rendering.render_formatted_issue_rows(
        lines,
        [
            UnusedDatatypeFieldIssue(
                module_path=["BasePicture", "Unit"],
                datatype_name="RecipeType",
                field_path="Speed",
            ),
            UnusedDatatypeIssue(module_path=["BasePicture", "Unit"], datatype_name="RecipeType"),
        ],
        True,
    )

    assert lines == [
        "        * BasePicture.Unit :: RecipeType.Speed",
        "        * BasePicture.Unit :: RecipeType.?",
    ]


def test_magic_number_without_recorded_span_renders_unknown_position() -> None:
    issue = MagicNumberIssue(module_path=["BasePicture", "Unit"], literal_value=42)

    assert rendering.format_issue(issue) == "BasePicture.Unit :: 42 (line ?, col ?)"


def test_role_only_issues_render_their_role_and_fall_back_to_issue() -> None:
    assert (
        rendering.format_issue(
            ReadBeforeWriteIssue(
                module_path=["BasePicture", "Unit"],
                role="state",
                site="Unit",
                context="startup",
            )
        )
        == "BasePicture.Unit :: state"
    )
    assert (
        rendering.format_issue(
            ReadBeforeWriteIssue(module_path=["BasePicture", "Unit"], site="Unit", context="startup")
        )
        == "BasePicture.Unit :: issue"
    )
    assert (
        rendering.format_issue(UnknownParameterTargetIssue(module_path=["BasePicture", "Unit"], role="moduleparameter"))
        == "BasePicture.Unit :: moduleparameter"
    )


def test_unlisted_issue_kind_renders_its_machine_kind() -> None:
    issue = NestedRecordCandidateIssue(
        module_path=["BasePicture", "Unit"],
        field_names=("Speed", "Torque"),
        record_names=("DriveType",),
    )

    assert rendering.format_issue(issue) == "BasePicture.Unit :: datatype_duplication"


def test_record_component_order_skips_non_record_issues_and_anytype() -> None:
    lines: list[str] = []
    rendering.append_record_component_order_dependence(
        lines,
        "Sorting-sensitive datatypes",
        [
            UnusedIssue(module_path=["BasePicture", "Unit"], variable=_variable("Counter")),
            RecordComponentOrderIssue(
                module_path=["BasePicture", "Unit"],
                variable=_variable("Recipe", "AnyType"),
                datatype_name="AnyType",
            ),
            RecordComponentOrderIssue(
                module_path=["BasePicture", "Unit"],
                variable=_variable("Recipe", "RecipeType"),
                datatype_name="RecipeType",
            ),
        ],
    )

    assert lines == ["  - Sorting-sensitive datatypes (1):", "      * RecipeType"]

# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

from pathlib import Path

from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FrameModule,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    Variable,
)

from sattlint.analyzers.icf import (
    parse_icf_file,
    validate_icf_entries_against_program,
)
from sattlint.reporting.icf_report import (
    ICFDriftCountMismatch,
    ICFDriftEntry,
    ICFDriftEntryChange,
    ICFDriftOrderingMismatch,
    ICFEntry,
    ICFSkippedEntry,
    ICFUnitDrift,
    ICFValidationIssue,
    ICFValidationReport,
    _format_drift_detail,
    _format_issue_detail,
)


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _entry(
    key: str,
    value: str,
    *,
    line_no: int = 1,
    section: str | None = None,
    unit: str | None = None,
    journal: str | None = None,
    group: str | None = None,
) -> ICFEntry:
    return ICFEntry(
        file_path=Path("Program.icf"),
        line_no=line_no,
        section=section,
        key=key,
        value=value,
        unit=unit,
        journal=journal,
        group=group,
    )


def test_parse_icf_file_tracks_unit_journal_and_group_context(tmp_path: Path):
    icf_file = tmp_path / "Program.icf"
    icf_file.write_text(
        "[Unit Unit221A]\n"
        "[Journal HygienicStatus]\n"
        "[Group JournalData_DCStoMES]\n"
        "OPR_ID=F::Program:StartMaster.Unit221A.HygienicStatus.T.OPR_ID\n",
        encoding="utf-8",
    )

    entries = parse_icf_file(icf_file)

    assert len(entries) == 1
    assert entries[0].unit == "Unit221A"
    assert entries[0].journal == "HygienicStatus"
    assert entries[0].group == "JournalData_DCStoMES"


def test_icf_validation_reports_valid_and_invalid_entries():
    record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[Variable(name="FieldA", datatype=ScalarDatatype.INTEGER)],
    )

    unit = SingleModule(
        header=_header("Unit"),
        moduledef=None,
        localvariables=[Variable(name="T", datatype="Rec")],
    )

    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[record],
        submodules=[unit],
    )

    entries = [
        ICFEntry(
            file_path=Path("Program.icf"),
            line_no=1,
            section=None,
            key="Tag1",
            value="Program:Unit.T.FieldA",
        ),
        ICFEntry(
            file_path=Path("Program.icf"),
            line_no=2,
            section=None,
            key="Tag2",
            value="Program:Unit.T.Missing",
        ),
    ]

    report = validate_icf_entries_against_program(
        bp,
        entries,
        expected_program="Program",
    )
    assert report.valid_entries == 1
    assert len(report.issues) == 1
    assert report.issues[0].reason == "invalid field path"


def test_icf_validation_skips_placeholder_h_dot_value():
    bp = BasePicture(
        header=_header("IsoFK3"),
        submodules=[SingleModule(header=_header("Unit265A"), moduledef=None)],
    )

    entries = [
        _entry(
            "Fyld_TidTotal",
            "H::.",
            unit="Unit265A",
            journal="CRY_Fyld1 ,CRY_Fyld1",
            group="JournalData_Parameters",
        ),
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="IsoFK3")

    assert report.skipped_entries == 1
    assert report.valid_entries == 0
    assert len(report.skipped_details) == 1
    assert report.skipped_details[0].reason == "placeholder value"
    assert not any(issue.reason == "program mismatch" for issue in report.issues)
    summary = report.summary()
    assert "Skipped entries:" in summary
    assert "placeholder value (matches placeholder pattern X::.)" in summary


def test_icf_validation_reports_unparseable_reference_as_skipped_detail():
    bp = BasePicture(
        header=_header("Program"),
        submodules=[SingleModule(header=_header("Unit"), moduledef=None)],
    )

    entries = [
        _entry(
            "Tag1",
            "free_text_without_program_path",
            unit="Unit",
            journal="JournalA",
            group="JournalData_DCStoMES",
        ),
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="Program")

    assert report.skipped_entries == 1
    assert report.valid_entries == 0
    assert len(report.skipped_details) == 1
    assert report.skipped_details[0].reason == "unparseable SattLine reference"
    assert report.skipped_details[0].detail == "expected Program:Path value"
    summary = report.summary()
    assert "Skipped entries:" in summary
    assert "unparseable SattLine reference (expected Program:Path value)" in summary


def test_icf_validation_placeholder_is_skipped_not_treated_as_a_missing_field():
    fill_record = DataType(
        name="FillRecord",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="Tid_Start", datatype=ScalarDatatype.TIME),
            Variable(name="Fyld_TidTotal", datatype=ScalarDatatype.REAL),
        ],
    )
    dv = DataType(
        name="DvRecord",
        description=None,
        datecode=None,
        var_list=[Variable(name="CRY_Fyld1", datatype="FillRecord")],
    )
    unit = SingleModule(
        header=_header("Unit265A"),
        moduledef=None,
        localvariables=[Variable(name="Dv", datatype="DvRecord")],
    )
    bp = BasePicture(
        header=_header("IsoFK3"),
        datatype_defs=[fill_record, dv],
        submodules=[unit],
    )

    entries = [
        _entry(
            "Tid_Start",
            "IsoFK3:Unit265A.Dv.CRY_Fyld1.Tid_Start",
            unit="Unit265A",
            journal="CRY_Fyld1 ,CRY_Fyld1",
            group="JournalData_Parameters",
        ),
        _entry(
            "Fyld_TidTotal",
            "H::.",
            line_no=2,
            unit="Unit265A",
            journal="CRY_Fyld1 ,CRY_Fyld1",
            group="JournalData_Parameters",
        ),
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="IsoFK3")

    assert report.skipped_entries == 1
    assert not any(issue.reason == "missing journal parameter fields" for issue in report.issues)


def test_icf_validation_rejects_mixed_value_prefix_letters_in_one_file():
    record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[Variable(name="FieldA", datatype=ScalarDatatype.INTEGER)],
    )
    unit = SingleModule(
        header=_header("Unit"),
        moduledef=None,
        localvariables=[Variable(name="T", datatype="Rec")],
    )
    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[record],
        submodules=[unit],
    )

    entries = [
        _entry("Tag1", "F::Program:Unit.T.FieldA", unit="Unit"),
        _entry("Tag2", "A::Program:Unit.T.FieldA", line_no=2, unit="Unit"),
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="Program")

    assert report.valid_entries == 2
    assert len(report.issues) == 1
    assert report.issues[0].reason == "mixed ICF value prefix letters"
    assert report.issues[0].detail == "found multiple ICF value prefix letters in file: A::, F::"
    summary = report.summary()
    assert "mixed ICF value prefix letters" in summary
    assert "found multiple ICF value prefix letters in file: A::, F::" in summary


def test_icf_validation_marks_unresolved_module_segment_in_detail():
    display = SingleModule(
        header=_header("Display"),
        moduledef=None,
    )
    level2 = FrameModule(header=_header("L2"), submodules=[display])
    level1 = FrameModule(header=_header("L1"), submodules=[level2])
    unit = SingleModule(
        header=_header("Unit"),
        moduledef=None,
        submodules=[level1],
    )
    start_master = FrameModule(header=_header("StartMaster"), submodules=[unit])
    bp = BasePicture(
        header=_header("Program"),
        submodules=[start_master],
    )

    entries = [
        ICFEntry(
            file_path=Path("Program.icf"),
            line_no=1,
            section=None,
            key="Tag1",
            value="Program:StartMaster.Unit.L1.L2.Dilute.T.OPR_ID",
        )
    ]

    report = validate_icf_entries_against_program(
        bp,
        entries,
        expected_program="Program",
    )

    assert report.valid_entries == 0
    assert len(report.issues) == 1
    assert report.issues[0].reason == "unresolved path"
    assert ">>Dilute<<" in (report.issues[0].detail or "")
    assert "Valid next segments" in (report.issues[0].detail or "")


def test_icf_validation_prefers_draft_moduletype_locals_after_instance_path_resolution():
    dilute_log = DataType(
        name="DiluteLogType",
        description=None,
        datecode=None,
        var_list=[Variable(name="RunNumber", datatype=ScalarDatatype.INTEGER)],
    )

    transfer_fallback = ModuleTypeDef(
        name="TransferType",
        origin_lib="ProjectLib",
        origin_file="ModullLib.x",
        localvariables=[],
    )
    transfer_source = ModuleTypeDef(
        name="TransferType",
        origin_lib="ProjectLib",
        origin_file="DiluteLib.s",
        localvariables=[Variable(name="Dilute", datatype="DiluteLogType")],
    )
    wrapper = ModuleTypeDef(
        name="WrapperType",
        origin_lib="ProjectLib",
        origin_file="DiluteLib.s",
        submodules=[ModuleTypeInstance(header=_header("Transfer"), moduletype_name="TransferType")],
    )

    bp = BasePicture(
        header=_header("Program"),
        origin_lib="AppLib",
        origin_file="Root.s",
        datatype_defs=[dilute_log],
        moduletype_defs=[transfer_fallback, transfer_source, wrapper],
        submodules=[ModuleTypeInstance(header=_header("Wrapper"), moduletype_name="WrapperType")],
    )

    entries = [
        ICFEntry(
            file_path=Path("Program.icf"),
            line_no=1,
            section=None,
            key="Tag1",
            value="Program:Wrapper.Transfer.Dilute.RunNumber",
        ),
    ]

    report = validate_icf_entries_against_program(
        bp,
        entries,
        expected_program="Program",
    )

    assert report.valid_entries == 1
    assert report.issues == []


def test_icf_validation_requires_simple_leaf_datatype():
    record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[Variable(name="FieldA", datatype=ScalarDatatype.INTEGER)],
    )

    unit = SingleModule(
        header=_header("Unit"),
        moduledef=None,
        localvariables=[
            Variable(name="Simple", datatype=ScalarDatatype.REAL),
            Variable(name="Complex", datatype="Rec"),
        ],
    )

    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[record],
        submodules=[unit],
    )

    entries = [
        ICFEntry(
            file_path=Path("Program.icf"),
            line_no=1,
            section=None,
            key="Tag1",
            value="Program:Unit.Simple",
        ),
        ICFEntry(
            file_path=Path("Program.icf"),
            line_no=2,
            section=None,
            key="Tag2",
            value="Program:Unit.Complex",
        ),
        ICFEntry(
            file_path=Path("Program.icf"),
            line_no=3,
            section=None,
            key="Tag3",
            value="Program:Unit.Complex.FieldA",
        ),
    ]

    report = validate_icf_entries_against_program(
        bp,
        entries,
        expected_program="Program",
    )

    assert report.valid_entries == 2
    assert len(report.issues) == 1
    assert report.issues[0].reason == "invalid field path"
    assert report.issues[0].detail == "non-simple datatype Rec referenced without field path"


def test_icf_validation_exposes_resolved_entries_for_reuse():
    record = DataType(
        name="Rec",
        description=None,
        datecode=None,
        var_list=[Variable(name="FieldA", datatype=ScalarDatatype.INTEGER)],
    )

    unit = SingleModule(
        header=_header("Unit"),
        moduledef=None,
        localvariables=[Variable(name="T", datatype="Rec")],
    )

    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[record],
        submodules=[unit],
    )

    entries = [
        ICFEntry(
            file_path=Path("Program.icf"),
            line_no=1,
            section="JournalData_DCStoMES",
            key="Tag1",
            value="Program:Unit.T.FieldA",
        ),
    ]

    report = validate_icf_entries_against_program(
        bp,
        entries,
        expected_program="Program",
    )

    assert report.valid_entries == 1
    assert len(report.resolved_entries) == 1
    assert report.resolved_entries[0].module_path == ["Program", "Unit"]
    assert report.resolved_entries[0].field_path == "FieldA"
    assert report.resolved_entries[0].leaf_name == "FieldA"
    assert report.resolved_entries[0].datatype is ScalarDatatype.INTEGER


def test_icf_validation_flags_unit_and_group_mismatches():
    channel = DataType(
        name="Channel",
        description=None,
        datecode=None,
        var_list=[Variable(name="OPR_ID", datatype=ScalarDatatype.INTEGER)],
    )
    journal = DataType(
        name="JournalRecord",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="T", datatype="Channel"),
            Variable(name="S", datatype="Channel"),
            Variable(name="J", datatype=ScalarDatatype.INTEGER),
        ],
    )
    unit = SingleModule(
        header=_header("Unit221A"),
        moduledef=None,
        localvariables=[Variable(name="HygienicStatus", datatype="JournalRecord")],
    )
    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[channel, journal],
        submodules=[unit],
    )

    entries = [
        _entry(
            "OPR_ID",
            "Program:Unit221A.HygienicStatus.T.OPR_ID",
            unit="Unit221B",
            journal="HygienicStatus",
            group="JournalData_DCStoMES",
        ),
        _entry(
            "Tag1",
            "Program:Unit221A.HygienicStatus.OPR_ID",
            line_no=2,
            unit="Unit221A",
            journal="OtherJournal",
            group="JournalData_Parameters",
        ),
        _entry(
            "OPR_ID",
            "Program:Unit221A.HygienicStatus.S.OPR_ID",
            line_no=3,
            unit="Unit221A",
            journal="HygienicStatus",
            group="JournalData_DCStoMES",
        ),
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="Program")
    reasons = [issue.reason for issue in report.issues]

    assert "unit tag mismatch" in reasons
    assert "group tag mismatch" in reasons


def test_icf_validation_accepts_a_partial_journal_parameter_group():
    channel = DataType(
        name="Channel",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="OPR_ID", datatype=ScalarDatatype.INTEGER),
            Variable(name="CR_ID", datatype=ScalarDatatype.INTEGER),
            Variable(name="CYCLE", datatype=ScalarDatatype.INTEGER),
            Variable(name="SEQ", datatype=ScalarDatatype.INTEGER),
            Variable(name="TRY", datatype=ScalarDatatype.INTEGER),
            Variable(name="TIME", datatype=ScalarDatatype.TIME),
        ],
    )
    dilute = DataType(
        name="DiluteRecord",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="RunNumber", datatype=ScalarDatatype.INTEGER),
            Variable(name="Duration", datatype=ScalarDatatype.INTEGER),
            Variable(name="PWVolume", datatype=ScalarDatatype.REAL),
        ],
    )
    unit = SingleModule(
        header=_header("Unit221X"),
        moduledef=None,
        localvariables=[
            Variable(name="T", datatype="Channel"),
            Variable(name="Dilute", datatype="DiluteRecord"),
        ],
    )
    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[channel, dilute],
        submodules=[unit],
    )

    identity_keys = ("OPR_ID", "CR_ID", "CYCLE", "SEQ", "TRY", "TIME")
    entries = [
        _entry(
            key,
            f"Program:Unit221X.T.{key}",
            line_no=line_no,
            unit="Unit221X",
            journal="Transfer",
            group="JournalData_DCStoMES",
        )
        for line_no, key in enumerate(identity_keys, start=1)
    ]
    entries.append(
        _entry(
            "RunNumber",
            "Program:Unit221X.Dilute.RunNumber",
            line_no=7,
            unit="Unit221X",
            journal="Transfer",
            group="JournalData_Parameters",
        )
    )

    report = validate_icf_entries_against_program(bp, entries, expected_program="Program")

    assert report.valid_entries == len(entries)
    assert report.issues == []
    assert not any(issue.reason == "missing journal parameter fields" for issue in report.issues)


def test_icf_validation_accepts_a_partial_nested_journal_parameter_group():
    cry_fill = DataType(
        name="CryFillRecord",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="Tid_Start", datatype=ScalarDatatype.TIME),
            Variable(name="Tid_Stop", datatype=ScalarDatatype.TIME),
        ],
    )
    dv = DataType(
        name="DvRecord",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="AIT001AlarmEnable", datatype=ScalarDatatype.BOOLEAN),
            Variable(name="CRY_Fyld1", datatype="CryFillRecord"),
        ],
    )
    unit = SingleModule(
        header=_header("Unit265A"),
        moduledef=None,
        localvariables=[Variable(name="Dv", datatype="DvRecord")],
    )
    bp = BasePicture(
        header=_header("IsoFK3"),
        datatype_defs=[cry_fill, dv],
        submodules=[unit],
    )

    entries = [
        _entry(
            "Tid_Start",
            "IsoFK3:Unit265A.Dv.CRY_Fyld1.Tid_Start",
            unit="Unit265A",
            journal="CRY_Fyld1 ,CRY_Fyld1",
            group="JournalData_Parameters",
        ),
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="IsoFK3")

    assert report.valid_entries == 1
    assert not any(issue.reason == "missing journal parameter fields" for issue in report.issues)


def test_icf_validation_accepts_a_complete_journal_identity_group_without_journal_type():
    record = DataType(
        name="Channel",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="OPR_ID", datatype=ScalarDatatype.INTEGER),
            Variable(name="CR_ID", datatype=ScalarDatatype.INTEGER),
            Variable(name="CYCLE", datatype=ScalarDatatype.INTEGER),
            Variable(name="SEQ", datatype=ScalarDatatype.INTEGER),
            Variable(name="TRY", datatype=ScalarDatatype.INTEGER),
            Variable(name="TIME", datatype=ScalarDatatype.TIME),
        ],
    )
    unit = SingleModule(
        header=_header("Unit221X"),
        moduledef=None,
        localvariables=[Variable(name="T", datatype="Channel")],
    )
    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[record],
        submodules=[unit],
    )

    entries = [
        _entry(
            key,
            f"Program:Unit221X.T.{key}",
            line_no=line_no,
            unit="Unit221X",
            journal="Transfer",
            group="JournalData_DCStoMES",
        )
        for line_no, key in enumerate(("OPR_ID", "CR_ID", "CYCLE", "SEQ", "TRY", "TIME"), start=1)
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="Program")

    assert report.valid_entries == 6
    assert not any(issue.reason == "missing journal parameter fields" for issue in report.issues)


def test_icf_validation_flags_an_incomplete_journal_identity_group():
    record = DataType(
        name="Channel",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="OPR_ID", datatype=ScalarDatatype.INTEGER),
            Variable(name="CR_ID", datatype=ScalarDatatype.INTEGER),
            Variable(name="CYCLE", datatype=ScalarDatatype.INTEGER),
        ],
    )
    unit = SingleModule(
        header=_header("Unit221X"),
        moduledef=None,
        localvariables=[Variable(name="T", datatype="Channel")],
    )
    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[record],
        submodules=[unit],
    )

    entries = [
        _entry(
            key,
            f"Program:Unit221X.T.{key}",
            line_no=line_no,
            unit="Unit221X",
            journal="Transfer",
            group="JournalData_DCStoMES",
        )
        for line_no, key in enumerate(("OPR_ID", "CR_ID", "CYCLE"), start=1)
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="Program")

    missing_field_issues = [issue for issue in report.issues if issue.reason == "missing journal parameter fields"]
    assert len(missing_field_issues) == 1
    assert missing_field_issues[0].detail is not None
    assert missing_field_issues[0].detail.endswith("missing identity keys: SEQ, TRY, TIME")
    summary = report.summary()
    assert "missing journal parameter fields" in summary
    assert "missing identity keys: SEQ, TRY, TIME" in summary


def test_icf_validation_flags_an_incomplete_mes_response_group():
    response = DataType(
        name="ResponseRecord",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="RESULT_CODE", datatype=ScalarDatatype.INTEGER),
            Variable(name="RESULT_TEXT", datatype=ScalarDatatype.STRING),
            Variable(name="RET_VAL", datatype=ScalarDatatype.INTEGER),
        ],
    )
    unit = SingleModule(
        header=_header("Unit221B"),
        moduledef=None,
        localvariables=[Variable(name="S", datatype="ResponseRecord")],
    )
    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[response],
        submodules=[unit],
    )

    entries = [
        _entry(
            key,
            f"Program:Unit221B.S.{path}",
            line_no=line_no,
            unit="Unit221B",
            journal="HygienicStatus",
            group="JournalData_MEStoDCS",
        )
        for line_no, (key, path) in enumerate(
            (
                ("RESULT_CODE", "RESULT_CODE"),
                ("RESULT_TEXT", "RESULT_TEXT"),
                ("LMES_RET_VAL", "RET_VAL"),
            ),
            start=1,
        )
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="Program")

    missing_field_issues = [issue for issue in report.issues if issue.reason == "missing journal parameter fields"]
    assert len(missing_field_issues) == 1
    assert missing_field_issues[0].detail is not None
    assert missing_field_issues[0].detail.endswith("missing identity keys: LMES_RET_TEXT")


def test_icf_validation_accepts_flattened_statechange_channel_names():
    response = DataType(
        name="ResponseRecord",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="RESULT_CODE", datatype=ScalarDatatype.INTEGER),
            Variable(name="RESULT_TEXT", datatype=ScalarDatatype.STRING),
            Variable(name="RET_VAL", datatype=ScalarDatatype.INTEGER),
            Variable(name="RET_TEXT", datatype=ScalarDatatype.STRING),
        ],
    )
    unit = SingleModule(
        header=_header("Unit221B"),
        moduledef=None,
        localvariables=[
            Variable(name="PUC_Stop_STATE_NO", datatype=ScalarDatatype.INTEGER),
            Variable(name="PUC_Stop_S", datatype="ResponseRecord"),
        ],
    )
    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[response],
        submodules=[unit],
    )

    entries = [
        _entry(
            "STATE_NO",
            "Program:Unit221B.PUC_Stop_STATE_NO",
            unit="Unit221B",
            group="StateChange_DCStoMES",
        ),
        _entry(
            "RESULT_CODE",
            "Program:Unit221B.PUC_Stop_S.RESULT_CODE",
            line_no=2,
            unit="Unit221B",
            group="StateChange_MEStoDCS",
        ),
        _entry(
            "RESULT_TEXT",
            "Program:Unit221B.PUC_Stop_S.RESULT_TEXT",
            line_no=3,
            unit="Unit221B",
            group="StateChange_MEStoDCS",
        ),
        _entry(
            "LMES_RET_VAL",
            "Program:Unit221B.PUC_Stop_S.RET_VAL",
            line_no=4,
            unit="Unit221B",
            group="StateChange_MEStoDCS",
        ),
        _entry(
            "LMES_RET_TEXT",
            "Program:Unit221B.PUC_Stop_S.RET_TEXT",
            line_no=5,
            unit="Unit221B",
            group="StateChange_MEStoDCS",
        ),
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="Program")

    assert not any(issue.reason == "group tag mismatch" for issue in report.issues)


def test_icf_validation_flags_unit_structure_drift_within_same_sattline_type_only():
    channel = DataType(
        name="Channel",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="OPR_ID", datatype=ScalarDatatype.INTEGER),
            Variable(name="CR_ID", datatype=ScalarDatatype.INTEGER),
        ],
    )
    journal = DataType(
        name="JournalRecord",
        description=None,
        datecode=None,
        var_list=[Variable(name="T", datatype="Channel")],
    )
    appl_tank = ModuleTypeDef(
        name="ApplTank",
        localvariables=[Variable(name="HygienicStatus", datatype="JournalRecord")],
    )
    r_unit = ModuleTypeDef(
        name="RUnit",
        localvariables=[Variable(name="HygienicStatus", datatype="JournalRecord")],
    )
    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[channel, journal],
        moduletype_defs=[appl_tank, r_unit],
        submodules=[
            FrameModule(
                header=_header("StartMaster"),
                submodules=[
                    ModuleTypeInstance(header=_header("Unit221A"), moduletype_name="ApplTank"),
                    ModuleTypeInstance(header=_header("Unit221B"), moduletype_name="ApplTank"),
                    ModuleTypeInstance(header=_header("Unit221R"), moduletype_name="RUnit"),
                ],
            )
        ],
    )

    entries = [
        _entry(
            "OPR_ID",
            "Program:StartMaster.Unit221A.HygienicStatus.T.OPR_ID",
            unit="Unit221A",
            journal="HygienicStatus",
            group="JournalData_DCStoMES",
        ),
        _entry(
            "CR_ID",
            "Program:StartMaster.Unit221A.HygienicStatus.T.CR_ID",
            line_no=2,
            unit="Unit221A",
            journal="HygienicStatus",
            group="JournalData_DCStoMES",
        ),
        _entry(
            "OPR_ID",
            "Program:StartMaster.Unit221B.HygienicStatus.T.OPR_ID",
            line_no=3,
            unit="Unit221B",
            journal="HygienicStatus",
            group="JournalData_DCStoMES",
        ),
        _entry(
            "OPR_ID",
            "Program:StartMaster.Unit221R.HygienicStatus.T.OPR_ID",
            line_no=4,
            unit="Unit221R",
            journal="HygienicStatus",
            group="JournalData_DCStoMES",
        ),
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="Program")
    summary = report.summary()

    drift_issues = [issue for issue in report.issues if issue.reason == "unit structure drift"]
    assert len(drift_issues) == 1
    assert drift_issues[0].entry.unit == "Unit221B"
    assert drift_issues[0].drift is not None
    assert drift_issues[0].drift.current_unit == "Unit221B"
    assert drift_issues[0].drift.reference_unit == "Unit221A"
    assert drift_issues[0].drift.entry_changes[0].kind == "missing"
    assert drift_issues[0].detail is not None
    assert drift_issues[0].detail.startswith(
        "current unit Unit221B (unit type ApplTank) differs from reference unit Unit221A: missing 1 entries ("
    )
    assert (
        "[Journal HygienicStatus | Group JournalData_DCStoMES] cr_id => Program:StartMaster.<UNIT>.HygienicStatus.T.CR_ID"
        in drift_issues[0].detail
    )
    drift_header = next(line for line in summary.splitlines() if "unit structure drift" in line)
    assert "[Unit Unit221B]: unit structure drift" in drift_header
    assert "Journal HygienicStatus" not in drift_header
    assert "compared units: Unit221B vs Unit221A (unit type ApplTank)" in summary
    assert "action: add these missing entries to current unit" in summary
    assert "OPR_ID =>" not in summary


def test_icf_validation_ignores_case_only_key_differences_for_unit_structure():
    record = DataType(
        name="RecipeRecord",
        description=None,
        datecode=None,
        var_list=[Variable(name="tid_henstandMax", datatype=ScalarDatatype.REAL)],
    )
    appl_tank = ModuleTypeDef(
        name="ApplTank",
        localvariables=[Variable(name="MR", datatype="RecipeRecord")],
    )
    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[record],
        moduletype_defs=[appl_tank],
        submodules=[
            FrameModule(
                header=_header("StartMaster"),
                submodules=[
                    ModuleTypeInstance(header=_header("Unit221A"), moduletype_name="ApplTank"),
                    ModuleTypeInstance(header=_header("Unit221B"), moduletype_name="ApplTank"),
                ],
            )
        ],
    )

    entries = [
        _entry(
            "tid_henstandMax_VALUE",
            "Program:StartMaster.Unit221A.MR.tid_henstandMax",
            unit="Unit221A",
            group="Recipe_Parameters",
        ),
        _entry(
            "Tid_HenstandMax_VALUE",
            "Program:StartMaster.Unit221B.MR.tid_henstandMax",
            line_no=2,
            unit="Unit221B",
            group="Recipe_Parameters",
        ),
    ]

    report = validate_icf_entries_against_program(bp, entries, expected_program="Program")

    assert not any(issue.reason == "unit structure drift" for issue in report.issues)


def test_icf_report_formats_extra_entries_and_ordering_guidance():
    def _drift_entry(key: str, value: str) -> ICFDriftEntry:
        return ICFDriftEntry(operation="", journal="", group="JournalData_DCStoMES", key=key, value=value)

    drift = ICFUnitDrift(
        current_unit="Unit221B",
        unit_type="ApplTank",
        reference_unit="Unit221A",
        entry_changes=(
            ICFDriftEntryChange(
                kind="extra",
                count=1,
                entries=(_drift_entry("TagB", "Program:StartMaster.<UNIT>.TagB"),),
            ),
        ),
        ordering=ICFDriftOrderingMismatch(
            position=2,
            expected=_drift_entry("TagA", "Program:StartMaster.<UNIT>.TagA"),
            found=_drift_entry("TagB", "Program:StartMaster.<UNIT>.TagB"),
        ),
    )

    lines = _format_drift_detail(drift)

    assert "      compared units: Unit221B vs Unit221A (unit type ApplTank)" in lines
    assert "      - extra 1 entries" in lines
    assert "        action: remove these extra entries from current unit" in lines
    assert "      - entry ordering differs" in lines
    assert "        first mismatch position: 2" in lines
    assert any(line.strip().startswith("expected: [Group JournalData_DCStoMES] TagA =>") for line in lines)
    assert any(line.strip().startswith("found: [Group JournalData_DCStoMES] TagB =>") for line in lines)
    assert "        action: reorder current unit entries to match reference unit order" in lines


def test_icf_report_renders_drift_from_structure_not_producer_wording():
    entry = ICFEntry(file_path=Path("Program.icf"), line_no=4, section="Unit", key="TagA", value="1")
    report = ICFValidationReport(
        icf_file=Path("Program.icf"),
        program_name="Program",
        total_entries=1,
        validated_entries=1,
        valid_entries=0,
        skipped_entries=0,
        issues=[
            ICFValidationIssue(
                entry=entry,
                reason="unit structure drift",
                detail="producer wording that no longer matches the renderer's old patterns",
                drift=ICFUnitDrift(
                    current_unit="Unit221B",
                    unit_type="ApplTank",
                    reference_unit="Unit221A",
                    entry_changes=(
                        ICFDriftEntryChange(
                            kind="missing",
                            count=1,
                            entries=(ICFDriftEntry(operation="", journal="", group="", key="TagA", value="1"),),
                        ),
                    ),
                ),
            )
        ],
    )

    summary = report.summary()

    assert "compared units: Unit221B vs Unit221A (unit type ApplTank)" in summary
    assert "missing 1 entries" in summary
    assert "producer wording" not in summary


def test_icf_report_formats_a_structured_ordering_mismatch_only():
    drift = ICFUnitDrift(
        current_unit="Unit221B",
        unit_type="family ApplTank",
        reference_unit="Unit221A",
        ordering=ICFDriftOrderingMismatch(
            position=1,
            expected=ICFDriftEntry(operation="", journal="", group="", key="TagA", value="1"),
            found=ICFDriftEntry(operation="", journal="", group="", key="TagB", value="2"),
        ),
    )

    lines = _format_drift_detail(drift)

    assert "      - entry ordering differs" in lines
    assert "        first mismatch position: 1" in lines
    assert any(line.strip() == "expected: TagA => 1" for line in lines)
    assert any(line.strip() == "found: TagB => 2" for line in lines)


def test_icf_report_summary_uses_section_fallback_and_skipped_context_details():
    report = ICFValidationReport(
        icf_file=Path("Program.icf"),
        program_name="Program",
        total_entries=3,
        validated_entries=1,
        valid_entries=0,
        skipped_entries=2,
        issues=[
            ICFValidationIssue(
                entry=ICFEntry(
                    file_path=Path("Program.icf"),
                    line_no=1,
                    section="Recipe_Parameters",
                    key="Tag1",
                    value="Program:Unit.Tag1",
                ),
                reason="invalid mapping",
                detail="value type mismatch",
            )
        ],
        skipped_details=[
            ICFSkippedEntry(
                entry=ICFEntry(
                    file_path=Path("Program.icf"),
                    line_no=2,
                    section=None,
                    key="Tag2",
                    value="Program:Unit.Tag2",
                    operation="Transfer",
                    journal="JournalA",
                    group="GroupA",
                ),
                reason="placeholder value",
                detail="matches placeholder pattern X::.",
            ),
            ICFSkippedEntry(
                entry=ICFEntry(
                    file_path=Path("Program.icf"),
                    line_no=3,
                    section="SectionOnly",
                    key="Tag3",
                    value="Program:Unit.Tag3",
                ),
                reason="ignored entry",
            ),
        ],
    )

    summary = report.summary()

    assert "Invalid entries:" in summary
    assert (
        "Program.icf:1 [Recipe_Parameters] Tag1 => Program:Unit.Tag1: invalid mapping (value type mismatch)" in summary
    )
    assert "Skipped entries:" in summary
    assert (
        "Program.icf:2 [Operation Transfer | Journal JournalA | Group GroupA] Tag2 => Program:Unit.Tag2: placeholder value"
        in summary
    )
    assert "(matches placeholder pattern X::.)" in summary
    assert "Program.icf:3 [SectionOnly] Tag3 => Program:Unit.Tag3: ignored entry" in summary


def test_icf_report_name_and_defaults_use_empty_detail_lists():
    report = ICFValidationReport(
        icf_file=Path("Program.icf"),
        program_name="Program",
        total_entries=0,
        validated_entries=0,
        valid_entries=0,
        skipped_entries=0,
        issues=[],
    )

    assert report.name == "Program.icf (Program)"
    assert report.resolved_entries == []
    assert report.skipped_details == []


def test_icf_report_summary_includes_operation_context_for_aggregated_issue():
    report = ICFValidationReport(
        icf_file=Path("Program.icf"),
        program_name="Program",
        total_entries=1,
        validated_entries=0,
        valid_entries=0,
        skipped_entries=0,
        issues=[
            ICFValidationIssue(
                entry=ICFEntry(
                    file_path=Path("Program.icf"),
                    line_no=9,
                    section=None,
                    key="Tag9",
                    value="Program:Unit.Tag9",
                    unit="UnitA",
                    operation="Transfer",
                    journal="JournalA",
                    group="GroupA",
                ),
                reason="mixed ICF value prefix letters",
                detail="prefixes disagree across grouped values",
            )
        ],
    )

    summary = report.summary()

    assert (
        "Program.icf:9 [Unit UnitA | Operation Transfer | Journal JournalA | Group GroupA]: mixed ICF value prefix letters"
        in summary
    )
    assert "detail: prefixes disagree across grouped values" in summary


def test_icf_report_drift_detail_reports_entry_count_mismatch():
    drift = ICFUnitDrift(
        current_unit="Unit221B",
        unit_type="ApplTank",
        reference_unit="Unit221A",
        count_mismatch=ICFDriftCountMismatch(current=2, reference=3),
    )
    report = ICFValidationReport(
        icf_file=Path("Program.icf"),
        program_name="Program",
        total_entries=1,
        validated_entries=1,
        valid_entries=0,
        skipped_entries=0,
        issues=[ICFValidationIssue(entry=_entry("TagA", "1"), reason="unit structure drift", drift=drift)],
    )

    summary = report.summary()

    assert "entry count 2 != 3" in summary


def test_icf_report_aggregated_issues_without_detail_still_list_each_entry():
    report = ICFValidationReport(
        icf_file=Path("Program.icf"),
        program_name="Program",
        total_entries=2,
        validated_entries=2,
        valid_entries=0,
        skipped_entries=0,
        issues=[
            ICFValidationIssue(
                entry=_entry("Tag1", "1", line_no=1, unit="UnitA"),
                reason="missing journal parameter fields",
                detail="first group",
            ),
            ICFValidationIssue(
                entry=_entry("Tag2", "2", line_no=2, unit="UnitA"),
                reason="missing journal parameter fields",
            ),
        ],
    )

    summary = report.summary()

    assert summary.count("missing journal parameter fields") == 2
    assert "Program.icf:1 [Unit UnitA]: missing journal parameter fields" in summary
    assert "Program.icf:2 [Unit UnitA]: missing journal parameter fields" in summary
    assert "detail: first group" in summary


def test_icf_issue_detail_without_text_has_no_detail_lines():
    issue = ICFValidationIssue(entry=_entry("TagA", "1"), reason="invalid mapping", detail=None)

    assert _format_issue_detail(issue) == []

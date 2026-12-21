# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

from __future__ import annotations

import codecs
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    Variable,
)

from sattlint.analyzers import icf as icf_module
from sattlint.analyzers.icf import _icf_datatype_resolution as icf_datatype_module
from sattlint.analyzers.icf._icf_file_io import IcfFileTooLargeError
from sattlint.config.analysis import DEFAULT_ICF_BYTE_LIMIT
from sattlint.reporting.icf_report import ICFEntry, summarize_icf_unit_drift
from sattlint.resolution import ResolvedModulePath, build_record_graph
from sattlint.utils.casefolding import identifier_key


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


class _ReplaceOnlyBytes(bytes):
    def decode(self, encoding: str = "utf-8", errors: str = "strict") -> str:
        if errors == "replace":
            return super().decode("latin-1", errors="replace")
        raise UnicodeDecodeError(encoding, b"\xff", 0, 1, "forced failure")


def test_icf_helper_decode_edges(tmp_path: Path):
    text, encoding, has_bom = icf_module._decode_icf_text(codecs.BOM_UTF8 + b"\xff")
    assert text == "ÿ"
    assert encoding == "cp1252"
    assert has_bom is False

    replace_text, replace_encoding, replace_bom = icf_module._decode_icf_text(_ReplaceOnlyBytes(b"\xff"))
    assert replace_text == "ÿ"
    assert replace_encoding == "latin-1"
    assert replace_bom is False


def test_icf_helper_parse_and_extract_edge_cases(tmp_path: Path):
    icf_file = tmp_path / "Program.icf"
    icf_file.write_text(
        "[Unit Unit221A]\n[Other Ignored]\nnot an assignment\nKey = Program:Unit221A.Value\n",
        encoding="utf-8",
    )

    entries = icf_module.parse_icf_file(icf_file)

    assert len(entries) == 1
    assert entries[0].unit == "Unit221A"
    assert entries[0].operation is None
    assert entries[0].journal is None
    assert entries[0].group is None

    assert icf_module._extract_icf_sattline_ref("Program:") == (None, None)
    assert icf_module._extract_icf_sattline_ref("NoColon") == (None, None)
    assert icf_module._is_placeholder_icf_value("H::.") is True
    assert icf_module._is_placeholder_icf_value("Program:Unit.Value") is False


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Program:Path", ("Program", "Path")),
        ("F::Program:Path", ("Program", "Path")),
        ("prefix text F::Program:Path", ("Program", "Path")),
        ("   Program:Path   ", ("Program", "Path")),
        ("Program:Path.With.Colons", ("Program", "Path.With.Colons")),
        ("Program:Path:More", ("Program", "Path:More")),
        ("Program:Module.Note::x", ("Program", "Module.Note::x")),
        ("Program:", (None, None)),
        (":Path", (None, None)),
        ("NoColon", (None, None)),
        ("   ", (None, None)),
    ],
)
def test_extract_icf_sattline_ref_preserves_the_accepted_forms(
    value: str,
    expected: tuple[str | None, str | None],
) -> None:
    assert icf_module._extract_icf_sattline_ref(value) == expected


def test_extract_icf_sattline_ref_handles_a_long_colon_free_line_quickly() -> None:
    line = "x" * (1024 * 1024)

    started = monotonic()
    result = icf_module._extract_icf_sattline_ref(line)
    elapsed = monotonic() - started

    assert result == (None, None)
    assert elapsed < 2.0


def test_icf_file_over_the_limit_is_rejected_with_the_file_and_limit(tmp_path: Path) -> None:
    icf_file = tmp_path / "Big.icf"
    icf_file.write_bytes(b"x" * 4096)

    with pytest.raises(IcfFileTooLargeError) as excinfo:
        icf_module.parse_icf_file(icf_file, max_bytes=1024)

    message = str(excinfo.value)
    assert str(icf_file) in message
    assert "4096" in message
    assert "1024" in message
    assert "[analysis].icf_byte_limit" in message
    assert excinfo.value.limit == 1024
    assert excinfo.value.observed_bytes == 4096


def test_parse_icf_file_applies_the_default_limit_when_none_is_given(tmp_path: Path) -> None:
    icf_file = tmp_path / "Huge.icf"
    with icf_file.open("wb") as handle:
        handle.seek(DEFAULT_ICF_BYTE_LIMIT)
        handle.write(b"x")

    with pytest.raises(IcfFileTooLargeError) as excinfo:
        icf_module.parse_icf_file(icf_file)

    assert excinfo.value.limit == DEFAULT_ICF_BYTE_LIMIT


def test_icf_file_that_grows_after_the_stat_is_still_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    icf_file = tmp_path / "Grow.icf"
    icf_file.write_bytes(b"x" * 4096)

    def _stale_stat(_path: Path, *_args: object, **_kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(st_size=0)

    monkeypatch.setattr(Path, "stat", _stale_stat)

    with pytest.raises(IcfFileTooLargeError) as excinfo:
        icf_module.parse_icf_file(icf_file, max_bytes=1024)

    assert excinfo.value.limit == 1024
    assert excinfo.value.observed_bytes == 1025


def test_icf_helper_resolve_unit_type_and_signature_diff(monkeypatch: pytest.MonkeyPatch):
    base_picture = BasePicture(header=_header("Program"), submodules=[])
    instance = ModuleTypeInstance(header=_header("Unit221A"), moduletype_name="TankType")
    family_module = SingleModule(header=_header("Unit221B"), moduledef=None)

    def _resolve_module(
        _bp: BasePicture,
        path: str,
        moduletype_index: dict[str, list[ModuleTypeDef]] | None = None,
        **_kwargs: object,
    ) -> ResolvedModulePath:
        del moduletype_index
        if path == "Unit221A":
            return ResolvedModulePath(node=instance, path=[path], display_path_str=path)
        if path == "Unit221B":
            return ResolvedModulePath(node=family_module, path=[path], display_path_str=path)
        raise ValueError("missing")

    monkeypatch.setattr(icf_module, "resolve_module_by_strict_path", _resolve_module)

    assert icf_module._resolve_unit_type_label(base_picture, "Unit221A", [_entry("K", "Program:Unit221A.T.K")]) == (
        f"moduletype:{identifier_key('TankType')}",
        "TankType",
    )
    assert icf_module._resolve_unit_type_label(base_picture, "Unit221B", [_entry("K", "Program:Unit221B.T.K")]) == (
        f"family:{identifier_key('Unit221')}",
        "family Unit221",
    )

    def _summary(
        reference: tuple[tuple[str, str, str, str, str], ...],
        current: tuple[tuple[str, str, str, str, str], ...],
    ) -> str:
        drift = icf_module._build_unit_drift("Current", "Type", "Reference", reference, current)
        return summarize_icf_unit_drift(drift)

    extra_only = _summary((), (("", "", "", "key", "value"),))
    count_only = _summary(
        (("", "", "", "key", "value"), ("", "", "", "key", "value")),
        (("", "", "", "key", "value"),),
    )
    ordering = _summary(
        (
            ("Op", "", "", "key-a", "value-a"),
            ("", "Journal", "", "key-b", "value-b"),
        ),
        (
            ("", "Journal", "", "key-b", "value-b"),
            ("Op", "", "", "key-a", "value-a"),
        ),
    )

    assert "extra 1 entries" in extra_only
    assert "entry count 1 != 2" in count_only
    assert "entry ordering differs" in ordering


def test_icf_helper_find_variable_and_path_description_edges(monkeypatch: pytest.MonkeyPatch):
    local_var = Variable(name="Local", datatype=ScalarDatatype.INTEGER)
    param_var = Variable(name="Param", datatype=ScalarDatatype.INTEGER)
    type_local = Variable(name="TypeLocal", datatype=ScalarDatatype.INTEGER)
    type_param = Variable(name="TypeParam", datatype=ScalarDatatype.INTEGER)
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[type_param],
        localvariables=[type_local],
        moduledef=None,
        modulecode=None,
    )
    single = SingleModule(
        header=_header("Unit"),
        moduledef=None,
        moduleparameters=[param_var],
        localvariables=[local_var],
    )
    base_picture = BasePicture(header=_header("Program"), moduletype_defs=[moduletype], submodules=[single])
    instance = ModuleTypeInstance(header=_header("Child"), moduletype_name="WorkerType")

    def _resolve_moduletype(*_args: object, **_kwargs: object) -> ModuleTypeDef:
        return moduletype

    monkeypatch.setattr(icf_module, "resolve_moduletype_def_strict", _resolve_moduletype)

    assert icf_module._find_variable_in_module_scope(single, base_picture, "local") is local_var
    assert icf_module._find_variable_in_module_scope(single, base_picture, "param") is param_var
    assert icf_module._find_variable_in_module_scope(moduletype, base_picture, "typelocal") is type_local
    assert icf_module._find_variable_in_module_scope(moduletype, base_picture, "typeparam") is type_param
    assert icf_module._find_variable_in_module_scope(instance, base_picture, "typelocal") is type_local

    def _missing_moduletype(*_args: object, **_kwargs: object) -> ModuleTypeDef:
        raise ValueError("missing type")

    monkeypatch.setattr(icf_module, "resolve_moduletype_def_strict", _missing_moduletype)
    assert icf_module._find_variable_in_module_scope(instance, base_picture, "missing") is None
    assert icf_module._find_variable_in_module_scope(base_picture, base_picture, "missing") is None

    resolved = ResolvedModulePath(
        node=single,
        display_path_str="Program.Unit",
        path=["Program", "Unit"],
    )

    path_calls: dict[str, int] = {}

    def _resolve_path(
        _bp: BasePicture,
        path: str,
        moduletype_index: dict[str, list[ModuleTypeDef]] | None = None,
        **_kwargs: object,
    ) -> ResolvedModulePath:
        del moduletype_index
        path_calls[path] = path_calls.get(path, 0) + 1
        if path == "Program.Unit":
            return resolved
        if path == "Program.Unit.Local":
            return ResolvedModulePath(
                node=single,
                display_path_str="Program.Unit.Local",
                path=["Program", "Unit", "Local"],
            )
        if path == "Program.Unit.Missing" and path_calls[path] > 1:
            return ResolvedModulePath(
                node=single,
                display_path_str="Program.Unit.Missing",
                path=["Program", "Unit", "Missing"],
            )
        raise ValueError("strict path missing")

    monkeypatch.setattr(icf_module, "resolve_module_by_strict_path", _resolve_path)

    assert icf_module._resolve_icf_path(base_picture, "") == (None, None, [])
    assert icf_module._resolve_icf_path(base_picture, "Program.Unit.Local.Field") == (resolved, local_var, ["Field"])

    def _no_variable(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(icf_module, "_find_variable_in_module_scope", _no_variable)
    unresolved = icf_module._describe_unresolved_icf_path(base_picture, "Program.Unit.Local")
    assert "resolved to module path Program.Unit.Local" in unresolved

    variable_missing = icf_module._describe_unresolved_icf_path(base_picture, "Program.Unit.Missing")
    assert "variable 'Missing' not found under module Program.Unit" in variable_missing

    def _raising_resolve(
        _bp: BasePicture,
        path: str,
        moduletype_index: dict[str, list[ModuleTypeDef]] | None = None,
        **_kwargs: object,
    ) -> ResolvedModulePath:
        del moduletype_index
        if path == "Program":
            raise ValueError("bad root")
        raise ValueError("still missing")

    monkeypatch.setattr(icf_module, "resolve_module_by_strict_path", _raising_resolve)
    assert "bad root" in icf_module._describe_unresolved_icf_path(base_picture, "Program.Unit")


def test_icf_entry_reference_case_requires_a_record_graph() -> None:
    root_var = Variable(name="Payload", datatype="PayloadRecord")

    with pytest.raises(TypeError, match="record_graph is required"):
        icf_module._validate_entry_reference_case(
            _entry("Field", "Program:Unit221A.Payload.Field"),
            root_var=root_var,
            variable_name="Payload",
            field_segments=["Field"],
        )


def test_icf_helper_validation_edges_and_case_only_regression(monkeypatch: pytest.MonkeyPatch):
    signoff_log = DataType(
        name="ACSSignOffLOGData",
        description=None,
        datecode=None,
        var_list=[Variable(name="LogTag", datatype=ScalarDatatype.STRING)],
    )
    unit = SingleModule(
        header=_header("Unit221A"),
        moduledef=None,
        localvariables=[Variable(name="HSSetLogData", datatype="ACSSignOffLOGData")],
    )
    bp = BasePicture(
        header=_header("Program"),
        datatype_defs=[signoff_log],
        submodules=[unit],
    )
    type_graph = build_record_graph(bp)

    ok, detail = icf_module._validate_field_path(type_graph, unit.localvariables[0], [])
    assert ok is False
    assert "non-simple datatype" in str(detail)

    field_ok, field_detail = icf_module._validate_field_path(type_graph, unit.localvariables[0], ["Missing"])
    assert field_ok is False
    assert "not found" in str(field_detail)

    assert (
        icf_module._validate_entry_reference_case(
            _entry("LogTag", "Program:Unit221A.HSSetLogData.LogTag"),
            type_graph=type_graph,
            root_var=unit.localvariables[0],
            variable_name="HSSetLogData",
            field_segments=["LogTag"],
        )
        is None
    )

    context_issues = icf_module._validate_entry_context(
        _entry(
            "OPR_ID",
            "Program:WrongUnit.BadPath",
            unit="Unit221A",
            group="JournalData_DCStoMES",
        ),
        "WrongUnit.BadPath",
    )
    assert {issue.reason for issue in context_issues} == {"unit tag mismatch", "group tag mismatch"}

    entries = [
        _entry(
            "LOGTAG",
            "Program:Unit221A.HSSetLogData.LogTag",
            unit="Unit221A",
            journal="HSSignOffLog",
            group="JournalData_Parameters",
        ),
        _entry(
            "LogTag",
            "Program:Unit221A.HSSetLogData.LogTag",
            line_no=2,
            unit="Unit221A",
            journal="HSSignOffLog",
            group="JournalData_Parameters",
        ),
    ]
    report = icf_module.validate_icf_entries_against_program(bp, entries, expected_program="Program")
    assert report.valid_entries == 2
    assert not report.issues

    case_mismatch_report = icf_module.validate_icf_entries_against_program(
        bp,
        [
            _entry(
                "logtag",
                "Program:Unit221A.HSSetLogData.logTag",
                unit="Unit221A",
                journal="HSSignOffLog",
                group="JournalData_Parameters",
            )
        ],
        expected_program="Program",
    )
    assert case_mismatch_report.valid_entries == 0
    assert len(case_mismatch_report.issues) == 1
    assert case_mismatch_report.issues[0].reason == "reference case mismatch"
    assert case_mismatch_report.issues[0].detail == (
        "resolved SattLine name is 'LogTag', but ICF reference uses 'logTag'"
    )

    placeholder = _entry("A", "H::.")
    unparseable = _entry("B", "not a path", line_no=2)
    mismatch = _entry("C", "Other:Unit221A.HSSetLogData.LogTag", line_no=3)
    invalid_leaf = _entry("D", "Program:Unit221A.HSSetLogData.LogTag", line_no=4)

    def _unresolved_leaf(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(icf_module, "resolve_leaf_datatype", _unresolved_leaf)
    mixed_report = icf_module.validate_icf_entries_against_program(
        bp,
        [placeholder, unparseable, mismatch, invalid_leaf],
        expected_program="Program",
    )

    assert mixed_report.skipped_entries == 2
    assert {issue.reason for issue in mixed_report.issues} == {"program mismatch", "invalid field path"}


def test_icf_helper_unit_structure_edges():
    structure_entries = [
        _entry("Key", "not-a-ref", unit="Unit221A", group="JournalData_Parameters"),
        _entry("Other", "Program:Unit221B.Path", line_no=2, unit="Unit221B", group="JournalData_Parameters"),
    ]
    structure_issues = icf_module._validate_unit_structure(
        BasePicture(
            header=_header("Program"),
            submodules=[
                SingleModule(header=_header("Unit221A"), moduledef=None),
                SingleModule(header=_header("Unit221B"), moduledef=None),
            ],
        ),
        structure_entries,
    )
    assert len(structure_issues) == 1
    assert structure_issues[0].reason == "unit structure drift"


def test_icf_helper_additional_summary_and_parse_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    parse_file = tmp_path / "Ops.icf"
    parse_file.write_text(
        "[Unit Unit221A]\n[Operation Start]\n[Journal HygienicStatus]\nKey=Program:Unit221A.Value\n",
        encoding="utf-8",
    )
    parsed = icf_module.parse_icf_file(parse_file)
    assert parsed[0].operation == "Start"
    assert parsed[0].journal == "HygienicStatus"

    assert icf_module._path_endswith(["OnlyOne"], ("A", "B")) is False

    overflow = summarize_icf_unit_drift(
        icf_module._build_unit_drift(
            "Current",
            "Type",
            "Reference",
            (),
            (
                ("", "", "", "a", "1"),
                ("", "", "", "b", "2"),
                ("", "", "", "c", "3"),
                ("", "", "", "d", "4"),
            ),
        )
    )
    assert "..." in overflow
    assert (
        summarize_icf_unit_drift(icf_module._build_unit_drift("Current", "Type", "Reference", (), ()))
        == "current unit Current (unit type Type) differs from reference unit Reference: entry ordering differs"
    )

    def _missing_module_path(
        _base_picture: BasePicture,
        _path: str,
        moduletype_index: dict[str, list[ModuleTypeDef]] | None = None,
        **_kwargs: object,
    ) -> ResolvedModulePath:
        del moduletype_index
        raise ValueError("missing")

    monkeypatch.setattr(icf_module, "resolve_module_by_strict_path", _missing_module_path)
    fallback = icf_module._resolve_unit_type_label(
        BasePicture(header=_header("Program"), submodules=[]),
        "Unit221A",
        [_entry("K", "Program:Unit221A.T.K")],
    )
    assert fallback == (f"family:{identifier_key('Unit221')}", "family Unit221")


def test_icf_helper_field_path_ambiguity_and_canonical_leaf_edges():
    alpha = DataType(
        name="DuplicateRecord",
        description=None,
        datecode=None,
        origin_file="Program.s",
        origin_lib="LibA",
        var_list=[Variable(name="Field", datatype=ScalarDatatype.INTEGER)],
    )
    beta = DataType(
        name="DuplicateRecord",
        description=None,
        datecode=None,
        origin_file="Program.s",
        origin_lib="LibB",
        var_list=[Variable(name="Field", datatype=ScalarDatatype.INTEGER)],
    )
    bp = BasePicture(
        header=_header("Program"),
        origin_file="Program.s",
        origin_lib="RootLib",
        datatype_defs=[alpha, beta],
    )
    type_graph = build_record_graph(bp)

    ambiguous_ok, ambiguous_detail = icf_module._validate_field_path(
        type_graph,
        Variable(name="Rec", datatype="DuplicateRecord"),
        ["Field"],
    )
    assert ambiguous_ok is False
    assert ambiguous_detail is not None
    assert "more than one library" in ambiguous_detail

    scalar_var = Variable(name="Count", datatype=ScalarDatatype.INTEGER)
    assert icf_module._resolve_canonical_leaf_name(type_graph, scalar_var, ["Field"]) is None
    assert (
        icf_module._resolve_canonical_leaf_name(type_graph, Variable(name="Rec", datatype="UnknownRecord"), ["Field"])
        is None
    )


def test_icf_helper_additional_path_and_field_validation_branches(monkeypatch: pytest.MonkeyPatch):
    record = DataType(
        name="NestedRecord",
        description=None,
        datecode=None,
        var_list=[Variable(name="Inner", datatype="LeafRecord")],
    )
    leaf = DataType(
        name="LeafRecord",
        description=None,
        datecode=None,
        var_list=[Variable(name="Value", datatype=ScalarDatatype.INTEGER)],
    )
    bp = BasePicture(header=_header("Program"), datatype_defs=[record, leaf], submodules=[])
    type_graph = build_record_graph(bp)
    record_var = Variable(name="Rec", datatype="NestedRecord")
    simple_var = Variable(name="Count", datatype=ScalarDatatype.INTEGER)
    unknown_var = cast(Variable, SimpleNamespace(name="Mystery", datatype=None))

    assert icf_module._validate_field_path(type_graph, simple_var, ["Field"]) == (
        False,
        "datatype integer has no field 'Field'",
    )
    assert icf_module._validate_field_path(type_graph, unknown_var, ["Field"]) == (
        False,
        "field 'Field' not found in datatype None",
    )
    final_record_ok, final_record_detail = icf_module._validate_field_path(type_graph, record_var, ["Inner"])
    assert final_record_ok is False
    assert final_record_detail == "non-simple datatype LeafRecord referenced without field path"

    assert icf_datatype_module.resolve_leaf_datatype(type_graph, simple_var, ["Field"]) is None
    assert icf_datatype_module.resolve_leaf_datatype(type_graph, unknown_var, ["Field"]) is None
    assert icf_datatype_module.resolve_leaf_datatype(type_graph, record_var, ["Missing"]) is None
    assert icf_datatype_module.resolve_record_datatype(type_graph, simple_var.datatype, ["Field"]) is None
    assert icf_datatype_module.resolve_record_datatype(type_graph, unknown_var.datatype, ["Field"]) is None
    assert icf_datatype_module.resolve_record_datatype(type_graph, record_var.datatype, ["Missing"]) is None
    assert icf_datatype_module.resolve_record_datatype(type_graph, record_var.datatype, ["Inner", "Value"]) is None
    assert icf_datatype_module.resolve_record_datatype(type_graph, record_var.datatype, ["Inner"]) == "LeafRecord"

    resolved = ResolvedModulePath(
        node=SingleModule(header=_header("Unit"), moduledef=None, localvariables=[record_var]),
        display_path_str="Program.Unit",
        path=["Program", "Unit"],
    )

    def _resolve_for_paths(
        _bp: BasePicture,
        path: str,
        moduletype_index: dict[str, list[ModuleTypeDef]] | None = None,
        **_kwargs: object,
    ) -> ResolvedModulePath:
        del moduletype_index
        if path == "Program.Unit":
            return resolved
        raise ValueError("missing")

    monkeypatch.setattr(icf_module, "resolve_module_by_strict_path", _resolve_for_paths)

    def _no_variable(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(icf_module, "_find_variable_in_module_scope", _no_variable)
    assert icf_module._resolve_icf_path(bp, "Program.Unit.Record.Field") == (None, None, [])

    def _record_variable(*_args: object, **_kwargs: object) -> Variable:
        return record_var

    monkeypatch.setattr(icf_module, "_find_variable_in_module_scope", _record_variable)
    unresolved = icf_module._describe_unresolved_icf_path(bp, "Program.Unit.Record.Field")
    assert "unresolved after variable 'Rec' under module Program.Unit" in unresolved
    assert icf_module._describe_unresolved_icf_path(bp, "") == ""

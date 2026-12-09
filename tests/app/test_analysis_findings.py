import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.models.ast_model import ScalarDatatype, Variable

from sattlint.analyzers.framework import Issue
from sattlint.analyzers.shared._validators import StringMappingValidator
from sattlint.application.checks import ChecksAnalyzerResult, ChecksRunResult, ChecksTargetResult
from sattlint.application.findings import (
    AnalysisFinding,
    FindingDataValue,
    FindingSourceIndex,
    build_source_index,
    extract_report_findings,
    finding_data_key,
    finding_kind_for_label,
    finding_severity,
    format_source_location,
    kind_human_label,
    locate_findings,
)
from sattlint.cli._findings import (
    analyzer_default_severity,
    finding_payload,
    finding_summary,
    flat_findings,
)
from sattlint.cli.entry import run_cli
from sattlint.config.string_capacities import STANDARD_STRING_CAPACITIES
from sattlint.models._variable_issues import IssueKind, variable_issue_metadata
from sattlint.models.finding_span import FindingSpan
from sattlint.parser_api import SourceSpan
from sattlint.reporting.variables_report import (
    FieldNeverReadIssue,
    ImplicitLatchIssue,
    MagicNumberIssue,
    ProcedureStatusIssue,
    StringMappingMismatchIssue,
    UnknownParameterTargetIssue,
    UnusedDatatypeFieldIssue,
    UnusedIssue,
    VariablesReport,
)
from sattlint.runs import RunAnalyzerRecord, RunRecord, RunScan, RunSummary, RunTargetRecord


def test_extract_report_findings_normalizes_framework_issues() -> None:
    report = SimpleNamespace(
        issues=[
            Issue(
                kind="unused",
                message="declared but never read",
                module_path=["Root", "Mod"],
                rule_id="unused.variable",
                explanation="Stale declarations add noise.",
                suggestion="Delete the declaration.",
            ),
            Issue(kind="shadowing", message="shadows outer scope"),
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert len(findings) == 2
    first, second = findings
    assert first.kind == "unused"
    assert first.message == "declared but never read"
    assert first.module_path == ("Root", "Mod")
    assert first.rule_id == "unused.variable"
    assert first.explanation is not None
    assert first.suggestion is not None
    assert second.kind == "shadowing"
    assert second.module_path == ("Root",)


def test_extract_report_findings_keeps_distinct_data_at_the_same_site() -> None:
    report = SimpleNamespace(
        issues=[
            Issue(
                kind="dataflow.dead_overwrite",
                message="overwritten",
                module_path=["Root", "Mod"],
                data={"site": "SQ:Seq > STEP:One", "symbol": "A"},
            ),
            Issue(
                kind="dataflow.dead_overwrite",
                message="overwritten",
                module_path=["Root", "Mod"],
                data={"site": "SQ:Seq > STEP:One", "symbol": "B"},
            ),
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert len(findings) == 2


def test_extract_report_findings_handles_enum_kind_and_empty_module_path() -> None:
    report = SimpleNamespace(issues=[MagicNumberIssue(module_path=[], literal_value=1)])

    findings = extract_report_findings(report, default_name="Root")

    assert len(findings) == 1
    assert findings[0].kind == "magic_number"
    assert findings[0].module_path == ("Root",)


def test_extract_report_findings_uses_issue_text_for_variable_issues() -> None:
    variable = Variable(name="Value", datatype=ScalarDatatype.INTEGER)
    issue = UnusedIssue(module_path=["Root", "Seq"], variable=variable)
    report = SimpleNamespace(
        issues=[
            Issue(kind="icf.program_mismatch", message="entry points to another program", module_path=["Root", "Seq"]),
            issue,
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].kind == "icf.program_mismatch"
    assert findings[0].message == "entry points to another program"
    assert findings[0].module_path == ("Root", "Seq")
    assert findings[1].kind == "unused"
    assert findings[1].message == str(issue)


def test_extract_report_findings_reads_icf_source_location() -> None:
    report = SimpleNamespace(
        issues=[
            Issue(
                kind="icf.unresolved_path",
                message="Demo.icf:12: unresolved path",
                module_path=["Program"],
                data={"file": "programs/Demo.icf", "line": 12},
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].file == "programs/Demo.icf"
    assert findings[0].line == 12
    assert findings[0].column is None
    assert findings[0].end_line is None


def test_extract_report_findings_reads_comment_code_source_location() -> None:
    report = SimpleNamespace(
        issues=[
            Issue(
                kind="comment_code",
                message="Demo.s:4-6 commented code",
                module_path=["Root"],
                data={
                    "path": "programs/Demo.s",
                    "start_line": 4,
                    "end_line": 6,
                    "start_col": 2,
                    "end_col": 9,
                },
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].file == "programs/Demo.s"
    assert findings[0].line == 4
    assert findings[0].column == 2
    assert findings[0].end_line == 6


def test_extract_report_findings_reads_magic_number_literal_span() -> None:
    report = SimpleNamespace(
        issues=[
            MagicNumberIssue(
                module_path=["Root"],
                literal_value=7,
                literal_span=SourceSpan(start=41, end=42, line=9, column=3),
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].file is None
    assert findings[0].line == 9
    assert findings[0].column == 3
    assert findings[0].end_line is None


def test_extract_report_findings_leaves_every_location_field_none_without_a_source() -> None:
    report = SimpleNamespace(issues=[Issue(kind="unused", message="declared but never read", module_path=["Root"])])

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].file is None
    assert findings[0].line is None
    assert findings[0].column is None
    assert findings[0].end_line is None


def test_extract_report_findings_reads_the_issue_span() -> None:
    report = SimpleNamespace(
        issues=[
            Issue(
                kind="string_capacity.procedure_overflow",
                message="InsertString writes more characters than the target can hold.",
                module_path=["Root"],
                span=FindingSpan(line=9, column=7),
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].line == 9
    assert findings[0].column == 7
    assert findings[0].end_line is None


def test_extract_report_findings_reads_the_variable_declaration_span() -> None:
    variable = Variable(
        name="Value",
        datatype=ScalarDatatype.INTEGER,
        declaration_span=SourceSpan(start=10, end=15, line=6, column=4),
    )
    report = SimpleNamespace(issues=[UnusedIssue(module_path=["Root"], variable=variable)])

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].line == 6
    assert findings[0].column == 4


def test_a_module_level_verdict_keeps_no_position() -> None:
    """A verdict about a whole module names no single site, so it stays null.

    The shared issue contract documents the rule: a position must describe code
    the finding was actually read from, and a module-level verdict has none.
    """
    report = SimpleNamespace(
        issues=[Issue(kind="icf.program_mismatch", message="entry points to another program", module_path=["Root"])]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].line is None
    assert findings[0].column is None


def test_extract_report_findings_ignores_a_picture_path_as_a_source_file() -> None:
    report = SimpleNamespace(
        issues=[
            Issue(
                kind="picture_display_paths.unresolved",
                message="unresolved path",
                module_path=["Root"],
                data={"path": "+MissingPanel"},
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].file is None
    assert findings[0].line is None
    assert findings[0].column is None
    assert findings[0].end_line is None


def test_extract_report_findings_returns_empty_for_missing_or_non_list_issues() -> None:
    assert extract_report_findings(SimpleNamespace(), default_name="Root") == ()
    assert extract_report_findings(SimpleNamespace(issues=[]), default_name="Root") == ()
    assert extract_report_findings(SimpleNamespace(issues="not-a-list"), default_name="Root") == ()


def test_datatype_report_excludes_supporting_variable_findings() -> None:
    report = VariablesReport(
        basepicture_name="Root",
        issues=[
            UnusedDatatypeFieldIssue(
                module_path=["Root"], datatype_name="Payload", field_path="Field", role="datatype field"
            ),
            MagicNumberIssue(module_path=["Root"], literal_value=1, role="literal"),
            UnknownParameterTargetIssue(module_path=["Root"], role="mapping"),
        ],
        visible_kinds=frozenset({IssueKind.UNUSED_DATATYPE_FIELD}),
    )

    findings = extract_report_findings(report, default_name="Root")

    assert [finding.kind for finding in findings] == ["unused_datatype_field"]
    assert findings[0].data["field_path"] == "Field"
    assert "variable_name" not in findings[0].data


def test_string_mapping_finding_shows_both_capacities() -> None:
    issues = StringMappingValidator(STANDARD_STRING_CAPACITIES).check_string_mapping(
        Variable(name="Name", datatype=ScalarDatatype.IDENTSTRING),
        Variable(name="SourceName", datatype=ScalarDatatype.STRING),
        ["Root", "Child"],
    )
    findings = extract_report_findings(SimpleNamespace(issues=issues), default_name="Root")
    context = findings[0].data["context"]
    assert isinstance(context, str)
    assert "Name (identstring, 15 characters)" in context
    assert "SourceName (string, 40 characters)" in context


def test_extract_report_findings_records_the_variable_declaration_role() -> None:
    variable = Variable(name="Value", datatype=ScalarDatatype.INTEGER)
    report = SimpleNamespace(
        issues=[
            UnusedIssue(
                module_path=["Root"],
                variable=variable,
                role="moduleparameter",
                declaration_role="moduleparameter",
            ),
            ProcedureStatusIssue(
                module_path=["Root"],
                variable=variable,
                role="procedure status output is ignored",
                field_path=None,
                declaration_role="localvariable",
            ),
            MagicNumberIssue(module_path=["Root"], literal_value=1, role="literal"),
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].data["declaration_role"] == "moduleparameter"
    assert findings[1].data["declaration_role"] == "localvariable"
    assert "declaration_role" not in findings[2].data


def test_analysis_finding_round_trips_through_dict() -> None:
    finding = AnalysisFinding(
        kind="unused",
        message="declared but never read",
        module_path=("Root", "Mod"),
        rule_id="unused.variable",
        explanation="Explains.",
        suggestion="Fixes.",
    )

    restored = AnalysisFinding.from_dict(finding.to_dict())

    assert restored == finding


def test_analysis_finding_round_trips_source_location_through_dict() -> None:
    finding = AnalysisFinding(
        kind="comment_code",
        message="Demo.s:4-6 commented code",
        module_path=("Root",),
        file="programs/Demo.s",
        line=4,
        column=2,
        end_line=6,
    )

    payload = finding.to_dict()
    restored = AnalysisFinding.from_dict(payload)

    assert payload["file"] == "programs/Demo.s"
    assert payload["line"] == 4
    assert payload["column"] == 2
    assert payload["end_line"] == 6
    assert restored == finding


def test_analysis_finding_location_fields_default_to_none_in_dict() -> None:
    finding = AnalysisFinding(kind="unused", message="declared but never read")

    payload = finding.to_dict()

    assert payload["file"] is None
    assert payload["line"] is None
    assert payload["column"] is None
    assert payload["end_line"] is None


def test_extract_report_findings_carries_issue_data_and_sanitizes_values() -> None:
    report = SimpleNamespace(
        issues=[
            Issue(
                kind="icf.unresolved_path",
                message="Program.icf:1: unresolved path",
                module_path=["Program"],
                data={"site": "Program.icf:1", "context": "X1 = Program:Path.Var", "nested": {"a": 1}},
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert len(findings) == 1
    assert findings[0].data == {"site": "Program.icf:1", "context": "X1 = Program:Path.Var", "nested": {"a": 1}}


def test_extract_report_findings_synthesizes_site_and_context_from_attributes() -> None:
    report = SimpleNamespace(
        issues=[
            StringMappingMismatchIssue(
                module_path=["Root", "Child"],
                variable=Variable(name="TargetVal", datatype=ScalarDatatype.STRING),
                source_variable=Variable(name="SourceVal", datatype=ScalarDatatype.STRING),
                source_display_name="SourceVal",
                target_display_name="TargetVal",
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert len(findings) == 1
    # Scope and mapping relation are separate keys: the variable names the
    # scope, the arrow text names the relation.
    assert findings[0].data == {
        "variable_name": "TargetVal",
        "context": "TargetVal",
        "relation": "TargetVal => SourceVal",
    }


def test_kind_human_label_returns_short_phrase() -> None:
    assert kind_human_label("magic_number") == "Magic number"
    assert kind_human_label("sfc_parallel_write_race") == "Parallel write race"
    assert kind_human_label("dataflow.condition_always_false") == "Condition always false"
    assert kind_human_label("sfc_missing_initial_step") == "Missing initial step at sequence start"
    assert kind_human_label("unknown_custom_kind") == "Unknown Custom Kind"


def test_stored_runs_still_render_removed_analyzer_kinds() -> None:
    # The analyzers are gone, but run history keeps their findings readable.
    assert kind_human_label("module.version_drift") == "Version drift"
    assert kind_human_label("spec.sequence_step_prefix") == "Sequence step prefix"
    assert kind_human_label("spec.transition_name_missing") == "Transition name missing"


def test_extract_report_findings_synthesizes_site_from_sequence_name() -> None:
    report = SimpleNamespace(
        issues=[
            ImplicitLatchIssue(
                module_path=["Root"],
                variable=Variable(name="Running", datatype=ScalarDatatype.BOOLEAN),
                site="STEP:One",
                sequence_name="MainSeq",
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].data["site"] == "SQ:MainSeq"
    assert findings[0].data["context"] == "Running"


def test_extract_report_findings_sources_explanation_and_suggestion_from_variable_metadata() -> None:
    report = SimpleNamespace(
        issues=[UnusedIssue(module_path=["Root"], variable=Variable(name="Value", datatype=ScalarDatatype.INTEGER))]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].kind == "unused"
    assert findings[0].explanation
    assert findings[0].suggestion


def test_variable_issue_metadata_is_selected_by_kind_value() -> None:
    from_enum = variable_issue_metadata(IssueKind.UNUSED)

    assert from_enum.explanation
    assert from_enum.suggestion
    assert variable_issue_metadata("unused") == from_enum
    assert variable_issue_metadata("not_a_known_kind") == variable_issue_metadata(None)


def test_retired_kind_aliases_are_not_special_cased() -> None:
    assert kind_human_label("sfc_unreachable_sequence_node") == "Unreachable sequence node"
    assert kind_human_label("unreachable_sequence_node") == "Unreachable Sequence Node"
    assert kind_human_label("scan_cycle_shared_access_hazard") == "Scan Cycle Shared Access Hazard"


def test_extract_report_findings_uses_explicit_context_attribute() -> None:
    report = SimpleNamespace(
        issues=[
            MagicNumberIssue(
                module_path=["Root"],
                literal_value=1,
                context="Output = 1",
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].data["context"] == "Output = 1"


_PROJECT_BODY = """
slproj_version = 2
mode = "official"
analyzers = []

[string_capacities]
identstring = 15
tagstring = 30
string = 40
linestring = 80
maxstring = 140
"""


def _write_project(path: Path) -> Path:
    path.write_text(_PROJECT_BODY, encoding="utf-8")
    return path.resolve()


def _run(run_id: str, project_path: str) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        project_path=project_path,
        selected_analyzers=("variables",),
        targets=(
            RunTargetRecord(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=(
                            AnalysisFinding(
                                kind="unused",
                                message="declared but never read",
                                module_path=("Demo", "A"),
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )


def _located_run(
    run_id: str,
    *,
    file: str | None = "programs/Demo.s",
    line: int | None = 12,
    column: int | None = 4,
    end_line: int | None = None,
) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        project_path="",
        selected_analyzers=("variables",),
        targets=(
            RunTargetRecord(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=(
                            AnalysisFinding(
                                kind="unused",
                                message="declared but never read",
                                module_path=("Demo", "A"),
                                file=file,
                                line=line,
                                column=column,
                                end_line=end_line,
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )


def _install_runs(monkeypatch: pytest.MonkeyPatch, records: list[RunRecord]) -> None:
    summaries = tuple(RunSummary.from_record(record) for record in records)
    by_id = {record.run_id: record for record in records}
    monkeypatch.setattr("sattlint.cli._findings.list_runs", lambda: summaries)
    monkeypatch.setattr(
        "sattlint.cli._findings.scan_runs",
        lambda: RunScan(summaries=summaries),
    )

    def _load(run_id: str) -> RunRecord | None:
        return by_id.get(run_id)

    monkeypatch.setattr("sattlint.cli._findings.load_run", _load)


def test_findings_latest_resolves_within_the_discovered_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    foreign = _run("foreign", str(tmp_path / "elsewhere" / "other.slproj"))
    mine = _run("mine", str(project))
    # The foreign run is newer, so a machine-wide latest would pick it.
    _install_runs(monkeypatch, [foreign, mine])

    code = run_cli(["findings", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["run"]["run_id"] == "mine"
    assert payload["run"]["project_path"] == str(project)


def test_findings_latest_never_returns_another_projects_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    _install_runs(monkeypatch, [_run("foreign", str(tmp_path / "elsewhere" / "other.slproj"))])

    code = run_cli(["findings", "--format", "json"])

    assert project.exists()
    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "no_runs_for_project"


def test_findings_text_header_names_the_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    _install_runs(monkeypatch, [_run("mine", str(project))])

    code = run_cli(["findings"])

    assert code == 0
    first_line = capsys.readouterr().out.splitlines()[0]
    assert first_line.startswith(f"Run: mine  Project: {project}")


def test_findings_accepts_a_documented_kind_label(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    _install_runs(monkeypatch, [_run("mine", str(project))])

    code = run_cli(["findings", "--kind", "Unused variable", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["findings"] == 1
    assert payload["filters"]["kind"] == ["unused"]


def test_findings_rejects_an_unknown_kind_label(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    _install_runs(monkeypatch, [_run("mine", str(project))])

    code = run_cli(["findings", "--kind", "Unused variabel", "--format", "json"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "invalid_filter"
    assert "documented finding label or a kind key" in error["message"]


def test_findings_text_lines_name_the_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    _install_runs(monkeypatch, [_run("mine", str(project))])

    code = run_cli(["findings"])

    assert code == 0
    finding_line = capsys.readouterr().out.splitlines()[1]
    assert "[warning] Demo  " in finding_line


def test_findings_groups_by_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    _install_runs(monkeypatch, [_run("mine", str(project))])

    code = run_cli(["findings", "--group-by", "target", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [group["key"] for group in payload["groups"]] == ["Demo"]
    assert payload["groups"][0]["group_by"] == "target"
    assert payload["groups"][0]["count"] == 1


def test_findings_json_quiet_writes_only_the_document(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    _install_runs(monkeypatch, [_run("mine", str(project))])

    code = run_cli(["findings", "--format", "json", "--quiet"])

    assert code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out)["command"] == "findings"


def test_findings_quiet_keeps_the_final_error_line(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_runs(monkeypatch, [_run("mine", "elsewhere")])

    code = run_cli(["findings", "--run", "missing", "--format", "json", "--quiet"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "run_not_found"


def test_a_truncated_record_is_visible_in_the_run_header(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    note = "Findings truncated: stored 4 of 10 findings."
    _install_runs(monkeypatch, [replace(_run("mine", str(project)), truncated=True, truncation_note=note)])

    code = run_cli(["findings"])

    assert code == 0
    output = capsys.readouterr().out
    assert "Stored record truncated:" in output
    assert note in output


def test_findings_ndjson_envelope_names_the_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    _install_runs(monkeypatch, [_run("mine", str(project))])

    code = run_cli(["findings", "--format", "ndjson"])

    assert code == 0
    envelope = json.loads(capsys.readouterr().out.splitlines()[0])
    assert envelope["record_type"] == "envelope"
    assert envelope["run"]["project_path"] == str(project)


def test_findings_latest_refuses_without_a_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_runs(monkeypatch, [_run("foreign", str(tmp_path / "other.slproj"))])

    code = run_cli(["findings", "--format", "json"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "run_scope_unknown"
    assert "--project" in error["message"]
    assert "--run" in error["message"]


def test_findings_without_any_runs_reports_no_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_runs(monkeypatch, [])

    code = run_cli(["findings", "--format", "json"])

    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "no_runs"


def test_findings_named_run_does_not_need_a_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_runs(monkeypatch, [_run("foreign", str(tmp_path / "other.slproj"))])

    code = run_cli(["findings", "--run", "foreign", "--format", "json"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["run"]["run_id"] == "foreign"


def test_findings_named_run_skips_ambiguous_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_project(tmp_path / "first.slproj")
    _write_project(tmp_path / "second.slproj")
    _install_runs(monkeypatch, [_run("foreign", "")])

    code = run_cli(["findings", "--run", "foreign", "--format", "json"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["run"]["run_id"] == "foreign"


def test_findings_named_run_keeps_its_own_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_project(tmp_path / "app.slproj")
    foreign_path = str(tmp_path / "elsewhere" / "other.slproj")
    _install_runs(monkeypatch, [_run("foreign", foreign_path)])

    code = run_cli(["findings", "--run", "foreign", "--format", "json"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["run"]["project_path"] == foreign_path


def test_findings_explicit_project_bypasses_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    _install_runs(monkeypatch, [_run("mine", str(project))])

    def _fail() -> None:
        raise AssertionError("discovery must not run when --project is given")

    monkeypatch.setattr("sattlint.cli.commands.discover_project_result", _fail)

    code = run_cli(["findings", "--project", str(project), "--format", "json"])

    assert code == 0
    assert json.loads(capsys.readouterr().out)["run"]["run_id"] == "mine"


def test_findings_reports_ambiguous_project_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write_project(tmp_path / "first.slproj")
    _write_project(tmp_path / "second.slproj")
    _install_runs(monkeypatch, [])

    code = run_cli(["findings", "--format", "json"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "project_ambiguous"
    candidates = {Path(item).name for item in error["details"]["candidates"]}
    assert candidates == {"first.slproj", "second.slproj"}
    assert "--project" in error["message"]


def test_findings_text_line_includes_the_source_location(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_runs(monkeypatch, [_located_run("located")])

    code = run_cli(["findings", "--run", "located"])

    assert code == 0
    output = capsys.readouterr().out
    assert "programs/Demo.s:12:4  Demo.A: Unused variable - declared but never read (variables)" in output


def test_findings_text_line_uses_a_line_only_location(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_runs(monkeypatch, [_located_run("line-only", file=None, column=None)])

    code = run_cli(["findings", "--run", "line-only"])

    assert code == 0
    output = capsys.readouterr().out
    assert "line 12  Demo.A: Unused variable - declared but never read (variables)" in output


def test_finding_identity_ignores_the_source_location() -> None:
    first = _located_run("first", file="programs/Demo.s", line=12, column=4)
    moved = _located_run("moved", file="programs/Demo.s", line=40, column=1)

    assert flat_findings(first)[0].id == flat_findings(moved)[0].id


def test_findings_json_includes_the_source_location_and_null_when_absent(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_runs(monkeypatch, [_located_run("located"), _run("plain", "")])

    code = run_cli(["findings", "--run", "located", "--format", "json"])

    assert code == 0
    located = json.loads(capsys.readouterr().out)["findings"][0]
    assert located["file"] == "programs/Demo.s"
    assert located["line"] == 12
    assert located["column"] == 4
    assert located["end_line"] is None

    code = run_cli(["findings", "--run", "plain", "--format", "json"])

    assert code == 0
    plain = json.loads(capsys.readouterr().out)["findings"][0]
    assert plain["file"] is None
    assert plain["line"] is None
    assert plain["column"] is None
    assert plain["end_line"] is None


def _procedure_overflow_finding() -> AnalysisFinding:
    report = SimpleNamespace(
        issues=[
            Issue(
                kind="string_capacity.procedure_overflow",
                message="InsertString can write 24 characters into 'Result', but its capacity is 15.",
                module_path=["Demo"],
                span=FindingSpan(line=9, column=7),
            )
        ]
    )
    findings = extract_report_findings(report, default_name="Demo")
    index = build_source_index(unit_file="Demo.s", source_files=())
    return locate_findings(findings, index)[0]


def test_findings_show_a_procedure_overflow_position_in_json_and_text(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record = _run_with_findings("overflow", _procedure_overflow_finding())
    _install_runs(monkeypatch, [record])

    assert run_cli(["findings", "--run", "overflow", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)["findings"][0]
    assert payload["line"] == 9
    assert payload["column"] == 7

    assert run_cli(["findings", "--run", "overflow"]) == 0
    assert "Demo.s:9:7" in capsys.readouterr().out


def test_show_prints_a_procedure_overflow_position(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record = _run_with_findings("overflow", _procedure_overflow_finding())
    _install_runs(monkeypatch, [record])
    finding_id = flat_findings(record)[0].id

    assert run_cli(["show", finding_id, "--run", "overflow"]) == 0
    output = capsys.readouterr().out
    assert "File:    Demo.s" in output
    assert "Line:    9" in output
    assert "Column:  7" in output


def test_show_text_and_markdown_include_the_source_location(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record = _located_run("located", end_line=14)
    _install_runs(monkeypatch, [record])
    finding_id = flat_findings(record)[0].id

    code = run_cli(["show", finding_id, "--run", "located"])

    assert code == 0
    output = capsys.readouterr().out
    assert "File:    programs/Demo.s" in output
    assert "Line:    12-14" in output
    assert "Column:  4" in output

    code = run_cli(["show", finding_id, "--run", "located", "--format", "markdown"])

    assert code == 0
    markdown = capsys.readouterr().out
    assert "- **Location:** `programs/Demo.s:12-14:4`" in markdown


def test_show_latest_uses_the_discovered_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = _write_project(tmp_path / "app.slproj")
    foreign = _run("foreign", str(tmp_path / "elsewhere" / "other.slproj"))
    mine = _run("mine", str(project))
    _install_runs(monkeypatch, [foreign, mine])
    finding_id = flat_findings(mine)[0].id

    code = run_cli(["show", finding_id, "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["run"]["run_id"] == "mine"
    assert payload["run"]["project_path"] == str(project)


_ANALYZE_PROJECT_BODY = """
slproj_version = 2
analyzed_programs_and_libraries = ["Demo"]
analyzers = ["variables"]
mode = "official"
program_dir = "programs"
ABB_lib_dir = ""
icf_dir = ""
other_lib_dirs = []

[string_capacities]
identstring = 15
tagstring = 30
string = 40
linestring = 80
maxstring = 140
"""


@pytest.fixture
def isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sattlint.cli._project.config_path_location", lambda: tmp_path / "config.toml")


def _write_analyze_project(tmp_path: Path) -> Path:
    (tmp_path / "programs").mkdir(exist_ok=True)
    project = tmp_path / "demo.slproj"
    project.write_text(_ANALYZE_PROJECT_BODY, encoding="utf-8")
    return project


def _checks_result(*findings: AnalysisFinding, analyzer_key: str = "variables") -> ChecksRunResult:
    return ChecksRunResult(
        output_lines=(),
        targets=(
            ChecksTargetResult(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    ChecksAnalyzerResult(
                        key=analyzer_key,
                        name="Variable issues",
                        status="completed",
                        findings=tuple(findings),
                    ),
                ),
            ),
        ),
        selected_analyzers=(analyzer_key,),
        run_id="run-analyze",
    )


def _fake_collect(result: ChecksRunResult):
    def _collect(*_args: object, **_kwargs: object) -> ChecksRunResult:
        return result

    return _collect


def _run_with_findings(
    run_id: str,
    *findings: AnalysisFinding,
    analyzer_key: str = "variables",
) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
        project_path="",
        selected_analyzers=(analyzer_key,),
        targets=(
            RunTargetRecord(
                target_name="Demo",
                is_library=False,
                analyzers=(
                    RunAnalyzerRecord(
                        key=analyzer_key,
                        name="Variable issues",
                        status="completed",
                        findings=tuple(findings),
                    ),
                ),
            ),
        ),
    )


def test_finding_severity_covers_error_warning_and_info_kinds() -> None:
    assert finding_severity("dataflow.dead_overwrite") == "error"
    assert finding_severity("string_capacity.literal_overflow") == "error"
    assert finding_severity("sfc_missing_initial_step") == "error"
    assert finding_severity("unused") == "warning"
    assert finding_severity("alarm.never_cleared") == "warning"
    assert finding_severity("magic_number") == "info"
    assert finding_severity("comment_code") == "info"
    assert finding_severity("custom.unknown_kind") is None


def test_extract_report_findings_sets_severity_from_the_kind_table() -> None:
    report = SimpleNamespace(
        issues=[
            Issue(kind="dataflow.dead_overwrite", message="overwritten", module_path=["Root"]),
            Issue(kind="unused", message="declared but never read", module_path=["Root"]),
            Issue(kind="magic_number", message="literal 7", module_path=["Root"]),
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert [finding.severity for finding in findings] == ["error", "warning", "info"]


def test_unknown_kind_stays_unknown_and_the_payload_uses_the_analyzer_default() -> None:
    report = SimpleNamespace(issues=[Issue(kind="custom.unknown_kind", message="custom check", module_path=["Root"])])
    extracted = extract_report_findings(report, default_name="Root")

    assert extracted[0].severity is None
    assert analyzer_default_severity("cyclomatic-complexity") == "info"
    assert analyzer_default_severity("not-in-the-catalog") == "warning"

    record = _run_with_findings("unknown", extracted[0], analyzer_key="cyclomatic-complexity")
    payload = finding_payload(flat_findings(record)[0])

    assert payload["severity"] == "info"


def test_stored_finding_without_a_saved_severity_uses_the_kind_severity() -> None:
    record = _run_with_findings(
        "legacy-kind",
        AnalysisFinding(kind="magic_number", message="literal 7", module_path=("Demo", "A"), severity=None),
    )

    payload = finding_payload(flat_findings(record)[0])

    assert payload["severity"] == "info"


def test_stored_unknown_kind_without_a_saved_severity_uses_the_analyzer_default() -> None:
    record = _run_with_findings(
        "legacy-unknown",
        AnalysisFinding(kind="custom.unknown_kind", message="custom check", module_path=("Demo", "A"), severity=None),
        analyzer_key="cyclomatic-complexity",
    )

    payload = finding_payload(flat_findings(record)[0])

    assert payload["severity"] == "info"


def test_finding_summary_counts_by_severity() -> None:
    record = _run_with_findings(
        "summary",
        AnalysisFinding(kind="a", message="one", module_path=("Demo", "A"), severity="error"),
        AnalysisFinding(kind="b", message="two", module_path=("Demo", "A"), severity="warning"),
        AnalysisFinding(kind="c", message="three", module_path=("Demo", "A"), severity="info"),
    )

    summary = finding_summary(flat_findings(record))

    assert summary["by_severity"] == {"error": 1, "warning": 1, "info": 1}


def test_analyze_fail_on_thresholds(
    isolate_user_config: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_analyze_project(tmp_path)
    info_finding = AnalysisFinding(
        kind="magic_number",
        message="literal 7",
        module_path=("Demo", "A"),
        severity="info",
    )
    monkeypatch.setattr(
        "sattlint.cli.commands.collect_checks_result",
        _fake_collect(_checks_result(info_finding)),
    )

    assert run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "warning"]) == 0
    capsys.readouterr()
    assert run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "any"]) == 1
    capsys.readouterr()

    warning_finding = AnalysisFinding(
        kind="unused",
        message="declared but never read",
        module_path=("Demo", "A"),
        severity="warning",
    )
    monkeypatch.setattr(
        "sattlint.cli.commands.collect_checks_result",
        _fake_collect(_checks_result(warning_finding)),
    )

    assert run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "warning"]) == 1
    capsys.readouterr()
    assert run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "none"]) == 0
    capsys.readouterr()
    assert run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "bogus"]) == 2
    assert "invalid choice" in capsys.readouterr().err


def test_analyze_json_and_text_carry_severity(
    isolate_user_config: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    project = _write_analyze_project(tmp_path)
    error_finding = AnalysisFinding(
        kind="dataflow.dead_overwrite",
        message="overwritten before it is read",
        module_path=("Demo", "A"),
        severity="error",
    )
    monkeypatch.setattr(
        "sattlint.cli.commands.collect_checks_result",
        _fake_collect(_checks_result(error_finding)),
    )

    code = run_cli(["analyze", "--project", str(project), "--format", "json", "--fail-on", "error"])

    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"][0]["severity"] == "error"
    assert payload["summary"]["by_severity"] == {"error": 1, "warning": 0, "info": 0}
    assert payload["summary"]["fail_on"] == "error"

    code = run_cli(["analyze", "--project", str(project), "--format", "text", "--fail-on", "none"])

    assert code == 0
    assert "[error] Demo  Demo.A: Dead overwrite - overwritten before it is read (variables)" in capsys.readouterr().out


def test_findings_and_show_text_include_severity(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    record = _run_with_findings(
        "severity",
        AnalysisFinding(
            kind="unused",
            message="declared but never read",
            module_path=("Demo", "A"),
            severity="warning",
        ),
    )
    _install_runs(monkeypatch, [record])
    finding_id = flat_findings(record)[0].id

    code = run_cli(["findings", "--run", "severity"])

    assert code == 0
    assert "[warning] Demo  Demo.A: Unused variable - declared but never read (variables)" in capsys.readouterr().out

    code = run_cli(["findings", "--run", "severity", "--format", "json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["findings"][0]["severity"] == "warning"
    assert payload["summary"]["by_severity"] == {"error": 0, "warning": 1, "info": 0}

    code = run_cli(["show", finding_id, "--run", "severity"])

    assert code == 0
    assert "Severity: warning" in capsys.readouterr().out

    code = run_cli(["show", finding_id, "--run", "severity", "--format", "markdown"])

    assert code == 0
    assert "- **Severity:** `warning`" in capsys.readouterr().out


def test_from_dict_recovers_a_corrupt_string_module_path_as_one_segment() -> None:
    """Corrupt data is recovered without losing the module, not treated as a sequence of characters."""
    finding = AnalysisFinding.from_dict(
        {"kind": "unused", "message": "declared but never read", "module_path": "Root.Mod"}
    )

    assert finding.module_path == ("Root.Mod",)


def test_from_dict_drops_a_module_path_that_is_neither_text_nor_a_sequence() -> None:
    finding = AnalysisFinding.from_dict({"kind": "unused", "message": "declared but never read", "module_path": 42})

    assert finding.module_path == ()


def test_finding_data_key_serializes_the_payload_in_a_stable_key_order() -> None:
    finding = AnalysisFinding(
        kind="unused",
        message="declared but never read",
        data={"symbol": "Value", "site": "SQ:Main"},
    )

    assert finding_data_key(finding) == '{"site":"SQ:Main","symbol":"Value"}'


def test_finding_data_key_names_the_type_of_an_unserializable_value() -> None:
    finding = AnalysisFinding(
        kind="unused",
        message="declared but never read",
        data=cast(Mapping[str, FindingDataValue], {"opaque": object()}),
    )

    assert finding_data_key(finding) == '{"opaque":"<object>"}'


def test_finding_data_key_falls_back_to_repr_for_a_self_referencing_payload() -> None:
    payload: dict[str, object] = {}
    payload["self"] = payload
    finding = AnalysisFinding(
        kind="unused",
        message="declared but never read",
        data=cast(Mapping[str, FindingDataValue], payload),
    )

    assert finding_data_key(finding) == repr(payload)


def test_finding_data_key_falls_back_to_repr_for_mixed_key_types() -> None:
    payload = cast(Mapping[str, FindingDataValue], {1: "one", "a": "letter"})
    finding = AnalysisFinding(kind="unused", message="declared but never read", data=payload)

    assert finding_data_key(finding) == repr(payload)


@pytest.mark.parametrize(
    ("file", "line", "column", "end_line", "expected"),
    [
        ("programs/Demo.s", None, None, None, "programs/Demo.s"),
        ("programs/Demo.s", 9, None, None, "programs/Demo.s:9"),
        ("programs/Demo.s", 4, 2, 6, "programs/Demo.s:4-6:2"),
        (None, 4, None, 6, "line 4-6"),
        (None, 4, 2, 6, "line 4-6, column 2"),
        (None, None, None, None, None),
    ],
)
def test_format_source_location_spans_a_line_range(
    file: str | None,
    line: int | None,
    column: int | None,
    end_line: int | None,
    expected: str | None,
) -> None:
    assert format_source_location(file=file, line=line, column=column, end_line=end_line) == expected


def test_a_source_index_starts_with_no_file_attribution() -> None:
    index = FindingSourceIndex()

    assert index.unit_file is None
    assert index.files_by_name == {}
    assert index.resolved_name("Demo.s") is None


def test_build_source_index_collapses_the_same_path_without_marking_it_ambiguous() -> None:
    index = build_source_index(
        unit_file=None,
        source_files=(Path("programs/Demo.s"), Path("programs/Demo.s")),
    )

    assert index.files_by_name == {"DEMO.S": str(Path("programs/Demo.s"))}
    assert index.resolved_name("Demo.s") == str(Path("programs/Demo.s"))


class _OpaqueValue:
    def __str__(self) -> str:
        return "opaque-value"


def test_extract_report_findings_stringifies_an_unsupported_payload_value() -> None:
    report = SimpleNamespace(
        issues=[
            Issue(
                kind="unused",
                message="declared but never read",
                module_path=["Root"],
                data={"opaque": _OpaqueValue()},
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].data == {"opaque": "opaque-value"}


def test_a_field_finding_names_both_its_field_and_its_variable() -> None:
    report = SimpleNamespace(
        issues=[
            FieldNeverReadIssue(
                module_path=["Root"],
                variable=Variable(name="Payload", datatype=ScalarDatatype.INTEGER),
                field_path="Field",
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].data["field_path"] == "Field"
    assert findings[0].data["variable_name"] == "Payload"


def test_a_variable_issue_without_a_usable_name_adds_no_context() -> None:
    report = SimpleNamespace(
        issues=[
            UnusedIssue(
                module_path=["Root"],
                variable=Variable(name="   ", datatype=ScalarDatatype.INTEGER),
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert "context" not in findings[0].data


def test_an_issue_payload_keeps_an_existing_relation() -> None:
    report = SimpleNamespace(
        issues=[
            Issue(
                kind="unused",
                message="declared but never read",
                module_path=["Root"],
                data={"relation": "Target => Source"},
            )
        ]
    )

    findings = extract_report_findings(report, default_name="Root")

    assert findings[0].data == {"relation": "Target => Source"}


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("   ", None),
        ("UNUSED", "unused"),
        ("Unused variable", "unused"),
        ("not-a-documented-kind", None),
    ],
)
def test_finding_kind_for_label_resolves_keys_and_documented_labels(label: str, expected: str | None) -> None:
    assert finding_kind_for_label(label) == expected


@pytest.mark.parametrize("kind", [".", "__"])
def test_kind_human_label_returns_the_kind_when_it_has_no_words(kind: str) -> None:
    assert kind_human_label(kind) == kind

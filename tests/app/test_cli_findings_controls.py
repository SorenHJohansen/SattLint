"""Headless query controls: exclude-kind, severity floor, field projection, show context."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattlint.application.findings import AnalysisFinding
from sattlint.cli._findings import FlatFinding, build_source_context, flat_findings
from sattlint.cli._output import CliError
from sattlint.cli.entry import build_cli_parser, run_cli
from sattlint.runs import (
    RunAnalyzerRecord,
    RunRecord,
    RunScan,
    RunSummary,
    RunTargetRecord,
)
from tests.helpers.source_encoding import (
    COMPRESSED_SOURCE,
    COMPRESSED_SOURCE_DECODED,
    encode_coded_stream,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sattlint.cli._project.config_path_location", lambda: tmp_path / "config.toml")


def _project(tmp_path: Path) -> Path:
    (tmp_path / "programs").mkdir(exist_ok=True)
    path = tmp_path / "demo.slproj"
    path.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                'analyzed_programs_and_libraries = ["Demo"]',
                'analyzers = ["variables"]',
                'mode = "official"',
                f"program_dir = {(tmp_path / 'programs').as_posix()!r}",
                'ABB_lib_dir = ""',
                'icf_dir = ""',
                "other_lib_dirs = []",
                "",
                "[string_capacities]",
                "identstring = 15",
                "tagstring = 30",
                "string = 40",
                "linestring = 80",
                "maxstring = 140",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return path.resolve()


def _record(*findings: AnalysisFinding) -> RunRecord:
    return RunRecord(
        run_id="run-controls",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        project_tag="Demo",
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
                        findings=findings,
                    ),
                ),
            ),
        ),
    )


def _install(monkeypatch: pytest.MonkeyPatch, record: RunRecord) -> None:
    summary = RunSummary.from_record(record)
    monkeypatch.setattr("sattlint.cli._findings.list_runs", lambda: (summary,))
    monkeypatch.setattr("sattlint.cli._findings.scan_runs", lambda: RunScan(summaries=(summary,)))

    def _load(_run_id: str) -> RunRecord:
        return record

    monkeypatch.setattr("sattlint.cli._findings.load_run", _load)


def _three_severities() -> RunRecord:
    return _record(
        AnalysisFinding(kind="reset_contamination", message="error one", module_path=("Demo", "A")),
        AnalysisFinding(kind="unused", message="warning one", module_path=("Demo", "A")),
        AnalysisFinding(kind="magic_number", message="info one", module_path=("Demo", "A")),
    )


def test_findings_exclude_kind_accepts_label_and_excludes_after_include(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    record = _three_severities()
    _install(monkeypatch, record)

    code = run_cli(
        [
            "findings",
            "--run",
            record.run_id,
            "--exclude-kind",
            "Unused variable",
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert {item["kind"] for item in payload["findings"]} == {"reset_contamination", "magic_number"}
    assert payload["filters"]["exclude_kind"] == ["unused"]

    code = run_cli(
        [
            "findings",
            "--run",
            record.run_id,
            "--kind",
            "unused",
            "--exclude-kind",
            "unused",
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["findings"] == []


def test_findings_exclude_kind_accepts_a_kind_that_exists_only_in_the_run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    record = _record(
        AnalysisFinding(kind="custom.record_only", message="record kind", module_path=("Demo", "A")),
        AnalysisFinding(kind="unused", message="warning one", module_path=("Demo", "A")),
    )
    _install(monkeypatch, record)

    code = run_cli(
        [
            "findings",
            "--run",
            record.run_id,
            "--exclude-kind",
            "custom.record_only",
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [item["kind"] for item in payload["findings"]] == ["unused"]
    assert payload["filters"]["exclude_kind"] == ["custom.record_only"]


def test_findings_rejects_unknown_or_blank_exclude_kind(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    record = _three_severities()
    _install(monkeypatch, record)

    code = run_cli(["findings", "--run", record.run_id, "--exclude-kind", "not-a-kind", "--format", "json"])
    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_filter"

    code = run_cli(["findings", "--run", record.run_id, "--exclude-kind", "   "])
    assert code == 2
    assert "--exclude-kind must not be empty." in capsys.readouterr().err


@pytest.mark.parametrize(
    ("minimum", "expected"),
    [
        ("error", ["error one"]),
        ("warning", ["error one", "warning one"]),
        ("info", ["error one", "warning one", "info one"]),
    ],
)
def test_findings_min_severity_keeps_threshold_and_above(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    minimum: str,
    expected: list[str],
) -> None:
    _project(tmp_path)
    record = _three_severities()
    _install(monkeypatch, record)

    code = run_cli(
        [
            "findings",
            "--run",
            record.run_id,
            "--min-severity",
            minimum,
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert {item["message"] for item in payload["findings"]} == set(expected)
    assert payload["filters"]["min_severity"] == minimum


def test_findings_fields_projects_json_and_ndjson(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    record = _three_severities()
    _install(monkeypatch, record)

    code = run_cli(
        [
            "findings",
            "--run",
            record.run_id,
            "--fields",
            "module,id",
            "--fields",
            "severity",
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["filters"]["fields"] == ["id", "severity", "module"]
    assert all(set(item) == {"id", "severity", "module"} for item in payload["findings"])
    assert payload["summary"]["findings"] == 3

    code = run_cli(
        [
            "findings",
            "--run",
            record.run_id,
            "--fields",
            "id,severity",
            "--format",
            "ndjson",
        ]
    )
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert code == 0
    assert lines[0]["record_type"] == "envelope"
    assert "findings" not in lines[0]
    finding_records = [line for line in lines if line["record_type"] == "finding"]
    assert len(finding_records) == 3
    assert all(set(item) == {"record_type", "id", "severity"} for item in finding_records)


def test_findings_fields_is_strict_and_json_only(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    record = _three_severities()
    _install(monkeypatch, record)

    code = run_cli(["findings", "--run", record.run_id, "--fields", "nope", "--format", "json"])
    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "invalid_filter"
    assert "Available fields" in error["message"]

    code = run_cli(["findings", "--run", record.run_id, "--fields", "id,", "--format", "json"])
    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "invalid_filter"

    code = run_cli(["findings", "--run", record.run_id, "--fields", "id", "--format", "text"])
    assert code == 2
    error_text = capsys.readouterr().err
    assert "sattlint: --fields applies only to json and ndjson output." in error_text
    assert "format: text" in error_text


def test_findings_filters_keep_default_payload_shape_without_new_flags(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    record = _three_severities()
    _install(monkeypatch, record)

    code = run_cli(["findings", "--run", record.run_id, "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert set(payload["filters"]) == {
        "target",
        "analyzer",
        "module",
        "exact_module",
        "kind",
        "group_by",
        "limit",
    }


def _context_record(file: str | None, line: int | None, end_line: int | None = None) -> RunRecord:
    return _record(
        AnalysisFinding(
            kind="unused",
            message="declared but never read",
            module_path=("Demo", "A"),
            file=file,
            line=line,
            column=4,
            end_line=end_line,
            severity="warning",
        )
    )


def test_show_context_json_text_and_markdown(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    source = tmp_path / "Demo.s"
    source.write_text("line one\nline two\nline three\nline four\n", encoding="utf-8")
    record = _context_record(str(source), 2, 3)
    _install(monkeypatch, record)
    finding_id = flat_findings(record)[0].id

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "1", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    context = payload["context"]
    assert context["file"] == str(source)
    assert context["start_line"] == 1
    assert context["end_line"] == 4
    assert context["target_line"] == 2
    assert context["target_end_line"] == 3
    assert [line["is_target"] for line in context["lines"]] == [False, True, True, False]

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "0", "--format", "text"])
    text = capsys.readouterr().out
    assert code == 0
    assert "Context:" in text
    assert ">     2 | line two" in text
    assert ">     3 | line three" in text
    assert "line one" not in text

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "1", "--format", "markdown"])
    markdown = capsys.readouterr().out
    assert code == 0
    assert "## Context" in markdown
    assert ">     2 | line two" in markdown

    code = run_cli(["show", finding_id, "--run", record.run_id, "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert "context" not in payload


def test_show_context_reports_missing_source_location_and_unreadable_file(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    record = _context_record(None, None)
    _install(monkeypatch, record)
    finding_id = flat_findings(record)[0].id

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "1", "--format", "json"])
    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "source_unavailable"

    missing = tmp_path / "missing.s"
    record = _context_record(str(missing), 1)
    _install(monkeypatch, record)
    finding_id = flat_findings(record)[0].id
    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "1", "--format", "json"])
    assert code == 2
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "source_unavailable"


def test_show_context_rejects_a_line_outside_the_source(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    source = tmp_path / "Demo.s"
    source.write_text("only one line\n", encoding="utf-8")
    record = _context_record(str(source), 9)
    _install(monkeypatch, record)
    finding_id = flat_findings(record)[0].id

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "1", "--format", "json"])

    assert code == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "source_unavailable"
    assert "outside" in error["message"]


def test_build_source_context_clamps_a_range_beyond_end_of_file(tmp_path: Path) -> None:
    source = tmp_path / "Demo.s"
    source.write_text("first\nsecond", encoding="utf-8")
    record = _context_record(str(source), 2, 99)
    finding = flat_findings(record)[0]

    context = build_source_context(finding, 0)

    assert context["target_end_line"] == 2
    assert [line["line"] for line in context["lines"]] == [2]


def test_show_context_reads_cp1252_and_rejects_negative_context(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    source = tmp_path / "Demo.s"
    source.write_bytes(b"caf\xe9\nsecond\n")
    record = _context_record(str(source), 1)
    _install(monkeypatch, record)
    finding_id = flat_findings(record)[0].id

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "0", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["context"]["lines"][0]["text"] == "café"

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "-1"])
    assert code == 2
    assert "must be zero or greater" in capsys.readouterr().err


def test_show_context_reads_compressed_and_byte_coded_sources(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    compressed = tmp_path / "Compressed.s"
    compressed.write_text(COMPRESSED_SOURCE, encoding="cp1252")
    record = _context_record(str(compressed), 11)
    _install(monkeypatch, record)
    finding_id = flat_findings(record)[0].id

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "0", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["context"]["lines"][0]["text"] == COMPRESSED_SOURCE_DECODED.splitlines()[10]

    coded_text = '"SyntaxVersion"\n"ProgramDate"\n\nBasePicture Invocation\n   Value = 1;\n'
    coded = tmp_path / "Coded.x"
    coded.write_bytes(encode_coded_stream(coded_text))
    record = _context_record(str(coded), 5)
    _install(monkeypatch, record)
    finding_id = flat_findings(record)[0].id

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "0", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["context"]["lines"][0]["text"] == "   Value = 1;"


def test_show_context_falls_back_to_parse_lines_when_decoding_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    source = tmp_path / "Compressed.s"
    source.write_text(COMPRESSED_SOURCE, encoding="cp1252")
    record = _context_record(str(source), 9)
    finding = flat_findings(record)[0]

    def _fail(_path: Path) -> str:
        raise ValueError("malformed compressed source")

    monkeypatch.setattr("sattlint.cli._findings.load_source_text", _fail)
    assert build_source_context(finding, 0)["lines"][0]["text"] == "#84"

    def _mismatched(_path: Path) -> str:
        return "one line\n"

    monkeypatch.setattr("sattlint.cli._findings.load_source_text", _mismatched)
    assert build_source_context(finding, 0)["lines"][0]["text"] == "#84"


def test_show_context_sanitizes_terminal_output_but_not_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    _project(tmp_path)
    source = tmp_path / "Demo.s"
    source.write_bytes(b"line \x1b[31mred\x1b[0m\n")
    record = _context_record(str(source), 1)
    _install(monkeypatch, record)
    finding_id = flat_findings(record)[0].id

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "0", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert "\x1b[31mred" in payload["context"]["lines"][0]["text"]

    code = run_cli(["show", finding_id, "--run", record.run_id, "--context", "0", "--format", "text"])
    output = capsys.readouterr().out
    assert code == 0
    assert "\x1b" not in output
    assert "line ?[31mred?[0m" in output


def test_build_source_context_requires_a_flat_finding_with_a_file(tmp_path: Path) -> None:
    record = _context_record(None, None)
    finding: FlatFinding = flat_findings(record)[0]

    with pytest.raises(CliError) as excinfo:
        build_source_context(finding, 1)

    assert excinfo.value.code == "source_unavailable"


def test_cli_parser_accepts_new_findings_and_show_options() -> None:
    parser = build_cli_parser()

    args = parser.parse_args(
        [
            "findings",
            "--exclude-kind",
            "unused",
            "--min-severity",
            "warning",
            "--fields",
            "id,kind",
        ]
    )
    assert args.exclude_kind == ["unused"]
    assert args.min_severity == "warning"
    assert args.fields == ["id,kind"]
    show_args = parser.parse_args(["show", "f_abc", "--context", "2"])
    assert show_args.context == 2

# pyright: reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""CLI behavior coverage for dispatch, filters, project lookup, menu, and output.

These tests exercise the headless entry boundary (usage errors, exit codes,
config warnings), the finding query helpers, project resolution, the text
menu summaries, SARIF fields, and the stream helpers. Every assertion names the
externally visible result: an exit code, a message, a payload field, or an
emitted document.
"""

from __future__ import annotations

import argparse
import io
import json
from collections.abc import Callable, Sequence
from copy import deepcopy
from pathlib import Path
from typing import TextIO, cast

import pytest

from sattlint.application.findings import AnalysisFinding
from sattlint.cli import _findings as findings_module
from sattlint.cli import _project as project_module
from sattlint.cli import entry as entry_module
from sattlint.cli import menu as menu_module
from sattlint.cli._findings import (
    FindingFilters,
    FlatFinding,
    filter_findings,
    flat_findings,
    normalize_finding_filters,
    resolve_run,
)
from sattlint.cli._output import CliError, emit_text, write_stream
from sattlint.cli._project import effective_project_config, resolve_project_file
from sattlint.cli._sarif import build_sarif
from sattlint.config import DEFAULT_CONFIG
from sattlint.config._narrow import is_object_list, is_str_keyed_dict
from sattlint.config.types import ConfigDict
from sattlint.project import SLPROJ_FILENAME, load_project
from sattlint.runs import (
    RunAnalyzerRecord,
    RunRecord,
    RunScan,
    RunSummary,
    RunTargetRecord,
    SkippedRun,
)
from sattlint.types import JsonObject

pytestmark = pytest.mark.unit


def _project_text(root: Path) -> str:
    return "\n".join(
        [
            "slproj_version = 2",
            'analyzed_programs_and_libraries = ["Demo"]',
            'analyzers = ["variables"]',
            'mode = "official"',
            f"program_dir = {json.dumps(root.as_posix())}",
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
    )


def _write_project(path: Path) -> Path:
    path.write_text(_project_text(path.parent), encoding="utf-8")
    return path


def _finding(
    *,
    kind: str = "unused",
    message: str = "declared but never read",
    module_path: tuple[str, ...] = ("Demo", "A"),
    file: str | None = None,
    line: int | None = None,
    column: int | None = None,
    end_line: int | None = None,
) -> AnalysisFinding:
    return AnalysisFinding(
        kind=kind,
        message=message,
        module_path=module_path,
        file=file,
        line=line,
        column=column,
        end_line=end_line,
    )


def _run_record(*findings: AnalysisFinding) -> RunRecord:
    return RunRecord(
        run_id="run-1",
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
                        findings=tuple(findings),
                    ),
                ),
            ),
        ),
    )


def _summary(run_id: str, *, project_path: str = "") -> RunSummary:
    return RunSummary.from_record(
        RunRecord(run_id=run_id, started_at="s", finished_at="f", project_tag="p", project_path=project_path)
    )


def _configured_targets(targets: Sequence[str]) -> Callable[[ConfigDict], list[str]]:
    def get(_cfg: ConfigDict) -> list[str]:
        return list(targets)

    return get


def _install_handler(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[argparse.Namespace], int],
) -> None:
    monkeypatch.setattr(entry_module, "_handlers", lambda: {"analyzers": handler})


def _install_warnings(monkeypatch: pytest.MonkeyPatch, warnings: tuple[str, ...]) -> None:
    monkeypatch.setattr(entry_module, "_drain_config_warnings", lambda: warnings)


# --- entry dispatch and exit codes -------------------------------------------------


@pytest.mark.parametrize("flag", ["--help", "--version"])
def test_help_and_version_end_inside_argument_parsing(flag: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert entry_module.run_cli([flag]) == 0
    assert capsys.readouterr().out


def test_limit_rejects_a_non_integer_value(capsys: pytest.CaptureFixture[str]) -> None:
    assert entry_module.run_cli(["findings", "--limit", "abc"]) == 2

    assert "invalid integer value: 'abc'" in capsys.readouterr().err


def test_baseline_rejects_an_empty_run_selector(capsys: pytest.CaptureFixture[str]) -> None:
    assert entry_module.run_cli(["baseline", "diff", "--run", ""]) == 2

    assert "--run must not be empty." in capsys.readouterr().err


def test_runs_show_rejects_an_empty_run_id(capsys: pytest.CaptureFixture[str]) -> None:
    assert entry_module.run_cli(["runs", "show", ""]) == 2

    assert "RUN_ID must not be empty." in capsys.readouterr().err


def test_run_cli_reports_a_command_without_a_handler(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(entry_module, "_handlers", lambda: {})

    assert entry_module.run_cli(["analyzers", "list"]) == 2

    assert capsys.readouterr().err == "sattlint: Unknown command: analyzers\n"


def test_json_error_carries_the_config_warnings(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(_args: argparse.Namespace) -> int:
        raise CliError("boom", code="boom_code", exit_code=5)

    _install_handler(monkeypatch, fail)
    _install_warnings(monkeypatch, ("Config warning one", "Config warning two"))

    assert entry_module.run_cli(["analyzers", "list", "--format", "json"]) == 5

    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == "boom_code"
    assert payload["error"]["details"]["warnings"] == ["Config warning one", "Config warning two"]


def test_text_error_writes_each_config_warning_to_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(_args: argparse.Namespace) -> int:
        raise CliError("boom", code="boom_code", exit_code=5)

    _install_handler(monkeypatch, fail)
    _install_warnings(monkeypatch, ("Config warning one", "Config warning two"))

    assert entry_module.run_cli(["analyzers", "list"]) == 5

    assert capsys.readouterr().err == "Config warning one\nConfig warning two\nsattlint: boom\n"


def test_quiet_json_error_drops_the_config_warnings(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(_args: argparse.Namespace) -> int:
        raise CliError("boom", code="boom_code", exit_code=5)

    _install_handler(monkeypatch, fail)
    _install_warnings(monkeypatch, ("Config warning one",))

    assert entry_module.run_cli(["analyzers", "list", "--format", "json", "--quiet"]) == 5

    payload = json.loads(capsys.readouterr().err)
    assert "warnings" not in payload["error"]["details"]


def test_successful_text_run_writes_the_config_warnings(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_handler(monkeypatch, lambda _args: 0)
    _install_warnings(monkeypatch, ("Config warning one", "Config warning two"))

    assert entry_module.run_cli(["analyzers", "list"]) == 0

    assert capsys.readouterr().err == "Config warning one\nConfig warning two\n"


def test_successful_machine_run_keeps_the_config_warnings_off_stderr(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_handler(monkeypatch, lambda _args: 0)
    _install_warnings(monkeypatch, ("Config warning one",))

    assert entry_module.run_cli(["analyzers", "list", "--format", "json"]) == 0

    assert capsys.readouterr().err == ""


def test_interrupt_exits_130_with_a_short_message(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def interrupt(_args: argparse.Namespace) -> int:
        raise KeyboardInterrupt

    _install_handler(monkeypatch, interrupt)
    _install_warnings(monkeypatch, ())

    assert entry_module.run_cli(["analyzers", "list"]) == 130

    assert capsys.readouterr().err == "sattlint: interrupted\n"


# --- finding filters ---------------------------------------------------------------


def test_kind_filters_accept_a_documented_label_and_skip_blank_values() -> None:
    assert normalize_finding_filters(["", "  ", "Dead overwrite"]) == ("dataflow.dead_overwrite",)
    assert normalize_finding_filters(["Unused variable"]) == ("unused",)
    assert normalize_finding_filters(["unused"]) == ("unused",)


def test_filters_exclude_other_targets_analyzers_and_kinds() -> None:
    findings = flat_findings(
        _run_record(
            _finding(module_path=("Demo", "A")),
            _finding(module_path=("Demo", "B"), message="a different finding"),
        )
    )

    assert filter_findings(findings, FindingFilters(targets=("Other",))) == []
    assert filter_findings(findings, FindingFilters(analyzers=("icf",))) == []
    assert filter_findings(findings, FindingFilters(kinds=("shadowing",))) == []


def test_module_filter_without_segments_selects_nothing() -> None:
    findings = flat_findings(_run_record(_finding(module_path=("Demo", "A"))))

    assert filter_findings(findings, FindingFilters(modules=("./*",))) == []
    assert filter_findings(findings, FindingFilters()) == findings


def test_module_path_with_an_empty_segment_never_matches_a_target_prefix() -> None:
    findings = flat_findings(_run_record(_finding(module_path=("Root", ""))))

    assert [finding.module for finding in findings] == ["Root."]
    assert filter_findings(findings, FindingFilters(modules=("Demo.Pump",))) == []
    assert filter_findings(findings, FindingFilters(modules=("Demo.Pump",), exact_module=True)) == []


# --- run resolution ----------------------------------------------------------------


def test_no_readable_run_reports_a_skipped_schema_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skipped = SkippedRun(run_id="run-bad", reason="unknown_schema")
    monkeypatch.setattr(findings_module, "list_runs", lambda: ())
    monkeypatch.setattr(findings_module, "scan_runs", lambda: RunScan(skipped=(skipped,)))

    with pytest.raises(CliError) as exc_info:
        resolve_run("latest")

    error = exc_info.value
    assert error.code == "run_unreadable"
    assert error.details == {"run_id": "run-bad", "reason": "unknown_schema", "detail": ""}
    assert error.message.startswith("Run run-bad cannot be read: its schema version is not supported by this build.")
    assert "Truncated record." not in error.message


def test_no_readable_run_quotes_the_skipped_record_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skipped = SkippedRun(run_id="run-bad", reason="unreadable", detail="truncated record")
    monkeypatch.setattr(findings_module, "list_runs", lambda: ())
    monkeypatch.setattr(findings_module, "scan_runs", lambda: RunScan(skipped=(skipped,)))

    with pytest.raises(CliError) as exc_info:
        resolve_run("latest")

    error = exc_info.value
    assert error.code == "run_unreadable"
    assert error.message.startswith("Run run-bad cannot be read: the record could not be read. Truncated record.")


def test_project_with_only_a_skipped_run_reports_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = _summary("other-run", project_path="/p/other.slproj")
    skipped = SkippedRun(run_id="mine-bad", reason="unreadable", project_path="/p/mine.slproj")
    monkeypatch.setattr(findings_module, "list_runs", lambda: (other,))
    monkeypatch.setattr(findings_module, "scan_runs", lambda: RunScan(summaries=(other,), skipped=(skipped,)))

    with pytest.raises(CliError) as exc_info:
        resolve_run("latest", project_path="/p/mine.slproj")

    assert exc_info.value.code == "run_unreadable"
    assert exc_info.value.details["run_id"] == "mine-bad"


def test_prefix_with_only_a_skipped_match_reports_it(monkeypatch: pytest.MonkeyPatch) -> None:
    other = _summary("other-run")
    skipped = SkippedRun(run_id="run-bad", reason="unknown_schema")
    monkeypatch.setattr(findings_module, "list_runs", lambda: (other,))
    monkeypatch.setattr(findings_module, "scan_runs", lambda: RunScan(summaries=(other,), skipped=(skipped,)))

    with pytest.raises(CliError) as exc_info:
        resolve_run("run-b")

    assert exc_info.value.code == "run_unreadable"
    assert exc_info.value.details["run_id"] == "run-bad"


def test_latest_with_only_unloadable_runs_reports_no_loaded_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summaries = (_summary("one"), _summary("two"))
    monkeypatch.setattr(findings_module, "list_runs", lambda: summaries)
    monkeypatch.setattr(findings_module, "load_run", lambda _run_id: None)

    with pytest.raises(CliError) as exc_info:
        resolve_run("latest")

    error = exc_info.value
    assert error.code == "run_not_found"
    assert error.message == "No stored analysis run could be loaded."
    assert error.details == {"available": ["one", "two"]}


def test_selected_run_that_cannot_be_loaded_reports_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(findings_module, "list_runs", lambda: (_summary("run-9"),))
    monkeypatch.setattr(findings_module, "load_run", lambda _run_id: None)

    with pytest.raises(CliError) as exc_info:
        resolve_run("run-9")

    error = exc_info.value
    assert error.code == "run_not_found"
    assert error.message == "Run 'run-9' could not be loaded."


# --- project lookup ----------------------------------------------------------------


def test_project_discovery_reports_when_no_project_is_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(project_module, "discover_project", lambda: None)

    with pytest.raises(CliError) as exc_info:
        resolve_project_file(None)

    error = exc_info.value
    assert error.code == "project_not_found"
    assert error.message == f"No {SLPROJ_FILENAME} found from the current directory upward. Use --project PATH."


def test_project_selection_rejects_a_blank_path() -> None:
    with pytest.raises(CliError) as exc_info:
        resolve_project_file("   ")

    error = exc_info.value
    assert error.code == "usage_error"
    assert error.message == "Project path is empty. Pass a .slproj path or omit --project to discover one."


def test_project_directory_without_a_project_file_reports_it(tmp_path: Path) -> None:
    with pytest.raises(CliError) as exc_info:
        resolve_project_file(str(tmp_path))

    error = exc_info.value
    assert error.code == "project_not_found"
    assert error.message == f"No {SLPROJ_FILENAME} found in {tmp_path}."


def test_unreadable_user_config_is_a_project_config_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = load_project(_write_project(tmp_path / "app.slproj"))
    config_path = tmp_path / "config.toml"
    config_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(project_module, "config_path_location", lambda: config_path)

    def fail(*_args: object, **_kwargs: object) -> tuple[ConfigDict, bool]:
        raise ValueError("bad toml")

    monkeypatch.setattr(project_module, "load_config", fail)

    with pytest.raises(CliError) as exc_info:
        effective_project_config(project)

    error = exc_info.value
    assert error.code == "config_invalid"
    assert error.message == f"Could not load user config {config_path}: bad toml"


# --- menu summaries ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("targets", "expected"),
    [
        ([], "No analysis targets configured yet. Open Configuration Settings first."),
        (["Demo"], "1 target configured: Demo"),
        (["A", "B"], "2 targets configured: A, B"),
        (["A", "B", "C"], "3 targets configured: A, B, C"),
        (["A", "B", "C", "D"], "4 targets configured: A, B, C, ..."),
    ],
)
def test_summarize_targets_describes_the_configured_targets(targets: list[str], expected: str) -> None:
    cfg = _config()

    assert menu_module.summarize_targets(cfg, get_analyzed_targets_fn=_configured_targets(targets)) == expected


def test_help_text_reports_the_current_target_status() -> None:
    cfg = _config()

    text = menu_module.get_help_text(
        cfg,
        get_analyzed_targets_fn=_configured_targets(["Demo"]),
        summarize_targets_fn=lambda _cfg: "1 target configured: Demo",
    )

    assert text.startswith("--- Help ---\n")
    assert "SattLint analyzes configured programs and libraries" in text
    assert text.endswith("\nCurrent target status: 1 target configured: Demo")


# --- SARIF fields ------------------------------------------------------------------


def _required_object(value: object) -> dict[str, object]:
    assert is_str_keyed_dict(value)
    return value


def _first_object(value: object) -> dict[str, object]:
    """The first object of a JSON array."""
    assert is_object_list(value) and value
    return _required_object(value[0])


def _config() -> ConfigDict:
    """A complete config table at the built-in defaults."""
    return ConfigDict(**deepcopy(DEFAULT_CONFIG))


def _sarif_run(findings: Sequence[FlatFinding], *, run_id: str | None) -> JsonObject:
    return build_sarif(findings, run_id=run_id)


def test_sarif_records_the_end_line_and_the_run_id() -> None:
    findings = flat_findings(
        _run_record(_finding(file="programs/Demo.s", line=12, column=4, end_line=14)),
    )

    document = _sarif_run(findings, run_id="run-7")

    run = _first_object(document["runs"])
    result = _first_object(run["results"])
    location = _first_object(result["locations"])
    physical = _required_object(location["physicalLocation"])
    assert physical["region"] == {"startLine": 12, "startColumn": 4, "endLine": 14}
    assert run["automationDetails"] == {"id": "run-7"}


def test_sarif_omits_the_end_line_and_run_id_when_absent() -> None:
    findings = flat_findings(_run_record(_finding(file="programs/Demo.s", line=5)))

    document = _sarif_run(findings, run_id=None)

    run = _first_object(document["runs"])
    result = _first_object(run["results"])
    location = _first_object(result["locations"])
    physical = _required_object(location["physicalLocation"])
    assert physical["region"] == {"startLine": 5}
    assert "automationDetails" not in run


# --- output stream helpers ---------------------------------------------------------


class _RejectingTextStream:
    """A text stream whose write rejects every character, like an ASCII console."""

    def write(self, _text: str, /) -> int:
        raise UnicodeEncodeError("ascii", "text", 0, 1, "ordinal not in range(128)")

    def flush(self) -> None:
        return None


class _UnbufferedTextStream(_RejectingTextStream):
    """No buffer attribute, so the encoding fallback has nowhere to write."""


class _BufferedTextStream(_RejectingTextStream):
    def __init__(self) -> None:
        self.buffer = io.BytesIO()


def test_write_stream_reraises_when_the_stream_has_no_buffer() -> None:
    with pytest.raises(UnicodeEncodeError):
        write_stream(cast("TextIO", _UnbufferedTextStream()), "Grüße")


def test_write_stream_falls_back_to_the_utf8_buffer() -> None:
    stream = _BufferedTextStream()

    write_stream(cast("TextIO", stream), "Grüße")

    assert stream.buffer.getvalue() == "Grüße".encode("utf-8", errors="backslashreplace")


def test_emit_text_writes_nothing_for_no_lines(capsys: pytest.CaptureFixture[str]) -> None:
    emit_text([])

    assert capsys.readouterr().out == ""

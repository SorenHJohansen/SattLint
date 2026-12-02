# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Coverage of the child-run protocol helpers and their cleanup contract.

The end-to-end child runs live beside this module. These tests pin the document
decoding the parent depends on and the cleanup a real child only reaches when it
misbehaves, so the failure paths are exercised without spawning a real analysis.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from copy import deepcopy
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from sattlint.application import subprocess_analysis as subprocess_analysis_module
from sattlint.application.checks_results import TargetLoadFailure
from sattlint.config.defaults import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict

_REAL_SUBPROCESS = SimpleNamespace(
    DEVNULL=subprocess.DEVNULL,
    PIPE=subprocess.PIPE,
    TimeoutExpired=subprocess.TimeoutExpired,
)


def _cfg(**overrides: object) -> ConfigDict:
    return cast(ConfigDict, {**deepcopy(DEFAULT_CONFIG), **overrides})


def test_project_data_treats_a_scalar_target_list_as_empty() -> None:
    data = subprocess_analysis_module._project_data_from_config(
        _cfg(analyzed_programs_and_libraries="MinimalProgram"),
        ["comment-code"],
    )

    assert data["analyzed_programs_and_libraries"] == []
    assert data["analyzers"] == ["comment-code"]


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("count", 3),
        ("enabled", True),
        ("ratio", 1.5),
        ("label", "fast"),
        ("paths", ["a", "b"]),
        ("nested", {"key": [1, None]}),
    ],
)
def test_project_data_decodes_json_analysis_settings(setting: str, value: object) -> None:
    data = subprocess_analysis_module._project_data_from_config(_cfg(analysis={setting: value}), [])

    assert data["analysis"] == {setting: value}


def test_project_data_rejects_a_calendar_date_setting() -> None:
    cfg = _cfg(analysis={"since": date(2026, 1, 2)})

    with pytest.raises(ValueError, match="Analysis setting 'since' is not a JSON value"):
        subprocess_analysis_module._project_data_from_config(cfg, [])


def test_read_run_id_skips_blank_lines_and_trims_the_id(tmp_path: Path) -> None:
    output = tmp_path / "run.ndjson"
    envelope: dict[str, object] = {
        "record_type": "envelope",
        "run_id": "  run-1  ",
        "failures": [],
        "failed_targets": 1,
    }
    output.write_text("\n  \n" + json.dumps(envelope) + "\n", encoding="utf-8")

    assert subprocess_analysis_module._read_run_id(output) == "run-1"


def test_read_run_id_rejects_a_non_envelope_first_record(tmp_path: Path) -> None:
    output = tmp_path / "run.ndjson"
    output.write_text(json.dumps({"record_type": "finding"}) + "\n", encoding="utf-8")

    assert subprocess_analysis_module._read_run_id(output) is None


def test_read_run_id_returns_none_when_the_output_is_gone(tmp_path: Path) -> None:
    assert subprocess_analysis_module._read_run_id(tmp_path / "missing.ndjson") is None


def test_partial_failures_skip_blank_lines(tmp_path: Path) -> None:
    output = tmp_path / "run.ndjson"
    envelope = {
        "record_type": "envelope",
        "run_id": None,
        "failures": [{"target": "Bad", "message": "could not read Bad.s"}],
        "failed_targets": None,
    }
    output.write_text("\n" + json.dumps(envelope) + "\n", encoding="utf-8")

    partial = subprocess_analysis_module._read_partial_failures(output)

    assert partial is not None
    assert partial.failures == (TargetLoadFailure(target_name="Bad", message="could not read Bad.s"),)
    assert partial.failed_targets == 1


def test_partial_failures_ignore_a_non_mapping_record_and_default_the_kind(tmp_path: Path) -> None:
    output = tmp_path / "run.ndjson"
    envelope = {
        "record_type": "envelope",
        "run_id": None,
        "failures": [
            7,
            {"target": "Bad", "message": "Bad.s vanished", "kind": "unexpected"},
        ],
        "failed_targets": 1,
    }
    output.write_text(json.dumps(envelope) + "\n", encoding="utf-8")

    partial = subprocess_analysis_module._read_partial_failures(output)

    assert partial is not None
    assert partial.failures == (TargetLoadFailure(target_name="Bad", message="Bad.s vanished", kind="load"),)


def test_partial_failures_return_none_when_the_output_is_gone(tmp_path: Path) -> None:
    assert subprocess_analysis_module._read_partial_failures(tmp_path / "missing.ndjson") is None


def test_stderr_failures_require_the_error_command() -> None:
    lines = [json.dumps({"command": "analyze", "error": {"details": {"Bad": "cannot read"}}})]

    assert subprocess_analysis_module._read_stderr_failures(lines) is None


def test_stderr_failures_read_every_named_detail() -> None:
    lines = [json.dumps({"command": "error", "error": {"details": {"Bad": "cannot read", "Broken": "parse"}}})]

    failures = subprocess_analysis_module._read_stderr_failures(lines)

    assert failures == (
        TargetLoadFailure(target_name="Bad", message="cannot read"),
        TargetLoadFailure(target_name="Broken", message="parse"),
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"command": 3, "error": {"details": {}}},
        {"command": "error", "error": {"details": [1]}},
        {"command": "error", "error": "not an envelope"},
    ],
)
def test_stderr_failures_ignore_malformed_envelopes(payload: object) -> None:
    assert subprocess_analysis_module._read_stderr_failures([json.dumps(payload)]) is None


def test_error_envelope_rejects_a_non_mapping_payload() -> None:
    assert subprocess_analysis_module._error_envelope([1, 2]) is None


class _FinishedProcess:
    """A child that produced no stderr at all and exited cleanly."""

    stderr: None = None

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        return 0

    def poll(self) -> int:
        return 0


class _BrokenStream:
    def __iter__(self) -> Iterator[str]:
        yield "partial line\n"
        raise RuntimeError("stream broke")


class _RunningProcess:
    """A child whose stream dies while the process keeps running."""

    def __init__(self) -> None:
        self.stderr = _BrokenStream()
        self.timeout_waits: list[float] = []

    def wait(self, timeout: float | None = None) -> int:
        if timeout is None:
            raise AssertionError("the failing stream must not reach the exit-code wait")
        self.timeout_waits.append(timeout)
        raise subprocess.TimeoutExpired("sattlint", timeout)

    def poll(self) -> None:
        return None


def _patch_popen(monkeypatch: pytest.MonkeyPatch, popen: object) -> None:
    monkeypatch.setattr(
        subprocess_analysis_module,
        "subprocess",
        SimpleNamespace(**{**_REAL_SUBPROCESS.__dict__, "Popen": popen}),
    )


def test_a_child_without_a_stderr_pipe_reports_no_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _FinishedProcess()
    _patch_popen(monkeypatch, lambda *_args, **_kwargs: process)

    result = subprocess_analysis_module.run_checks_result_in_subprocess(
        _cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
    )

    assert result.cancelled is False
    assert result.output_lines == ()
    assert result.run_id is None
    assert result.failures == ()


def test_a_broken_stderr_stream_terminates_the_running_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    process = _RunningProcess()
    _patch_popen(monkeypatch, lambda *_args, **_kwargs: process)
    terminated: list[tuple[object, bool]] = []
    monkeypatch.setattr(
        subprocess_analysis_module,
        "terminate_process_tree",
        lambda child, *, force: terminated.append((child, force)),
    )
    emitted: list[str] = []

    with pytest.raises(RuntimeError, match="stream broke"):
        subprocess_analysis_module.run_checks_result_in_subprocess(
            _cfg(),
            ["comment-code"],
            project_path=str(tmp_path / "project.slproj"),
            emit_output=emitted.append,
        )

    assert emitted == ["partial line"]
    assert terminated == [(process, True)]
    assert process.timeout_waits == [2]


def test_a_child_that_cannot_start_propagates_the_spawn_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_popen(*_args: object, **_kwargs: object) -> object:
        raise FileNotFoundError("no interpreter")

    _patch_popen(monkeypatch, fail_popen)

    with pytest.raises(FileNotFoundError, match="no interpreter"):
        subprocess_analysis_module.run_checks_result_in_subprocess(
            _cfg(),
            ["comment-code"],
            project_path=str(tmp_path / "project.slproj"),
        )

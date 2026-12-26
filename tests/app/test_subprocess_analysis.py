# pyright: reportPrivateUsage=false
"""The interactive analysis path runs in a child process.

The child returns the run to history; the long-lived app never holds the
parsed project graphs or analyzer indexes that produced it.
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path

import pytest

from sattlint.application import cancellation as cancellation_module
from sattlint.application import subprocess_analysis as subprocess_analysis_module
from sattlint.application.cancellation import (
    AnalysisCancellation,
    keep_child_with_parent,
    process_group_spawn_kwargs,
)
from sattlint.application.checks_results import ChecksRunResult, TargetLoadFailure
from sattlint.application.subprocess_analysis import run_checks_result_in_subprocess
from sattlint.config.defaults import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core.progress import ProgressPhase
from sattlint.runs import load_run


def test_subprocess_run_streams_output_and_returns_a_saved_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.name == "nt":
        cache_base = tmp_path / "appdata"
        monkeypatch.setenv("APPDATA", str(cache_base))
        runs_dir = cache_base / "sattlint" / "cache" / "runs"
    else:
        cache_base = tmp_path / "cache"
        monkeypatch.setenv("XDG_CACHE_HOME", str(cache_base))
        runs_dir = cache_base / "sattlint" / "runs"
    cfg = _valid_corpus_cfg()

    lines: list[str] = []
    result = run_checks_result_in_subprocess(cfg, ["comment-code"], emit_output=lines.append)

    assert result.cancelled is False
    assert result.failures == ()
    assert result.run_id is not None
    assert any("MinimalProgram" in line for line in lines)

    # The child resolves the platform cache base itself; the test fixture
    # patches the parent's resolver to a different path, so point at the
    # child's directory.
    record = load_run(result.run_id, runs_dir=runs_dir)
    assert record is not None
    assert [target.target_name for target in record.targets] == ["MinimalProgram"]


def test_subprocess_run_forwards_progress_records_and_keeps_them_out_of_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def progress_line(payload: Mapping[str, object]) -> str:
        return "sattlint-progress " + json.dumps(payload, separators=(",", ":"))

    start = {
        "schema_version": 1,
        "record_type": "progress",
        "phase": "start",
        "target_total": 1,
        "analyzer_total": 1,
        "project_wide_total": 0,
        "target_index": 0,
        "target_name": "",
        "analyzer_index": 0,
        "analyzer_name": "",
        "analyzer_key": "",
        "project_wide": False,
    }
    loading = {
        **start,
        "phase": "loading",
        "target_index": 1,
        "target_name": "TargetA",
    }
    script = (
        "import sys\n"
        f"sys.stderr.write({progress_line(start)!r} + '\\n')\n"
        "sys.stderr.write('human line\\n')\n"
        f"sys.stderr.write({progress_line(loading)!r} + '\\n')\n"
        "sys.stderr.flush()\n"
    )

    def command(**_kwargs: object) -> list[str]:
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    emitted: list[str] = []
    events: list[object] = []
    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
        emit_output=emitted.append,
        progress=events.append,
    )

    assert emitted == ["human line"]
    assert list(result.output_lines) == ["human line"]
    assert [getattr(event, "phase", None) for event in events] == [
        ProgressPhase.START,
        ProgressPhase.LOADING,
    ]
    assert getattr(events[1], "target_name", "") == "TargetA"
    assert not any("sattlint-progress" in line for line in result.output_lines)


def test_partial_child_exit_surfaces_per_target_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope = {
        "schema_version": 1,
        "command": "analyze",
        "record_type": "envelope",
        "run_id": None,
        "failures": [
            {
                "target": "Bad",
                "kind": "read",
                "message": "Could not read /tmp/Bad.s for target 'Bad': Permission denied.",
                "path": "/tmp/Bad.s",
                "line": None,
                "column": None,
            },
            {
                "target": "Broken",
                "kind": "parse",
                "message": "Broken: failed to parse Broken.s",
                "path": "/tmp/Broken.s",
                "line": 4,
                "column": 2,
            },
        ],
        "failed_targets": 2,
    }

    def command(*, output_path: Path, **_kwargs: object) -> list[str]:
        script = (
            "import json\n"
            f"open({str(output_path)!r}, 'w', encoding='utf-8').write(json.dumps({envelope!r}) + '\\n')\n"
            "raise SystemExit(2)\n"
        )
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
    )

    assert result.cancelled is False
    assert result.run_id is None
    assert result.total_failed_targets == 2
    assert result.failures == (
        TargetLoadFailure(
            target_name="Bad",
            message="Could not read /tmp/Bad.s for target 'Bad': Permission denied.",
            kind="read",
            path="/tmp/Bad.s",
        ),
        TargetLoadFailure(
            target_name="Broken",
            message="Broken: failed to parse Broken.s",
            kind="parse",
            path="/tmp/Broken.s",
            line=4,
            column=2,
        ),
    )


def test_a_failed_child_run_id_is_returned_on_a_partial_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope = {
        "schema_version": 1,
        "command": "analyze",
        "record_type": "envelope",
        "run_id": None,
        "failures": [{"target": "Bad", "kind": "load", "message": "could not be loaded"}],
        "failed_targets": 1,
    }

    def command(*, output_path: Path, run_id_path: Path | None, **_kwargs: object) -> list[str]:
        assert run_id_path is not None
        script = (
            "import json\n"
            f"open({str(output_path)!r}, 'w', encoding='utf-8').write(json.dumps({envelope!r}) + '\\n')\n"
            f"open({str(run_id_path)!r}, 'w', encoding='utf-8').write('failed-run-id\\n')\n"
            "raise SystemExit(2)\n"
        )
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
    )

    assert result.total_failed_targets == 1
    assert result.run_id == "failed-run-id"


def test_a_failed_child_run_id_is_returned_on_an_error_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error_envelope = {
        "schema_version": 1,
        "command": "error",
        "error": {
            "code": "target_load_failed",
            "message": "Analysis stopped because 1 target(s) could not be loaded.",
            "details": {"Bad": "could not be loaded"},
        },
    }

    def command(*, output_path: Path, run_id_path: Path | None, **_kwargs: object) -> list[str]:
        assert run_id_path is not None
        script = (
            "import json, sys\n"
            f"open({str(run_id_path)!r}, 'w', encoding='utf-8').write('failed-run-id\\n')\n"
            f"sys.stderr.write(json.dumps({error_envelope!r}) + '\\n')\n"
            "raise SystemExit(2)\n"
        )
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
    )

    assert [failure.target_name for failure in result.failures] == ["Bad"]
    assert result.run_id == "failed-run-id"


def test_non_partial_child_exit_keeps_the_generic_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error_envelope = {
        "schema_version": 1,
        "command": "error",
        "error": {
            "code": "target_load_failed",
            "message": "Analysis stopped because 1 target(s) could not be loaded.",
            "details": {"Bad": "could not be loaded"},
        },
    }

    def command(*, output_path: Path, **_kwargs: object) -> list[str]:
        script = (
            "import json\n"
            f"open({str(output_path)!r}, 'w', encoding='utf-8').write(json.dumps({error_envelope!r}) + '\\n')\n"
            "raise SystemExit(2)\n"
        )
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
    )

    assert result.run_id is None
    assert result.failures == (TargetLoadFailure(target_name="analysis", message="Child process exited with 2."),)


def test_partial_child_exit_keeps_the_true_failed_target_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capped = [
        {"target": f"Bad{index}", "kind": "load", "message": f"Bad{index} could not be loaded"} for index in range(12)
    ]
    envelope = {
        "schema_version": 1,
        "command": "analyze",
        "record_type": "envelope",
        "run_id": None,
        "failures": capped,
        "failed_targets": 20,
    }

    def command(*, output_path: Path, **_kwargs: object) -> list[str]:
        script = (
            "import json\n"
            f"open({str(output_path)!r}, 'w', encoding='utf-8').write(json.dumps({envelope!r}) + '\\n')\n"
            "raise SystemExit(2)\n"
        )
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
    )

    assert len(result.failures) == 12
    assert result.total_failed_targets == 20


def test_a_malformed_child_envelope_is_not_a_partial_result(tmp_path: Path) -> None:
    output = tmp_path / "out.ndjson"
    output.write_text("{not json\n", encoding="utf-8")
    assert subprocess_analysis_module._read_partial_failures(output) is None

    output.write_text('{"record_type": "finding"}\n', encoding="utf-8")
    assert subprocess_analysis_module._read_partial_failures(output) is None

    output.write_text(
        '{"record_type": "envelope", "failures": [{"target": "", "message": 3}]}\n',
        encoding="utf-8",
    )
    assert subprocess_analysis_module._read_partial_failures(output) is None


def _analysis_cfg() -> ConfigDict:
    return ConfigDict(**deepcopy(DEFAULT_CONFIG))


def _valid_corpus_cfg() -> ConfigDict:
    fixture_dir = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "valid"
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg["analyzed_programs_and_libraries"] = ["MinimalProgram"]
    cfg["program_dir"] = str(fixture_dir)
    cfg["ABB_lib_dir"] = str(fixture_dir)
    cfg["icf_dir"] = ""
    cfg["other_lib_dirs"] = []
    cfg["mode"] = "draft"
    return cfg


def _shadow_module_source(marker: Path) -> str:
    """Python source that proves it ran by creating ``marker``."""
    return f"from pathlib import Path\n\nPath({str(marker)!r}).touch()\n"


def test_cancelled_subprocess_run_stops_promptly_with_its_worker_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancel must reach the forked workers too, not only the child process.

    The child below starts a grandchild that keeps the shared stderr pipe open
    and then sleeps. Killing only the child would leave that pipe open, so the
    output reader would block; a passing test therefore proves the process group
    was signalled.
    """
    script = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        # The parent emits each line, so one line proves the stream is live
        # before the cancel lands.
        "sys.stderr.write('analysis started\\n')\n"
        "sys.stderr.flush()\n"
        "time.sleep(60)\n"
    )

    def command(**_kwargs: object) -> list[str]:
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    started = threading.Event()
    cancellation = AnalysisCancellation()
    results: list[ChecksRunResult] = []

    def emit_output(_text: str) -> None:
        started.set()

    def run() -> None:
        results.append(
            run_checks_result_in_subprocess(
                _analysis_cfg(),
                ["comment-code"],
                project_path=str(tmp_path / "project.slproj"),
                emit_output=emit_output,
                cancellation=cancellation,
            )
        )

    worker = threading.Thread(target=run, daemon=True)
    try:
        worker.start()
        assert started.wait(10)
        started_at = time.monotonic()
        cancellation.cancel()
        worker.join(5)

        assert not worker.is_alive()
        assert time.monotonic() - started_at < 5
        assert results[0].cancelled is True
    finally:
        cancellation.cancel(force=True)
        worker.join(5)


@pytest.mark.skipif(os.name == "nt", reason="POSIX signal semantics")
def test_cancel_escalates_to_a_kill_when_sigint_is_ignored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The watchdog is the only thing that can stop a SIGINT-ignoring tree."""
    script = (
        "import signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "subprocess.Popen([sys.executable, '-c', "
        "'import signal, time; signal.signal(signal.SIGINT, signal.SIG_IGN); time.sleep(60)'])\n"
        "sys.stderr.write('analysis started\\n')\n"
        "sys.stderr.flush()\n"
        "time.sleep(60)\n"
    )

    def command(**_kwargs: object) -> list[str]:
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    started = threading.Event()
    cancellation = AnalysisCancellation()
    results: list[ChecksRunResult] = []

    def run() -> None:
        results.append(
            run_checks_result_in_subprocess(
                _analysis_cfg(),
                ["comment-code"],
                project_path=str(tmp_path / "project.slproj"),
                emit_output=lambda _text: started.set(),
                cancellation=cancellation,
            )
        )

    worker = threading.Thread(target=run, daemon=True)
    try:
        worker.start()
        assert started.wait(10)
        cancellation.cancel()
        worker.join(6)

        assert not worker.is_alive()
        assert results[0].cancelled is True
    finally:
        cancellation.cancel(force=True)
        worker.join(6)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group semantics")
def test_cancel_kills_the_group_after_the_direct_child_already_exited(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dead child must not make Cancel skip the live worker that holds stderr."""
    script = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "sys.stderr.write('analysis started\\n')\n"
        "sys.stderr.flush()\n"
        "time.sleep(1)\n"
        "raise SystemExit(3)\n"
    )

    def command(**_kwargs: object) -> list[str]:
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    started = threading.Event()
    cancellation = AnalysisCancellation()
    results: list[ChecksRunResult] = []

    def run() -> None:
        results.append(
            run_checks_result_in_subprocess(
                _analysis_cfg(),
                ["comment-code"],
                project_path=str(tmp_path / "project.slproj"),
                emit_output=lambda _text: started.set(),
                cancellation=cancellation,
            )
        )

    worker = threading.Thread(target=run, daemon=True)
    try:
        worker.start()
        assert started.wait(10)
        time.sleep(1.5)  # the direct child exits; its grandchild keeps the pipe open
        cancellation.cancel()
        worker.join(5)

        assert not worker.is_alive()
        assert results[0].cancelled is True
    finally:
        cancellation.cancel(force=True)
        worker.join(5)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group semantics")
def test_atexit_hook_stops_a_tracked_process_group() -> None:
    cancellation = AnalysisCancellation()
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=True,
        text=True,
    )
    try:
        cancellation.attach(process)
        cancellation_module._stop_tracked_processes()
        process.wait(timeout=5)
        assert process.poll() is not None
    finally:
        cancellation.detach(process)
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_cancel_requested_before_spawn_never_starts_a_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = tmp_path / "child-ran"
    script = f"import time; time.sleep(5); open({str(marker)!r}, 'w').close()\n"
    commands: list[object] = []

    def command(**_kwargs: object) -> list[str]:
        commands.append(_kwargs)
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)
    cancellation = AnalysisCancellation()
    cancellation.cancel()

    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
        cancellation=cancellation,
    )

    assert result.cancelled is True
    assert marker.exists() is False
    assert commands == []


def test_analyze_command_keeps_the_project_directory_off_sys_path(tmp_path: Path) -> None:
    run_id_path = tmp_path / "run.id"
    command = subprocess_analysis_module._analyze_command(
        project_path=tmp_path / "project.slproj",
        output_path=tmp_path / "run.ndjson",
        selected_keys=["comment-code"],
        run_id_path=run_id_path,
    )

    assert command[:4] == [sys.executable, "-P", "-m", subprocess_analysis_module.ANALYZE_MODULE]
    assert command[command.index("--diagnostics") + 1] == "summary"
    assert command[command.index("--run-id-file") + 1] == str(run_id_path)
    assert "--internal-result-only" in command


def test_analyze_command_omits_the_run_id_file_without_a_path(tmp_path: Path) -> None:
    command = subprocess_analysis_module._analyze_command(
        project_path=tmp_path / "project.slproj",
        output_path=tmp_path / "run.ndjson",
        selected_keys=[],
        run_id_path=None,
    )

    assert "--run-id-file" not in command
    assert "--analyzer" not in command


def test_prewarm_command_keeps_the_project_directory_off_sys_path(tmp_path: Path) -> None:
    project_path = tmp_path / "project.slproj"
    command = subprocess_analysis_module._prewarm_command(project_path=project_path)

    assert command == [
        sys.executable,
        "-P",
        "-m",
        subprocess_analysis_module.ANALYZE_MODULE,
        "prewarm",
        "--project",
        str(project_path),
        "--quiet",
    ]


def test_read_run_id_file_handles_a_missing_path_and_unreadable_file(tmp_path: Path) -> None:
    assert subprocess_analysis_module._read_run_id_file(None) is None
    assert subprocess_analysis_module._read_run_id_file(tmp_path / "missing.id") is None

    path = tmp_path / "run.id"
    path.write_text("  run-from-file  ", encoding="utf-8")
    assert subprocess_analysis_module._read_run_id_file(path) == "run-from-file"

    path.write_text("   ", encoding="utf-8")
    assert subprocess_analysis_module._read_run_id_file(path) is None


def test_subprocess_reads_the_run_id_file_without_an_ndjson_dump(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def command(*, run_id_path: Path | None, **_kwargs: object) -> list[str]:
        assert run_id_path is not None
        run_id_path.write_text("run-from-file\n", encoding="utf-8")
        return [sys.executable, "-c", "raise SystemExit(0)"]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
    )

    assert result.cancelled is False
    assert result.run_id == "run-from-file"


def test_parent_emits_diagnostics_one_line_at_a_time_and_keeps_progress_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = {
        "schema_version": 1,
        "record_type": "progress",
        "phase": "start",
        "target_total": 1,
        "analyzer_total": 1,
        "project_wide_total": 0,
        "target_index": 0,
        "target_name": "",
        "analyzer_index": 0,
        "analyzer_name": "",
        "analyzer_key": "",
        "project_wide": False,
    }
    progress_record = "sattlint-progress " + json.dumps(start, separators=(",", ":"))

    def command(**_kwargs: object) -> list[str]:
        script = (
            "import sys\n"
            "sys.stderr.write('line 0\\n')\n"
            "sys.stderr.write('line 1\\n')\n"
            f"sys.stderr.write({progress_record!r} + '\\n')\n"
            "sys.stderr.write('tail line\\n')\n"
            "sys.stderr.flush()\n"
        )
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    timeline: list[tuple[str, object]] = []
    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
        emit_output=lambda text: timeline.append(("emit", text)),
        progress=lambda event: timeline.append(("progress", event.phase)),
    )

    assert [kind for kind, _ in timeline] == ["emit", "emit", "progress", "emit"]
    assert timeline[0][1] == "line 0"
    assert timeline[1][1] == "line 1"
    assert timeline[2][1] == ProgressPhase.START
    assert timeline[3][1] == "tail line"
    assert list(result.output_lines) == ["line 0", "line 1", "tail line"]


def test_child_environment_blocks_cwd_imports_even_without_the_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The environment form must hold on its own, not only through ``-P``."""
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    marker = project_dir / "shadow-imported"
    (project_dir / "shadow_module.py").write_text(_shadow_module_source(marker), encoding="utf-8")
    monkeypatch.chdir(project_dir)

    def command(**_kwargs: object) -> list[str]:
        # No ``-P`` here: the import can only fail because of the child's
        # environment.
        return [sys.executable, "-c", "import shadow_module"]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(project_dir / "project.slproj"),
    )

    assert marker.exists() is False
    assert any("ModuleNotFoundError" in line for line in result.output_lines)


def test_subprocess_run_never_imports_a_shadowing_project_module(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A project file named like the package must not run inside the child.

    The child inherits the working directory, which can be the analyzed project
    itself. A control run without the isolation proves that such a file really
    is imported when the working directory stays on ``sys.path``.
    """
    if os.name == "nt":
        monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    project_dir = tmp_path / "shadow-project"
    project_dir.mkdir()
    marker = project_dir / "shadow-imported"
    (project_dir / "sattlint.py").write_text(_shadow_module_source(marker), encoding="utf-8")

    control_env = {key: value for key, value in os.environ.items() if key != "PYTHONSAFEPATH"}
    control = subprocess.run(
        [sys.executable, "-m", "sattlint", "--version"],
        cwd=project_dir,
        env=control_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert marker.exists() is True, control.stderr
    marker.unlink()

    monkeypatch.chdir(project_dir)
    result = run_checks_result_in_subprocess(_valid_corpus_cfg(), ["comment-code"])

    # Checked first: a shadow import replaces the analysis entirely.
    assert marker.exists() is False
    assert result.failures == ()
    assert result.run_id is not None


def test_child_error_envelope_on_stderr_keeps_per_target_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error_envelope = {
        "schema_version": 1,
        "command": "error",
        "error": {
            "code": "target_load_failed",
            "message": "Analysis stopped because 2 target(s) could not be loaded.",
            "details": {"Bad": "Could not read Bad.s", "Broken": "Broken: failed to parse"},
        },
    }

    def command(*, output_path: Path, **_kwargs: object) -> list[str]:
        script = f"import json, sys\nsys.stderr.write(json.dumps({error_envelope!r}) + '\\n')\nraise SystemExit(2)\n"
        return [sys.executable, "-c", script]

    monkeypatch.setattr(subprocess_analysis_module, "_analyze_command", command)

    result = run_checks_result_in_subprocess(
        _analysis_cfg(),
        ["comment-code"],
        project_path=str(tmp_path / "project.slproj"),
    )

    assert result.total_failed_targets == 2
    assert [failure.target_name for failure in result.failures] == ["Bad", "Broken"]


_PARENT_DEATH_SCRIPT = """
import subprocess, sys, time
from sattlint.application.cancellation import AnalysisCancellation, process_group_spawn_kwargs

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **process_group_spawn_kwargs())
AnalysisCancellation().attach(child)
print(child.pid, flush=True)
time.sleep(60)
"""

_PLAIN_SCRIPT = """
import subprocess, sys, time

child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print(child.pid, flush=True)
time.sleep(60)
"""


def _start_parent_with_child(script: str, tmp_path: Path) -> tuple[subprocess.Popen[str], int]:
    """Start a stand-in parent and read the pid of the child it spawned."""
    parent = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        text=True,
        cwd=tmp_path,
    )
    assert parent.stdout is not None
    line = parent.stdout.readline()
    parent.stdout.close()
    reported = line.strip()
    if not reported:
        parent.kill()
        parent.wait(timeout=5)
        raise AssertionError("the parent did not report the pid of its child")
    return parent, int(reported)


def _windows_process_is_running(pid: int) -> bool:
    win_dll = getattr(ctypes, "WinDLL", None)
    if win_dll is None:
        return False
    kernel32 = win_dll("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) != 0
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _process_is_running(pid: int) -> bool:
    """Whether ``pid`` still runs; a zombie counts as gone."""
    if os.name == "nt":
        return _windows_process_is_running(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
    except OSError:
        return True
    return stat_text.rsplit(")", 1)[1].split()[0] != "Z"


def _wait_until_stopped(pid: int, *, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _process_is_running(pid):
            return True
        time.sleep(0.05)
    return False


def _force_stop(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], check=False, capture_output=True)
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        return


def _assert_child_stops_with_its_killed_parent(tmp_path: Path) -> None:
    parent, child_pid = _start_parent_with_child(_PARENT_DEATH_SCRIPT, tmp_path)
    try:
        assert _process_is_running(child_pid)
        parent.kill()  # SIGKILL: no atexit hook, no cancel request, no cleanup
        parent.wait(timeout=5)
        assert _wait_until_stopped(child_pid, timeout=5.0), "the analysis child outlived its killed parent"
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5)
        _force_stop(child_pid)


@pytest.mark.skipif(os.name != "posix", reason="POSIX parent-death signal")
def test_analysis_child_exits_when_its_parent_is_killed(tmp_path: Path) -> None:
    _assert_child_stops_with_its_killed_parent(tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="Windows job objects")
def test_analysis_child_exits_when_its_parent_is_killed_on_windows(tmp_path: Path) -> None:
    _assert_child_stops_with_its_killed_parent(tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX parent-death signal")
def test_without_the_lifetime_binding_a_killed_parent_leaves_the_child(tmp_path: Path) -> None:
    """The control: the same kill must leave an unbound child running."""
    parent, child_pid = _start_parent_with_child(_PLAIN_SCRIPT, tmp_path)
    try:
        parent.kill()
        parent.wait(timeout=5)
        time.sleep(0.5)
        assert _process_is_running(child_pid)
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5)
        _force_stop(child_pid)


@pytest.mark.skipif(os.name != "posix", reason="POSIX spawn options")
def test_spawn_options_arm_the_parent_death_signal() -> None:
    kwargs = process_group_spawn_kwargs()

    assert kwargs.get("start_new_session") is True
    assert callable(kwargs.get("preexec_fn"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX spawn options")
def test_spawn_options_omit_the_hook_without_the_kernel_feature(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cancellation_module, "_prctl_fn", lambda: None)

    assert process_group_spawn_kwargs() == {"start_new_session": True}


@pytest.mark.skipif(os.name != "posix", reason="POSIX parent-death signal")
def test_a_child_orphaned_before_arming_exits_instead_of_running() -> None:
    """A parent that died in the fork window must not leave the child running."""
    script = (
        "import os\n"
        "from sattlint.application.cancellation import _install_parent_death_signal\n"
        "_install_parent_death_signal(os.getppid() + 1)\n"
        "raise SystemExit(0)\n"
    )

    completed = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=False)

    assert completed.returncode == 1
    assert completed.stdout == ""


def test_parent_lifetime_binding_accepts_a_finished_child() -> None:
    process = subprocess.Popen([sys.executable, "-c", "pass"], text=True)
    try:
        keep_child_with_parent(process)
        assert process.wait(timeout=10) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

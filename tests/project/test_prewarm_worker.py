# pyright: reportPrivateUsage=false
"""Single-flight, generation, cancellation, and child-process prewarm tests."""

from __future__ import annotations

import argparse
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

from sattlint.application import prewarm as prewarm_module
from sattlint.application import prewarm_session as prewarm_session_module
from sattlint.application import subprocess_analysis as subprocess_module
from sattlint.application.cancellation import AnalysisCancellation
from sattlint.application.prewarm import prewarm_project_reports_in_subprocess
from sattlint.application.prewarm_session import PrewarmCoordinator
from sattlint.config.types import ConfigDict
from tests.helpers.app_projects import build_mini_project_context

pytestmark = pytest.mark.unit


def _wait_for(predicate: object, *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if callable(predicate) and predicate():
            return
        time.sleep(0.002)
    raise AssertionError("condition was not met before timeout")


def test_generation_token_single_flight_and_job_lifecycle() -> None:
    coordinator = PrewarmCoordinator()
    assert coordinator.generation == 0
    assert not coordinator.is_running
    first_token = coordinator.token
    assert first_token.generation == 0
    assert coordinator.is_current(first_token)
    first = AnalysisCancellation()
    second = AnalysisCancellation()
    assert coordinator.begin_job(first_token, first)
    assert coordinator.is_running
    assert not coordinator.begin_job(first_token, second)
    coordinator.finish_job(second)
    assert coordinator.is_running
    coordinator.finish_job(first)
    assert not coordinator.is_running
    assert coordinator.wait_idle(0.01)

    assert coordinator.advance_generation() == 1
    assert coordinator.generation == 1
    assert not coordinator.is_current(first_token)
    current = coordinator.token
    assert coordinator.is_current(current)
    next_job = AnalysisCancellation()
    assert coordinator.begin_job(current, next_job)
    assert coordinator.cancel_active(wait=False)
    assert next_job.cancelled
    coordinator.finish_job(next_job)
    assert coordinator.wait_idle(0.01)

    assert coordinator.cancel_active() is True
    coordinator.close()
    assert not coordinator.is_current(coordinator.token)
    assert not coordinator.begin_job(coordinator.token, AnalysisCancellation())
    assert coordinator.advance_generation() == 1
    assert coordinator.wait_idle(0.01)


def test_cache_writer_serializes_work_and_single_flight_is_strict() -> None:
    coordinator = PrewarmCoordinator()
    token = coordinator.token
    cancellation = AnalysisCancellation()
    started = threading.Event()
    release = threading.Event()
    writer_acquired = threading.Event()
    finished = threading.Event()

    def job() -> None:
        assert coordinator.begin_job(token, cancellation)
        try:
            with coordinator.cache_writer():
                started.set()
                assert release.wait(5)
        finally:
            coordinator.finish_job(cancellation)
            finished.set()

    job_thread = threading.Thread(target=job, daemon=True)
    job_thread.start()
    assert started.wait(5)
    assert not coordinator.begin_job(token, AnalysisCancellation())

    def writer() -> None:
        with coordinator.cache_writer():
            writer_acquired.set()

    writer_thread = threading.Thread(target=writer, daemon=True)
    writer_thread.start()
    assert not writer_acquired.wait(0.05)
    release.set()
    assert finished.wait(5)
    assert writer_acquired.wait(5)
    job_thread.join(5)
    writer_thread.join(5)


def test_cancel_waits_for_cancelled_job_and_begin_job_waits_for_unwind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    coordinator = PrewarmCoordinator()
    token = coordinator.token
    first = AnalysisCancellation()
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def job() -> None:
        assert coordinator.begin_job(token, first)
        started.set()
        assert release.wait(5)
        coordinator.finish_job(first)
        finished.set()

    thread = threading.Thread(target=job, daemon=True)
    thread.start()
    assert started.wait(5)
    assert coordinator.cancel_active(wait=True, timeout=0.01) is False
    assert coordinator.wait_idle(0.01) is False

    # An already-cancelled job blocks a new registration until it unwinds.
    first.cancel()
    monkeypatch.setattr(prewarm_session_module, "_WAIT_TIMEOUT_SECONDS", 0.01)
    assert not coordinator.begin_job(coordinator.token, AnalysisCancellation())
    release.set()
    assert finished.wait(5)
    thread.join(5)

    monkeypatch.setattr(prewarm_session_module, "_WAIT_TIMEOUT_SECONDS", 5.0)
    new_token = coordinator.token
    new_cancellation = AnalysisCancellation()
    result: list[bool] = []

    def register() -> None:
        result.append(coordinator.begin_job(new_token, new_cancellation))
        if result[-1]:
            coordinator.finish_job(new_cancellation)

    register_thread = threading.Thread(target=register, daemon=True)
    register_thread.start()
    register_thread.join(5)
    assert result == [True]


def test_begin_job_waits_for_cancelled_job_to_finish() -> None:
    coordinator = PrewarmCoordinator()
    first_token = coordinator.token
    first = AnalysisCancellation()
    assert coordinator.begin_job(first_token, first)
    first.cancel()
    started = threading.Event()
    finished = threading.Event()

    def finish_first() -> None:
        started.set()
        time.sleep(0.02)
        coordinator.finish_job(first)
        finished.set()

    thread = threading.Thread(target=finish_first, daemon=True)
    thread.start()
    assert started.wait(5)
    second = AnalysisCancellation()
    current_token = coordinator.token
    assert coordinator.begin_job(current_token, second)
    coordinator.finish_job(second)
    assert finished.wait(5)
    thread.join(5)


def test_close_cancels_an_active_job_and_waits_for_unwind() -> None:
    coordinator = PrewarmCoordinator()
    token = coordinator.token
    cancellation = AnalysisCancellation()
    started = threading.Event()
    finished = threading.Event()

    def job() -> None:
        assert coordinator.begin_job(token, cancellation)
        started.set()
        _wait_for(lambda: cancellation.cancelled)
        coordinator.finish_job(cancellation)
        finished.set()

    thread = threading.Thread(target=job, daemon=True)
    thread.start()
    assert started.wait(5)
    coordinator.close()
    assert finished.wait(5)
    thread.join(5)


def _mini_cfg(tmp_path: Path) -> ConfigDict:
    return cast(ConfigDict, build_mini_project_context(tmp_path / "project")["cfg"])


def _script_command(script: str) -> Callable[..., list[str]]:
    def command(*, project_path: Path) -> list[str]:
        del project_path
        return [sys.executable, "-c", script]

    return command


def _forbid_temporary_project(*_args: object, **_kwargs: object) -> object:
    pytest.fail("a cancelled prewarm must not create a temp project")


def test_prewarm_subprocess_streams_output_and_returns_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = "import sys\nsys.stderr.write('Prewarming analysis reports for 1 target(s)...\\n')\n"
    monkeypatch.setattr(subprocess_module, "_prewarm_command", _script_command(script))
    lines: list[str] = []
    assert prewarm_project_reports_in_subprocess(_mini_cfg(tmp_path), ["variables"], emit_output_fn=lines.append)
    assert lines == ["Prewarming analysis reports for 1 target(s)..."]


def test_prewarm_subprocess_returns_false_for_failure_and_already_cancelled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        subprocess_module,
        "_prewarm_command",
        _script_command("import sys; sys.exit(1)"),
    )
    assert not prewarm_project_reports_in_subprocess(_mini_cfg(tmp_path), ["variables"])

    cancelled = AnalysisCancellation()
    cancelled.cancel()
    monkeypatch.setattr(subprocess_module, "_temporary_project", _forbid_temporary_project)
    assert not prewarm_project_reports_in_subprocess(
        _mini_cfg(tmp_path),
        ["variables"],
        cancellation=cancelled,
    )


def test_prewarm_subprocess_cancellation_terminates_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cancellation = AnalysisCancellation()
    lines: list[str] = []

    def emit(line: str) -> None:
        lines.append(line)
        cancellation.cancel()

    script = "import sys, time\nsys.stderr.write('ready\\n')\nsys.stderr.flush()\ntime.sleep(30)\n"
    monkeypatch.setattr(subprocess_module, "_prewarm_command", _script_command(script))
    assert not prewarm_project_reports_in_subprocess(
        _mini_cfg(tmp_path),
        ["variables"],
        emit_output_fn=emit,
        cancellation=cancellation,
    )
    assert lines == ["ready"]

    # A failing stream leaves the child alive for the finally cleanup.
    def fail_stream(*_args: object, **_kwargs: object) -> list[str]:
        raise RuntimeError("stream failed")

    monkeypatch.setattr(subprocess_module, "_stream_child_output", fail_stream)
    monkeypatch.setattr(
        subprocess_module,
        "_prewarm_command",
        _script_command("import time; time.sleep(30)"),
    )
    with pytest.raises(RuntimeError, match="stream failed"):
        prewarm_project_reports_in_subprocess(_mini_cfg(tmp_path), ["variables"])

    def fail_spawn(*_args: object, **_kwargs: object) -> object:
        raise OSError("spawn failed")

    monkeypatch.setattr(subprocess_module.subprocess, "Popen", fail_spawn)
    with pytest.raises(OSError, match="spawn failed"):
        prewarm_project_reports_in_subprocess(_mini_cfg(tmp_path), ["variables"])


def test_hidden_prewarm_command_returns_success_failure_and_writes_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sattlint.cli import commands as commands_module  # noqa: PLC0415
    from sattlint.project.io import init_project  # noqa: PLC0415

    project = init_project(tmp_path / "cli" / ".slproj")
    seen: list[list[str]] = []

    def fake_prewarm(cfg: ConfigDict, keys: list[str], *, emit_output_fn: Callable[[str], None] | None = None) -> bool:
        del cfg
        seen.append(list(keys))
        assert emit_output_fn is not None
        emit_output_fn("Prewarming analysis reports for 1 target(s)...")
        return len(seen) == 1

    monkeypatch.setattr(prewarm_module, "prewarm_project_reports", fake_prewarm)
    args = argparse.Namespace(project=str(project.path), analyzer=["variables"], quiet=True)
    assert commands_module.command_prewarm(args) == 0
    captured = capsys.readouterr()
    assert "Prewarming analysis reports for 1 target(s)..." in captured.err
    assert captured.out == ""
    assert seen == [["variables"]]
    assert commands_module.command_prewarm(args) == 1
    assert seen == [["variables"], ["variables"]]

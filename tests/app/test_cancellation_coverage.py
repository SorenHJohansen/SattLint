# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Platform and lifetime branches of the analysis cancellation surface.

The Windows job-object calls and the POSIX signal calls run through recording
fakes: every test asserts which OS entry point was chosen and with which
arguments, never that a real signal reached a live process. The module-level
``prctl`` and job-handle caches are reset per test so a cached resolution from
one test cannot decide another.
"""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, NoReturn, cast

import pytest

from sattlint.application import cancellation as cancellation_module
from sattlint.application.cancellation import (
    AnalysisCancellation,
    keep_child_with_parent,
    process_group_spawn_kwargs,
    terminate_process_tree,
)

# Windows has no SIGKILL; the POSIX tests that use it are skipped there. The
# fallback keeps the module importable and the parametrization collectable.
_SIGKILL: signal.Signals = cast("signal.Signals", getattr(signal, "SIGKILL", signal.SIGTERM))


class _FakeKernelCall:
    """A ctypes-style entry point that records calls and its configured types."""

    def __init__(self, fn: Callable[..., object]) -> None:
        self._fn = fn
        self.argtypes: object = None
        self.restype: object = None
        self.calls: list[tuple[Any, ...]] = []

    def __call__(self, *args: object) -> object:
        self.calls.append(args)
        return self._fn(*args)


class _FakeKernel32:
    """The kernel32 surface the cancellation module configures and calls."""

    def __init__(self, *, job_handle: int = 0x101, configured: bool = True, process_handle: int = 0x201) -> None:
        self.CreateJobObjectW = _FakeKernelCall(lambda *_args: job_handle)
        self.SetInformationJobObject = _FakeKernelCall(lambda *_args: configured)
        self.OpenProcess = _FakeKernelCall(lambda *_args: process_handle)
        self.AssignProcessToJobObject = _FakeKernelCall(lambda *_args: True)
        self.CloseHandle = _FakeKernelCall(lambda *_args: True)


class _FakeTimer:
    """A watchdog that records scheduling instead of firing on a real clock."""

    def __init__(self, interval: float, function: Callable[..., None], args: tuple[object, ...] = ()) -> None:
        self.interval = interval
        self.function = function
        self.args = args
        self.daemon = False
        self.started = False
        self.cancelled = False

    def start(self) -> None:
        self.started = True

    def cancel(self) -> None:
        self.cancelled = True


class _FakeLock:
    """A lock whose acquisition runs a callback, to exercise the double check."""

    def __init__(self, on_enter: Callable[[], None]) -> None:
        self._on_enter = on_enter

    def __enter__(self) -> None:
        self._on_enter()

    def __exit__(self, *_exc: object) -> None:
        return None


class _FakeProcess:
    """A child process stand-in; it records instead of signalling."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.signals: list[int] = []
        self.kill_count = 0
        self.terminate_count = 0
        self.send_signal_error: BaseException | None = None

    def send_signal(self, sig: int) -> None:
        if self.send_signal_error is not None:
            raise self.send_signal_error
        self.signals.append(sig)

    def kill(self) -> None:
        self.kill_count += 1

    def terminate(self) -> None:
        self.terminate_count += 1


class _LibcWithoutPrctl:
    """A libc handle without the ``prctl`` symbol."""


class _AttachRecorder:
    """Records the lifetime and cancellation calls made while attaching."""

    def __init__(self) -> None:
        self.kept: list[object] = []
        self.tracked: list[object] = []
        self.untracked: list[object] = []
        self.terminations: list[tuple[object, bool]] = []


def _as_process(fake: _FakeProcess) -> subprocess.Popen[str]:
    return cast(subprocess.Popen[str], fake)


def _fail(*_args: object, **_kwargs: object) -> NoReturn:
    raise AssertionError("this OS entry point must not be consulted")


def _raise_os_error(*_args: object, **_kwargs: object) -> NoReturn:
    raise OSError("libc unavailable")


def _record_attachment(monkeypatch: pytest.MonkeyPatch) -> _AttachRecorder:
    recorder = _AttachRecorder()
    monkeypatch.setattr(cancellation_module, "keep_child_with_parent", recorder.kept.append)
    monkeypatch.setattr(cancellation_module, "_track_process", recorder.tracked.append)
    monkeypatch.setattr(cancellation_module, "_untrack_process", recorder.untracked.append)
    monkeypatch.setattr(
        cancellation_module,
        "terminate_process_tree",
        lambda process, *, force: recorder.terminations.append((process, force)),
    )
    return recorder


def _install_fake_timer(monkeypatch: pytest.MonkeyPatch) -> list[_FakeTimer]:
    timers: list[_FakeTimer] = []

    def factory(interval: float, function: Callable[..., None], args: tuple[object, ...] = ()) -> _FakeTimer:
        timer = _FakeTimer(interval, function, args)
        timers.append(timer)
        return timer

    monkeypatch.setattr(cancellation_module.threading, "Timer", factory)
    return timers


@pytest.fixture
def prctl_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cancellation_module, "_prctl_resolved", False)
    monkeypatch.setattr(cancellation_module, "_prctl_function", None)


@pytest.fixture
def job_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cancellation_module, "_windows_job_resolved", False)
    monkeypatch.setattr(cancellation_module, "_windows_job_handle", None)


def test_cancelled_starts_clear_and_latches_after_cancel() -> None:
    cancellation = AnalysisCancellation()

    assert cancellation.cancelled is False

    cancellation.cancel()

    assert cancellation.cancelled is True


def test_force_cancel_of_an_attached_child_kills_it_without_a_watchdog(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _record_attachment(monkeypatch)
    timers = _install_fake_timer(monkeypatch)
    process = _FakeProcess(101)
    cancellation = AnalysisCancellation()

    cancellation.attach(_as_process(process))
    cancellation.cancel(force=True)

    assert recorder.kept == [process]
    assert recorder.tracked == [process]
    assert recorder.terminations == [(process, True)]
    assert timers == []
    assert cancellation._watchdog is None


def test_attach_after_a_cancel_kills_the_new_child_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _record_attachment(monkeypatch)
    process = _FakeProcess(202)
    cancellation = AnalysisCancellation()

    cancellation.cancel()
    cancellation.attach(_as_process(process))

    assert recorder.kept == [process]
    assert recorder.tracked == [process]
    assert recorder.terminations == [(process, True)]


def test_graceful_cancel_starts_one_daemon_watchdog(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _record_attachment(monkeypatch)
    timers = _install_fake_timer(monkeypatch)
    process = _FakeProcess(303)
    cancellation = AnalysisCancellation()
    cancellation.attach(_as_process(process))

    cancellation.cancel()
    cancellation.cancel()

    assert recorder.terminations == [(process, False), (process, False)]
    assert len(timers) == 1
    watchdog = timers[0]
    assert watchdog.started is True
    assert watchdog.daemon is True
    assert watchdog.interval == cancellation_module._CANCEL_GRACE_SECONDS
    assert watchdog.args == (process,)
    assert cancellation._watchdog is watchdog


def test_watchdog_escalation_force_kills_the_tree_once(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _record_attachment(monkeypatch)
    timers = _install_fake_timer(monkeypatch)
    process = _FakeProcess(404)
    cancellation = AnalysisCancellation()
    cancellation.attach(_as_process(process))
    cancellation.cancel()

    watchdog = timers[0]
    watchdog.function(*watchdog.args)

    assert recorder.terminations == [(process, False), (process, True)]
    assert cancellation._watchdog is None


def test_detach_releases_the_child_and_cancels_its_watchdog(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _record_attachment(monkeypatch)
    timers = _install_fake_timer(monkeypatch)
    process = _FakeProcess(505)
    cancellation = AnalysisCancellation()
    cancellation.attach(_as_process(process))
    cancellation.cancel()

    cancellation.detach(_as_process(process))

    assert cancellation._attached_process() is None
    assert cancellation._watchdog is None
    assert recorder.untracked == [process]
    assert timers[0].cancelled is True


def test_detach_of_another_child_keeps_the_attached_one(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _record_attachment(monkeypatch)
    process = _FakeProcess(606)
    other = _FakeProcess(607)
    cancellation = AnalysisCancellation()
    cancellation.attach(_as_process(process))

    cancellation.detach(_as_process(other))

    assert cancellation._attached_process() is _as_process(process)
    assert recorder.untracked == [other]
    assert cancellation._watchdog is None


def test_windows_spawn_options_use_a_new_process_group(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, raising=False)
    monkeypatch.setattr(cancellation_module, "_parent_death_preexec", _fail)

    assert process_group_spawn_kwargs() == {"creationflags": 0x200}


def test_posix_spawn_options_add_the_parent_death_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "name", "posix")

    def hook() -> None:
        return None

    monkeypatch.setattr(cancellation_module, "_parent_death_preexec", lambda: hook)

    assert process_group_spawn_kwargs() == {"start_new_session": True, "preexec_fn": hook}


def test_windows_child_is_assigned_to_the_kill_on_close_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "name", "nt")
    kernel32 = _FakeKernel32(process_handle=0x201)
    asked: list[object] = []
    monkeypatch.setattr(cancellation_module, "_kernel32", lambda: kernel32)
    monkeypatch.setattr(cancellation_module, "_kill_on_parent_exit_job", lambda kernel: asked.append(kernel) or 0x123)
    process = _FakeProcess(4321)

    keep_child_with_parent(_as_process(process))

    assert asked == [kernel32]
    assert kernel32.OpenProcess.calls == [
        (cancellation_module._PROCESS_SET_QUOTA | cancellation_module._PROCESS_TERMINATE, False, 4321)
    ]
    assert kernel32.OpenProcess.restype is ctypes.c_void_p
    assert kernel32.OpenProcess.argtypes == [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    assert len(kernel32.AssignProcessToJobObject.calls) == 1
    job, member = kernel32.AssignProcessToJobObject.calls[0]
    assert job.value == 0x123
    assert member.value == 0x201
    assert len(kernel32.CloseHandle.calls) == 1
    assert kernel32.CloseHandle.calls[0][0].value == 0x201


@pytest.mark.parametrize("kernel_available", [True, False], ids=["no-job", "no-kernel"])
def test_windows_child_is_left_alone_without_a_kernel_or_job(
    monkeypatch: pytest.MonkeyPatch,
    kernel_available: bool,
) -> None:
    monkeypatch.setattr(os, "name", "nt")
    kernel32 = _FakeKernel32()
    asked: list[object] = []
    monkeypatch.setattr(cancellation_module, "_kernel32", lambda: kernel32 if kernel_available else None)
    monkeypatch.setattr(cancellation_module, "_kill_on_parent_exit_job", lambda kernel: asked.append(kernel))

    keep_child_with_parent(_as_process(_FakeProcess(7)))

    assert asked == [kernel32 if kernel_available else None]
    assert kernel32.OpenProcess.calls == []
    assert kernel32.AssignProcessToJobObject.calls == []


def test_windows_child_without_an_open_process_handle_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "name", "nt")
    kernel32 = _FakeKernel32(process_handle=0)
    monkeypatch.setattr(cancellation_module, "_kernel32", lambda: kernel32)
    monkeypatch.setattr(cancellation_module, "_kill_on_parent_exit_job", lambda _kernel: 0x123)

    keep_child_with_parent(_as_process(_FakeProcess(8)))

    assert kernel32.OpenProcess.calls
    assert kernel32.AssignProcessToJobObject.calls == []
    assert kernel32.CloseHandle.calls == []


def test_posix_child_is_not_touched_by_the_windows_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "name", "posix")
    looked_up: list[str] = []

    def _record_kernel32() -> object:
        looked_up.append("kernel32")
        raise AssertionError("the POSIX binding must not load kernel32")

    monkeypatch.setattr(cancellation_module, "_kernel32", _record_kernel32)

    keep_child_with_parent(_as_process(_FakeProcess(9)))

    assert looked_up == []


def test_prctl_is_resolved_once_and_reused(monkeypatch: pytest.MonkeyPatch, prctl_state: None) -> None:
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(sys, "platform", "linux")
    prctl = _FakeKernelCall(lambda *_args: 0)
    loads: list[tuple[tuple[object, ...], dict[str, object]]] = []

    def load_library(*args: object, **kwargs: object) -> object:
        loads.append((args, kwargs))
        return SimpleNamespace(prctl=prctl)

    monkeypatch.setattr(ctypes, "CDLL", load_library)

    assert cancellation_module._prctl_fn() is prctl
    assert loads == [((None,), {"use_errno": True})]
    assert prctl.argtypes == [
        ctypes.c_int,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.c_ulong,
    ]
    assert prctl.restype is ctypes.c_int

    monkeypatch.setattr(os, "name", "nt")

    assert cancellation_module._prctl_fn() is prctl
    assert len(loads) == 1


@pytest.mark.parametrize(
    ("os_name", "platform"),
    [("nt", "linux"), ("posix", "darwin")],
    ids=["windows", "non-linux-posix"],
)
def test_prctl_resolution_is_skipped_outside_linux(
    monkeypatch: pytest.MonkeyPatch,
    prctl_state: None,
    os_name: str,
    platform: str,
) -> None:
    monkeypatch.setattr(os, "name", os_name)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(ctypes, "CDLL", _fail)

    assert cancellation_module._prctl_fn() is None
    assert cancellation_module._prctl_resolved is True
    assert cancellation_module._prctl_function is None


@pytest.mark.parametrize(
    "loader",
    [_raise_os_error, lambda *_args, **_kwargs: _LibcWithoutPrctl()],
    ids=["cdll-oserror", "missing-prctl"],
)
def test_prctl_failures_are_cached_as_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    prctl_state: None,
    loader: Callable[..., object],
) -> None:
    monkeypatch.setattr(os, "name", "posix")
    monkeypatch.setattr(sys, "platform", "linux")
    loads: list[tuple[object, ...]] = []

    def load(*args: object, **kwargs: object) -> object:
        loads.append(args)
        return loader(*args, **kwargs)

    monkeypatch.setattr(ctypes, "CDLL", load)

    assert cancellation_module._prctl_fn() is None
    assert cancellation_module._prctl_function is None
    assert cancellation_module._prctl_resolved is True
    assert cancellation_module._prctl_fn() is None
    assert len(loads) == 1


def test_parent_death_hook_arms_the_child_with_this_process_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cancellation_module, "_prctl_fn", lambda: object())
    installed: list[int] = []
    monkeypatch.setattr(cancellation_module, "_install_parent_death_signal", installed.append)

    hook = cancellation_module._parent_death_preexec()

    assert hook is not None
    hook()
    assert installed == [os.getpid()]


def test_parent_death_signal_is_installed_with_the_kill_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":
        pytest.skip("the parent-death signal is POSIX-only")
    prctl = _FakeKernelCall(lambda *_args: 0)
    monkeypatch.setattr(cancellation_module, "_prctl_fn", lambda: prctl)
    monkeypatch.setattr(os, "getppid", lambda: 4321)
    exits: list[int] = []
    monkeypatch.setattr(os, "_exit", exits.append)

    cancellation_module._install_parent_death_signal(4321)

    assert prctl.calls == [(cancellation_module._PR_SET_PDEATHSIG, _SIGKILL, 0, 0, 0)]
    assert exits == []


def test_parent_death_signal_exits_when_the_parent_already_died(monkeypatch: pytest.MonkeyPatch) -> None:
    prctl = _FakeKernelCall(lambda *_args: 0)
    monkeypatch.setattr(cancellation_module, "_prctl_fn", lambda: prctl)
    monkeypatch.setattr(os, "getppid", lambda: 9999)
    exits: list[int] = []
    monkeypatch.setattr(os, "_exit", exits.append)

    cancellation_module._install_parent_death_signal(4321)

    assert exits == [cancellation_module._ORPHANED_CHILD_EXIT_STATUS]


@pytest.mark.parametrize("case", ["no-prctl", "no-kill-signal"])
def test_parent_death_signal_skips_the_kernel_call_when_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    if os.name == "nt":
        pytest.skip("the parent-death signal is POSIX-only")
    prctl = _FakeKernelCall(_fail)
    monkeypatch.setattr(cancellation_module, "_prctl_fn", lambda: None if case == "no-prctl" else prctl)
    if case == "no-kill-signal":
        monkeypatch.setattr(signal, "SIGKILL", None)
    monkeypatch.setattr(os, "getppid", lambda: 4321)
    exits: list[int] = []
    monkeypatch.setattr(os, "_exit", exits.append)

    cancellation_module._install_parent_death_signal(4321)

    assert prctl.calls == []
    assert exits == []


@pytest.mark.parametrize("error", [OSError("no prctl"), ValueError("bad signal")])
def test_parent_death_signal_returns_when_the_kernel_call_fails(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    if os.name == "nt":
        pytest.skip("the parent-death signal is POSIX-only")

    def failing(*_args: object) -> None:
        raise error

    monkeypatch.setattr(cancellation_module, "_prctl_fn", lambda: failing)
    monkeypatch.setattr(os, "getppid", lambda: 2)
    exits: list[int] = []
    monkeypatch.setattr(os, "_exit", exits.append)

    cancellation_module._install_parent_death_signal(1)

    assert exits == []


def test_windows_kernel_handle_comes_from_the_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    kernel32 = object()
    loads: list[tuple[str, bool]] = []

    def load(name: str, *, use_last_error: bool) -> object:
        loads.append((name, use_last_error))
        return kernel32

    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)

    assert cancellation_module._kernel32() is kernel32
    assert loads == [("kernel32", True)]


def test_kernel_handle_is_absent_without_a_windows_loader(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ctypes, "WinDLL", None, raising=False)

    assert cancellation_module._kernel32() is None


def test_kernel_handle_is_absent_when_the_loader_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def load(*_args: object, **_kwargs: object) -> object:
        raise OSError("no kernel32")

    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)

    assert cancellation_module._kernel32() is None


def test_job_handle_is_created_once_and_reused(monkeypatch: pytest.MonkeyPatch, job_state: None) -> None:
    kernel32 = _FakeKernel32()
    created: list[object] = []
    monkeypatch.setattr(cancellation_module, "_create_kill_on_close_job", lambda kernel: created.append(kernel) or 0x55)

    assert cancellation_module._kill_on_parent_exit_job(kernel32) == 0x55
    assert created == [kernel32]
    assert cancellation_module._windows_job_handle == 0x55
    assert cancellation_module._windows_job_resolved is True

    assert cancellation_module._kill_on_parent_exit_job(_FakeKernel32()) == 0x55
    assert created == [kernel32]


def test_job_creation_without_a_kernel_is_cached_as_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    job_state: None,
) -> None:
    monkeypatch.setattr(cancellation_module, "_create_kill_on_close_job", _fail)

    assert cancellation_module._kill_on_parent_exit_job(None) is None
    assert cancellation_module._windows_job_resolved is True
    assert cancellation_module._windows_job_handle is None

    assert cancellation_module._kill_on_parent_exit_job(_FakeKernel32()) is None


def test_job_creation_rechecks_the_cache_inside_the_lock(
    monkeypatch: pytest.MonkeyPatch,
    job_state: None,
) -> None:
    def claim() -> None:
        cancellation_module._windows_job_resolved = True
        cancellation_module._windows_job_handle = 7

    monkeypatch.setattr(cancellation_module, "_windows_job_lock", _FakeLock(claim))
    monkeypatch.setattr(cancellation_module, "_create_kill_on_close_job", _fail)

    assert cancellation_module._kill_on_parent_exit_job(_FakeKernel32()) == 7


def test_job_creation_configures_kill_on_close() -> None:
    kernel32 = _FakeKernel32(job_handle=0x101, configured=True)

    assert cancellation_module._create_kill_on_close_job(kernel32) == 0x101
    assert kernel32.CreateJobObjectW.calls == [(None, None)]
    assert kernel32.CreateJobObjectW.restype is ctypes.c_void_p
    assert kernel32.CreateJobObjectW.argtypes == [ctypes.c_void_p, ctypes.c_wchar_p]
    assert len(kernel32.SetInformationJobObject.calls) == 1
    job, info_class, limits_ref, limits_size = kernel32.SetInformationJobObject.calls[0]
    assert job.value == 0x101
    assert info_class == cancellation_module._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION
    limits = limits_ref._obj
    assert limits_size == ctypes.sizeof(limits)
    assert limits.BasicLimitInformation.LimitFlags == cancellation_module._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    assert kernel32.CloseHandle.calls == []


def test_job_creation_returns_none_without_a_handle() -> None:
    kernel32 = _FakeKernel32(job_handle=0)

    assert cancellation_module._create_kill_on_close_job(kernel32) is None
    assert kernel32.CreateJobObjectW.calls == [(None, None)]
    assert kernel32.SetInformationJobObject.calls == []


def test_job_creation_closes_the_handle_when_limits_are_rejected() -> None:
    kernel32 = _FakeKernel32(job_handle=0x102, configured=False)

    assert cancellation_module._create_kill_on_close_job(kernel32) is None
    assert len(kernel32.CloseHandle.calls) == 1
    assert kernel32.CloseHandle.calls[0][0].value == 0x102


@pytest.mark.parametrize("force", [True, False], ids=["force", "graceful"])
def test_windows_tree_termination_delegates_with_the_force_flag(
    monkeypatch: pytest.MonkeyPatch,
    force: bool,
) -> None:
    monkeypatch.setattr(os, "name", "nt")
    delegated: list[tuple[object, bool]] = []
    monkeypatch.setattr(
        cancellation_module,
        "_terminate_windows_tree",
        lambda process, *, force: delegated.append((process, force)),
    )
    monkeypatch.setattr(os, "killpg", _fail, raising=False)
    process = _FakeProcess(11)

    terminate_process_tree(_as_process(process), force=force)

    assert delegated == [(process, force)]


def test_posix_force_termination_kills_the_process_group(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":
        pytest.skip("the process-group branch is POSIX-only")
    monkeypatch.setattr(os, "name", "posix")
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: signals.append((pid, sig)))

    terminate_process_tree(_as_process(_FakeProcess(12)), force=True)

    assert signals == [(12, _SIGKILL)]


def test_posix_graceful_termination_interrupts_the_process_group(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.name == "nt":
        pytest.skip("the process-group branch is POSIX-only")
    monkeypatch.setattr(os, "name", "posix")
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: signals.append((pid, sig)))

    terminate_process_tree(_as_process(_FakeProcess(13)), force=False)

    assert signals == [(13, signal.SIGINT)]


@pytest.mark.parametrize(("force", "expected"), [(True, _SIGKILL), (False, signal.SIGINT)])
def test_posix_termination_falls_back_to_the_child_when_the_group_is_gone(
    monkeypatch: pytest.MonkeyPatch,
    force: bool,
    expected: signal.Signals,
) -> None:
    if os.name == "nt":
        pytest.skip("the process-group branch is POSIX-only")
    monkeypatch.setattr(os, "name", "posix")

    def no_group(_pid: int, _sig: int) -> None:
        raise ProcessLookupError("no process group")

    monkeypatch.setattr(os, "killpg", no_group)
    fallback: list[tuple[object, int]] = []
    monkeypatch.setattr(
        cancellation_module,
        "_send_signal",
        lambda process, sig: fallback.append((process, sig)),
    )
    process = _FakeProcess(14)

    terminate_process_tree(_as_process(process), force=force)

    assert fallback == [(process, expected)]


def test_send_signal_reaches_the_child() -> None:
    process = _FakeProcess(15)

    cancellation_module._send_signal(_as_process(process), signal.SIGTERM)

    assert process.signals == [signal.SIGTERM]


@pytest.mark.parametrize("error", [OSError("gone"), ValueError("bad signal")])
def test_send_signal_ignores_a_child_that_cannot_take_the_signal(error: Exception) -> None:
    process = _FakeProcess(16)
    process.send_signal_error = error

    cancellation_module._send_signal(_as_process(process), signal.SIGTERM)

    assert process.signals == []


@pytest.mark.parametrize(
    ("force", "command"),
    [
        (True, ["taskkill", "/F", "/T", "/PID", "17"]),
        (False, ["taskkill", "/T", "/PID", "17"]),
    ],
)
def test_windows_tree_termination_builds_the_taskkill_command(
    monkeypatch: pytest.MonkeyPatch,
    force: bool,
    command: list[str],
) -> None:
    runs: list[tuple[list[str], dict[str, object]]] = []

    def run(args: list[str], **kwargs: object) -> None:
        runs.append((args, kwargs))

    monkeypatch.setattr(subprocess, "run", run)
    process = _FakeProcess(17)

    cancellation_module._terminate_windows_tree(_as_process(process), force=force)

    assert runs == [(command, {"check": False, "capture_output": True})]
    assert process.kill_count == 0
    assert process.terminate_count == 0


@pytest.mark.parametrize(("force", "kills", "terminates"), [(True, 1, 0), (False, 0, 1)])
def test_windows_tree_termination_falls_back_when_taskkill_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    force: bool,
    kills: int,
    terminates: int,
) -> None:
    def run(*_args: object, **_kwargs: object) -> None:
        raise OSError("taskkill missing")

    monkeypatch.setattr(subprocess, "run", run)
    process = _FakeProcess(18)

    cancellation_module._terminate_windows_tree(_as_process(process), force=force)

    assert (process.kill_count, process.terminate_count) == (kills, terminates)


def test_tracking_registers_and_removes_a_child_by_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    registry: dict[int, subprocess.Popen[str]] = {}
    monkeypatch.setattr(cancellation_module, "_live_processes", registry)
    process = _FakeProcess(19)

    cancellation_module._track_process(_as_process(process))

    assert registry == {19: _as_process(process)}

    cancellation_module._untrack_process(_as_process(process))

    assert registry == {}

    cancellation_module._untrack_process(_as_process(process))

    assert registry == {}


def test_atexit_hook_force_stops_every_tracked_child(monkeypatch: pytest.MonkeyPatch) -> None:
    first = _FakeProcess(20)
    second = _FakeProcess(21)
    registry = {20: _as_process(first), 21: _as_process(second)}
    monkeypatch.setattr(cancellation_module, "_live_processes", registry)
    stops: list[tuple[object, bool]] = []
    monkeypatch.setattr(
        cancellation_module,
        "terminate_process_tree",
        lambda process, *, force: stops.append((process, force)),
    )

    cancellation_module._stop_tracked_processes()

    assert stops == [(first, True), (second, True)]
    assert registry == {}

"""Cancel an analysis that runs in a child process.

The interactive shell runs an analysis in a short-lived child process. Stopping
the run means stopping the whole process tree: signalling only the child leaves
any descendant it started running and keeps the child's stderr pipe open, which
would block the parent's output reader.

``AnalysisCancellation`` is the thread-safe switch the UI flips. It signals the
process group and returns immediately; a daemon watchdog escalates to a kill if
the tree does not stop within the grace period.

The same child must not outlive a parent that never got to cancel it. A crash,
an OOM kill, or any other ``SIGKILL`` skips ``atexit``, and the child's own
session means the terminal sends it no hangup either. The spawn options
therefore bind the child's lifetime to this process: Linux arms the kernel's
parent-death signal in the child, Windows joins the child to a job object that
kills its members when the parent's handle closes.
"""

from __future__ import annotations

import atexit
import ctypes
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from typing import Any, Final, TypedDict

__all__ = [
    "AnalysisCancellation",
    "keep_child_with_parent",
    "process_group_spawn_kwargs",
    "terminate_process_tree",
]

#: How long a graceful cancel may take before the watchdog kills the tree.
_CANCEL_GRACE_SECONDS: Final = 1.0

#: ``prctl`` option that has the kernel signal this process when its parent dies.
_PR_SET_PDEATHSIG: Final = 1

#: Exit status for a child that finds it was orphaned before it could arm the
#: parent-death signal. Nobody waits for that status; the parent is already gone.
_ORPHANED_CHILD_EXIT_STATUS: Final = 1

#: Windows job limits: the job kills every member when its last handle closes.
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: Final = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION: Final = 9
_PROCESS_SET_QUOTA: Final = 0x0100
_PROCESS_TERMINATE: Final = 0x0001

#: Every child process the app has launched and not yet reaped. The atexit hook
#: guarantees that quitting cannot leave an analysis running after the shell.
_live_processes: dict[int, subprocess.Popen[str]] = {}
_live_lock = threading.Lock()

_prctl_function: Any | None = None
_prctl_resolved = False

_windows_job_handle: int | None = None
_windows_job_resolved = False
_windows_job_lock = threading.Lock()


class _SpawnKwargs(TypedDict, total=False):
    start_new_session: bool
    creationflags: int
    preexec_fn: Callable[[], None]


class AnalysisCancellation:
    """A thread-safe cancel switch for an analysis running in a child process."""

    def __init__(self) -> None:
        self._cancelled = threading.Event()
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._watchdog: threading.Timer | None = None

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    def cancel(self, *, force: bool = False) -> None:
        """Request cancellation without waiting for the child to exit.

        A graceful cancel sends ``SIGINT`` and lets the child report the run as
        cancelled. ``force=True`` kills the tree immediately; quitting uses it
        because nothing in flight is worth waiting for.
        """
        self._cancelled.set()
        process = self._attached_process()
        if process is None:
            return
        if force:
            terminate_process_tree(process, force=True)
            return
        terminate_process_tree(process, force=False)
        self._start_watchdog(process)

    def attach(self, process: subprocess.Popen[str]) -> None:
        """Track the child and kill it at once if cancellation came first.

        Attachment also binds the child's lifetime to this process, so the
        child cannot outlive a parent that dies without cancelling.
        """
        with self._lock:
            self._process = process
            cancelled = self._cancelled.is_set()
        keep_child_with_parent(process)
        _track_process(process)
        if cancelled:
            terminate_process_tree(process, force=True)

    def detach(self, process: subprocess.Popen[str]) -> None:
        """Stop tracking a child that finished, or whose reader is closing."""
        with self._lock:
            if self._process is process:
                self._process = None
            watchdog = self._watchdog
            self._watchdog = None
        _untrack_process(process)
        if watchdog is not None:
            watchdog.cancel()

    def _attached_process(self) -> subprocess.Popen[str] | None:
        with self._lock:
            return self._process

    def _start_watchdog(self, process: subprocess.Popen[str]) -> None:
        with self._lock:
            if self._watchdog is not None:
                return
            watchdog = threading.Timer(_CANCEL_GRACE_SECONDS, self._escalate, args=(process,))
            watchdog.daemon = True
            self._watchdog = watchdog
        watchdog.start()

    def _escalate(self, process: subprocess.Popen[str]) -> None:
        with self._lock:
            self._watchdog = None
        # The direct child may already be dead while a process it started is
        # still alive in its group; signal the group, not the pid status.
        terminate_process_tree(process, force=True)


def process_group_spawn_kwargs() -> _SpawnKwargs:
    """``Popen`` options that put the child in its own process group.

    The group is what cancellation signals. On Linux the options also arm the
    parent-death signal in the child; the arming callable is built here, in the
    parent, so the forked child only makes the kernel call and never loads a
    library or imports a module. Windows has no ``preexec_fn``; its job object
    is attached after the spawn by :func:`keep_child_with_parent`.
    """
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    kwargs: _SpawnKwargs = {"start_new_session": True}
    install_parent_death_signal = _parent_death_preexec()
    if install_parent_death_signal is not None:
        kwargs["preexec_fn"] = install_parent_death_signal
    return kwargs


def keep_child_with_parent(process: subprocess.Popen[str]) -> None:
    """Bind a spawned child to this process's lifetime on Windows.

    Linux children armed themselves before ``exec``, so this is a no-op there.
    On Windows a job object whose members die when the last handle closes is
    the only kernel mechanism: this process owns the handle, and the kernel
    closes it however the process dies. A host that already placed this
    process in a job without nested-job support refuses the assignment; the
    safety net is then unavailable, and that must not break the run.
    """
    if os.name != "nt":
        return
    kernel32 = _kernel32()
    job_handle = _kill_on_parent_exit_job(kernel32)
    if kernel32 is None or job_handle is None:
        return
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    process_handle = kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, process.pid)
    if not process_handle:
        return
    try:
        kernel32.AssignProcessToJobObject(ctypes.c_void_p(job_handle), ctypes.c_void_p(process_handle))
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(process_handle))


def _prctl_fn() -> Any | None:
    """Resolve ``prctl`` once, in the parent, before any child is forked."""
    global _prctl_function, _prctl_resolved
    if _prctl_resolved:
        return _prctl_function
    _prctl_resolved = True
    if os.name != "posix" or not sys.platform.startswith("linux"):
        return None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        prctl = libc.prctl
    except (OSError, AttributeError):
        return None
    prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    prctl.restype = ctypes.c_int
    _prctl_function = prctl
    return prctl


def _parent_death_preexec() -> Callable[[], None] | None:
    """The child-side arming callable, or ``None`` where the kernel lacks it."""
    if _prctl_fn() is None:
        return None
    expected_parent_pid = os.getpid()

    def install() -> None:
        _install_parent_death_signal(expected_parent_pid)

    return install


def _install_parent_death_signal(expected_parent_pid: int) -> None:
    """Ask the kernel to kill this process when its parent dies.

    Runs between ``fork`` and ``exec``, so it stays to a kernel call and two
    syscalls. The parent can die in that window, before the option is set; the
    second ``getppid`` catches that instead of leaving an orphan behind.

    On Linux the parent-death signal follows the thread that forked, not the
    whole process. The analysis path spawns and reads the child on one thread,
    which lives until the child is reaped, so the signal fires only when the
    process really is gone. A caller that spawns on one thread and reads on
    another would end the child when the spawning thread finishes.
    """
    prctl = _prctl_fn()
    kill_signal = getattr(signal, "SIGKILL", None)
    if prctl is not None and kill_signal is not None:
        try:
            prctl(_PR_SET_PDEATHSIG, kill_signal, 0, 0, 0)
        except (OSError, ValueError):
            return
    if os.getppid() != expected_parent_pid:
        os._exit(_ORPHANED_CHILD_EXIT_STATUS)


def _kernel32() -> Any | None:
    """The Windows kernel API handle, or ``None`` outside Windows."""
    win_dll = getattr(ctypes, "WinDLL", None)
    if win_dll is None:
        return None
    try:
        return win_dll("kernel32", use_last_error=True)
    except OSError:
        return None


def _kill_on_parent_exit_job(kernel32: Any | None) -> int | None:
    """Create once, and keep open, the job whose close kills its members."""
    global _windows_job_handle, _windows_job_resolved
    if _windows_job_resolved:
        return _windows_job_handle
    with _windows_job_lock:
        if _windows_job_resolved:
            return _windows_job_handle
        _windows_job_resolved = True
        if kernel32 is None:
            return None
        _windows_job_handle = _create_kill_on_close_job(kernel32)
        return _windows_job_handle


def _create_kill_on_close_job(kernel32: Any) -> int | None:
    """A job object that kills every member when its last handle closes."""
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        return None
    limits = _JobExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    configured = kernel32.SetInformationJobObject(
        ctypes.c_void_p(handle),
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(limits),
        ctypes.sizeof(limits),
    )
    if not configured:
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return None
    return int(handle)


class _JobBasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JobIoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JobExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimits),
        ("IoInfo", _JobIoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def terminate_process_tree(process: subprocess.Popen[str], *, force: bool) -> None:
    """Signal the child and every process it started.

    The signal goes to the process group even when the direct child has already
    exited: a descendant may still be running in that group and may still hold
    the parent's stderr pipe open.
    """
    if os.name == "nt":
        _terminate_windows_tree(process, force=force)
        return
    # ``start_new_session`` made the child the leader of its own session, so its
    # pid is also the process-group id shared by its descendants.
    if force:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            _send_signal(process, signal.SIGKILL)
        return
    try:
        os.killpg(process.pid, signal.SIGINT)
    except OSError:
        _send_signal(process, signal.SIGINT)


def _send_signal(process: subprocess.Popen[str], sig: int) -> None:
    try:
        process.send_signal(sig)
    except (OSError, ValueError):
        return


def _terminate_windows_tree(process: subprocess.Popen[str], *, force: bool) -> None:
    command = ["taskkill", "/T", "/PID", str(process.pid)]
    if force:
        command.insert(1, "/F")
    try:
        subprocess.run(command, check=False, capture_output=True)
    except OSError:
        if force:
            process.kill()
        else:
            process.terminate()


def _track_process(process: subprocess.Popen[str]) -> None:
    with _live_lock:
        _live_processes[process.pid] = process


def _untrack_process(process: subprocess.Popen[str]) -> None:
    with _live_lock:
        _live_processes.pop(process.pid, None)


@atexit.register
def _stop_tracked_processes() -> None:
    with _live_lock:
        processes = tuple(_live_processes.values())
        _live_processes.clear()
    # Signal every tracked group even when the direct child is already gone:
    # a surviving descendant is the case this safety net exists for.
    for process in processes:
        terminate_process_tree(process, force=True)

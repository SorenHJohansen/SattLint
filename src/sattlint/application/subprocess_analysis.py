"""Run an analysis in a short-lived child process.

The project graphs and analyzer indexes of a large SattLine project are much
larger than the findings they produce, and CPython keeps the freed arenas
resident after a run. The interactive app is long-lived, so an in-process run
leaves it holding hundreds of megabytes it no longer uses. A child process
returns all of that memory to the OS when it exits, while the saved run record
gives the app the same result it would have produced in-process.

The child never imports from the directory it runs in. It is started with
``-P`` (and ``PYTHONSAFEPATH=1`` in its environment), so the working directory
stays off ``sys.path``. A SattLine project may sit next to a file named like the
package, and importing that file would run project code inside the analysis
process.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from ..cache.decoding import as_json_array, as_json_object, as_object_dict, as_sequence
from ..config.string_capacities import StringCapacitiesDict, standard_string_capacities_dict
from ..config.types import ConfigDict
from ..core.progress import ProgressCallback, parse_progress_line
from ..project.io import save_project
from ..project.support import LoadFailureKind
from ..project.types import DEFAULT_PROJECT_DICT, ProjectDict
from ..types import JsonValue
from .cancellation import (
    AnalysisCancellation,
    process_group_spawn_kwargs,
    terminate_process_tree,
)
from .checks_results import ChecksRunResult, TargetLoadFailure

ANALYZE_MODULE = "sattlint"
_RUN_ID_RECORD_TYPE = "envelope"


def _ignore_output(_message: str) -> None:
    return None


def _absolute_path(value: object) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return str(Path(text).expanduser().resolve())


def _string_list(value: object) -> list[str]:
    if not as_sequence(value):
        return []
    return [str(item) for item in value if str(item).strip()]


def _string_capacities(cfg: ConfigDict) -> StringCapacitiesDict:
    """The configured capacity table, with the standard values as its base."""
    standard = standard_string_capacities_dict()
    overrides: dict[str, int] = {
        name: value
        for name, value in cfg.get("string_capacities").items()
        if isinstance(value, int) and not isinstance(value, bool) and value > 0
    }
    return {
        "identstring": overrides.get("identstring", standard["identstring"]),
        "tagstring": overrides.get("tagstring", standard["tagstring"]),
        "string": overrides.get("string", standard["string"]),
        "linestring": overrides.get("linestring", standard["linestring"]),
        "maxstring": overrides.get("maxstring", standard["maxstring"]),
    }


def _json_value(key: str, value: object) -> JsonValue:
    """Decode a config value, rejecting what a project document cannot hold."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if as_sequence(value):
        return [_json_value(key, item) for item in value]
    if as_object_dict(value):
        return {str(item_key): _json_value(str(item_key), item) for item_key, item in value.items()}
    raise ValueError(f"Analysis setting {key!r} is not a JSON value; dates and times are not supported.")


def _project_data_from_config(cfg: ConfigDict, selected_keys: Sequence[str]) -> ProjectDict:
    """Build a standalone project file for a child run from an in-memory config."""
    data: ProjectDict = deepcopy(DEFAULT_PROJECT_DICT)
    data["analyzed_programs_and_libraries"] = _string_list(cfg.get("analyzed_programs_and_libraries"))
    data["analyzers"] = [str(key) for key in selected_keys]
    data["mode"] = cfg.get("mode") or "official"
    data["program_dir"] = _absolute_path(cfg.get("program_dir"))
    data["ABB_lib_dir"] = _absolute_path(cfg.get("ABB_lib_dir"))
    data["icf_dir"] = _absolute_path(cfg.get("icf_dir"))
    data["other_lib_dirs"] = [_absolute_path(value) for value in _string_list(cfg.get("other_lib_dirs"))]
    data["string_capacities"] = _string_capacities(cfg)
    data["analysis"] = {str(key): _json_value(str(key), value) for key, value in cfg["analysis"].items()}
    return data


def _analyze_command(
    *,
    project_path: Path,
    output_path: Path,
    selected_keys: Sequence[str],
    run_id_path: Path | None = None,
) -> list[str]:
    command = [
        sys.executable,
        # Keep the working directory off the child's ``sys.path``. The child may
        # run inside the analyzed project, where a project file named like the
        # package would otherwise shadow the real one. ``-I`` would also drop
        # PYTHONPATH and user site-packages, which the child may need.
        "-P",
        "-m",
        ANALYZE_MODULE,
        "analyze",
        "--project",
        str(project_path),
        "--format",
        "ndjson",
        "--output",
        str(output_path),
        "--fail-on",
        "none",
        "--progress",
        "--diagnostics",
        "summary",
        "--internal-result-only",
    ]
    if run_id_path is not None:
        command.extend(("--run-id-file", str(run_id_path)))
    for key in selected_keys:
        command.extend(("--analyzer", str(key)))
    return command


def _prewarm_command(*, project_path: Path) -> list[str]:
    return [
        sys.executable,
        "-P",
        "-m",
        ANALYZE_MODULE,
        "prewarm",
        "--project",
        str(project_path),
        "--quiet",
    ]


def _json_payload(text: str) -> JsonValue:
    """Decode one JSON document, or ``None`` when the text is not JSON."""
    try:
        payload: JsonValue = json.loads(text)
    except json.JSONDecodeError:
        return None
    return payload


def _read_run_id(output_path: Path) -> str | None:
    """Read the run id from the ndjson envelope, ignoring the finding records."""
    try:
        with output_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                text = line.strip()
                if not text:
                    continue
                envelope = _run_envelope(_json_payload(text))
                if envelope is None or envelope["record_type"] != _RUN_ID_RECORD_TYPE:
                    return None
                run_id = envelope["run_id"]
                return None if run_id is None else run_id.strip()
    except OSError:
        return None
    return None


def _read_run_id_file(path: Path | None) -> str | None:
    """Read the run id the child published after it stored the run."""
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


_FAILURE_KINDS: tuple[LoadFailureKind, ...] = ("load", "read", "parse")


def _failure_kind(value: JsonValue) -> LoadFailureKind:
    if isinstance(value, str) and value in _FAILURE_KINDS:
        return value
    return "load"


def _optional_int(value: JsonValue) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _optional_str(value: JsonValue) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _target_failure_from_record(record: JsonValue) -> TargetLoadFailure | None:
    if not as_json_object(record):
        return None
    target = record.get("target")
    message = record.get("message")
    if not isinstance(target, str) or not target.strip() or not isinstance(message, str):
        return None
    return TargetLoadFailure(
        target_name=target,
        message=message,
        kind=_failure_kind(record.get("kind")),
        path=_optional_str(record.get("path")),
        line=_optional_int(record.get("line")),
        column=_optional_int(record.get("column")),
    )


class _RunEnvelope(TypedDict):
    """The decoded per-run envelope the child writes before its findings."""

    record_type: str
    run_id: str | None
    failures: tuple[TargetLoadFailure, ...]
    failed_targets: int | None


def _run_envelope(value: JsonValue) -> _RunEnvelope | None:
    if not as_json_object(value):
        return None
    record_type = value.get("record_type")
    if not isinstance(record_type, str):
        return None
    raw_failures = value.get("failures")
    failures = (
        tuple(failure for record in raw_failures if (failure := _target_failure_from_record(record)) is not None)
        if as_json_array(raw_failures)
        else ()
    )
    return {
        "record_type": record_type,
        "run_id": _optional_str(value.get("run_id")),
        "failures": failures,
        "failed_targets": _optional_int(value.get("failed_targets")),
    }


class _ErrorEnvelope(TypedDict):
    """The decoded error envelope a failed child writes to stderr."""

    command: str
    details: dict[str, str]


def _error_envelope(value: JsonValue) -> _ErrorEnvelope | None:
    if not as_json_object(value):
        return None
    command = value.get("command")
    error = value.get("error")
    if not isinstance(command, str) or not as_json_object(error):
        return None
    raw_details = error.get("details")
    if not as_json_object(raw_details):
        return None
    return {
        "command": command,
        "details": {str(name): message for name, message in raw_details.items() if isinstance(message, str)},
    }


@dataclass(frozen=True, slots=True)
class _PartialChildFailures:
    """The per-target failures a partial child run wrote, plus the true count."""

    failures: tuple[TargetLoadFailure, ...]
    failed_targets: int


def _read_stderr_failures(lines: Sequence[str]) -> tuple[TargetLoadFailure, ...] | None:
    """Read per-target failures from a child error envelope on stderr."""
    text = "\n".join(lines)
    start = text.rfind("\n{")
    candidate = text[start + 1 :] if start >= 0 else text if text.startswith("{") else ""
    if not candidate.strip():
        return None
    envelope = _error_envelope(_json_payload(candidate))
    if envelope is None or envelope["command"] != "error":
        return None
    failures = tuple(
        TargetLoadFailure(target_name=name, message=message) for name, message in envelope["details"].items()
    )
    return failures or None


def _read_partial_failures(output_path: Path) -> _PartialChildFailures | None:
    """Read the per-target failures a partial child run wrote.

    A partial run writes its NDJSON envelope first and exits 2. An error
    envelope goes to stderr and the output file is absent or empty, so anything
    that is not a readable envelope with a non-empty failures list is not a
    partial result.
    """
    try:
        with output_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                text = line.strip()
                if not text:
                    continue
                envelope = _run_envelope(_json_payload(text))
                if envelope is None or envelope["record_type"] != _RUN_ID_RECORD_TYPE:
                    return None
                failures = envelope["failures"]
                if not failures:
                    return None
                failed_targets = envelope["failed_targets"]
                return _PartialChildFailures(
                    failures=failures,
                    failed_targets=len(failures) if failed_targets is None else max(failed_targets, len(failures)),
                )
    except OSError:
        return None
    return None


def _temporary_project(cfg: ConfigDict, selected_keys: Sequence[str]) -> tuple[tempfile.TemporaryDirectory[str], Path]:
    directory: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory(prefix="sattlint-analysis-")
    project_path = Path(directory.name) / ".slproj"
    save_project(project_path, _project_data_from_config(cfg, selected_keys))
    return directory, project_path


def _stream_child_output(
    process: subprocess.Popen[str],
    *,
    emit: Callable[[str], None],
    progress: ProgressCallback | None,
    cancellation: AnalysisCancellation | None,
) -> list[str]:
    """Forward the child's diagnostics line by line and parse progress records.

    One line per emission keeps the UI's error detector, which consumes the
    line after a target-load marker, aligned with the child's output.
    """
    lines: list[str] = []
    stderr = process.stderr
    if stderr is None:
        return lines
    for raw_line in stderr:
        text = raw_line.rstrip("\r\n")
        if not text:
            continue
        event = parse_progress_line(text)
        if event is not None:
            if progress is not None and (cancellation is None or not cancellation.cancelled):
                progress(event)
            continue
        lines.append(text)
        if cancellation is None or not cancellation.cancelled:
            emit(text)
    return lines


def run_prewarm_in_subprocess(
    cfg: ConfigDict,
    selected_keys: Sequence[str],
    *,
    emit_output_fn: Callable[[str], None] | None = None,
    cancellation: AnalysisCancellation | None = None,
) -> bool:
    """Populate stale analyzer reports in a child process without run history.

    The child runs the report-cache-only prewarm path, writes no run record,
    skips per-run analyzers, and exits when the cache entries are persisted.
    Output lines stream from stderr as they arrive; cancellation stops the
    child process tree before the temporary project is removed.
    """
    if cancellation is not None and cancellation.cancelled:
        return False
    emit: Callable[[str], None] = _ignore_output if emit_output_fn is None else emit_output_fn
    temporary, project_path = _temporary_project(cfg, selected_keys)
    process: subprocess.Popen[str] | None = None
    try:
        environment = {
            **os.environ,
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONSAFEPATH": "1",
        }
        process = subprocess.Popen(
            _prewarm_command(project_path=project_path),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=environment,
            **process_group_spawn_kwargs(),
        )
        if cancellation is not None:
            cancellation.attach(process)
        _stream_child_output(
            process,
            emit=emit,
            progress=None,
            cancellation=cancellation,
        )
        return_code = process.wait()
        return return_code == 0 and (cancellation is None or not cancellation.cancelled)
    finally:
        if process is not None:
            if cancellation is not None:
                cancellation.detach(process)
            if process.poll() is None:
                terminate_process_tree(process, force=True)
                with suppress(OSError, subprocess.TimeoutExpired):
                    process.wait(timeout=2)
        temporary.cleanup()


def run_checks_result_in_subprocess(
    cfg: ConfigDict,
    selected_keys: Sequence[str],
    *,
    project_path: str = "",
    emit_output: Callable[[str], None] | None = None,
    progress: ProgressCallback | None = None,
    cancellation: AnalysisCancellation | None = None,
) -> ChecksRunResult:
    """Run the checks pipeline in a child process and return its run id.

    The child writes the same run-history record an in-process run would, so
    the Results view needs no separate result shape. Output lines are streamed
    from the child's stderr as they arrive; the child's progress records are
    parsed out of that stream, forwarded to ``progress``, and never shown as
    diagnostics.

    ``cancellation`` stops the child process (and any descendants it starts) as
    soon as it is set. The reader keeps draining the stream to EOF so a child
    that is still writing cannot block on a full pipe; the collected lines are
    kept for diagnostics, but no line or progress event is emitted after
    cancellation.
    """
    if cancellation is not None and cancellation.cancelled:
        # A quit can land between starting the action and this spawn; do not
        # create a child nobody is left to track.
        return ChecksRunResult(output_lines=(), cancelled=True)
    emit: Callable[[str], None] = _ignore_output if emit_output is None else emit_output
    temporary: tempfile.TemporaryDirectory[str] | None = None
    output_fd, output_name = tempfile.mkstemp(prefix="sattlint-analyze-", suffix=".ndjson")
    os.close(output_fd)
    output_path = Path(output_name)
    run_id_fd, run_id_name = tempfile.mkstemp(prefix="sattlint-run-id-", suffix=".txt")
    os.close(run_id_fd)
    run_id_path = Path(run_id_name)
    process: subprocess.Popen[str] | None = None
    try:
        resolved_project = Path(project_path).expanduser().resolve() if project_path.strip() else None
        if resolved_project is None:
            temporary, resolved_project = _temporary_project(cfg, selected_keys)
        # The child's status text and findings are Unicode. Force both ends to
        # UTF-8 so Windows console code pages cannot corrupt the stream.
        # ``PYTHONSAFEPATH`` is the environment form of ``-P``: it also covers
        # any interpreter the child starts for itself.
        environment = {
            **os.environ,
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONSAFEPATH": "1",
        }
        process = subprocess.Popen(
            _analyze_command(
                project_path=resolved_project,
                output_path=output_path,
                selected_keys=selected_keys,
                run_id_path=run_id_path,
            ),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=environment,
            **process_group_spawn_kwargs(),
        )
        if cancellation is not None:
            cancellation.attach(process)
        lines = _stream_child_output(
            process,
            emit=emit,
            progress=progress,
            cancellation=cancellation,
        )
        return_code = process.wait()
        if return_code == 0:
            # A cancel that arrives after the child saved the run loses the race:
            # the run is complete, so report it instead of discarding it.
            run_id = _read_run_id_file(run_id_path) or _read_run_id(output_path)
            return ChecksRunResult(output_lines=tuple(lines), run_id=run_id)
        if (cancellation is not None and cancellation.cancelled) or return_code == 130:
            return ChecksRunResult(output_lines=tuple(lines), cancelled=True)
        # A failure exit code may still have stored a failed-attempt record and
        # published its id. Reading it here lets the parent select that run in
        # Results instead of reporting the run as absent from history.
        failure_run_id = _read_run_id_file(run_id_path)
        partial_failures = _read_partial_failures(output_path) if return_code == 2 else None
        if partial_failures is not None:
            # The child analyzed at least one target and reported the others as
            # load failures. Its findings are not stored as a completed run; the
            # failed-attempt record it published is what the parent selects.
            return ChecksRunResult(
                output_lines=tuple(lines),
                run_id=failure_run_id,
                failures=partial_failures.failures,
                failed_target_count=partial_failures.failed_targets,
            )
        stderr_failures = _read_stderr_failures(lines)
        if stderr_failures is not None:
            return ChecksRunResult(
                output_lines=tuple(lines),
                run_id=failure_run_id,
                failures=stderr_failures,
                failed_target_count=len(stderr_failures),
            )
        return ChecksRunResult(
            output_lines=tuple(lines),
            run_id=failure_run_id,
            failures=(TargetLoadFailure(target_name="analysis", message=f"Child process exited with {return_code}."),),
        )
    finally:
        if process is not None:
            if cancellation is not None:
                cancellation.detach(process)
            if process.poll() is None:
                terminate_process_tree(process, force=True)
                with suppress(OSError, subprocess.TimeoutExpired):
                    process.wait(timeout=2)
        with suppress(OSError):
            output_path.unlink()
        with suppress(OSError):
            run_id_path.unlink()
        if temporary is not None:
            temporary.cleanup()


__all__ = ["run_checks_result_in_subprocess", "run_prewarm_in_subprocess"]

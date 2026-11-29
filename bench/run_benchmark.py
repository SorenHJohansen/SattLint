"""Measure SattLint analysis on generated projects and gate within-run ratios.

The harness runs the real CLI in a subprocess so startup, project loading, and
analysis are all inside the measurement. Each repetition gets a fresh HOME and
XDG tree, so the user configuration and cache never participate.

The modes cover the unsaved paths (``cold``, ``warm``, ``no_cache``) and the
stored path (``saved``), plus a warm run after one unit's source changed
(``edit``). A stored run is the default shape of a normal run, so the harness
gates it against the unsaved warm run instead of leaving the persisted path
unmeasured.

Ratios, not absolute wall-clock times, are the merge gate on shared CI
runners. The nightly budget job runs on one fixed runner and compares absolute
medians with a 25 percent tolerance.

A separate fixture check analyzes the committed branch-heavy performance corpus
and fails when peak RSS exceeds ``--max-rss-mb`` (512 MB by default). That
fixture reproduces the path frontier that once grew into gigabytes.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

import sattlint
from sattlint.parser_api import PARSER_VERSION

from .generate_project import FINDINGS_PER_UNIT, GeneratedProject, generate_project, unit_name

Mode = Literal["cold", "warm", "no_cache", "saved", "edit"]

MODES: tuple[Mode, ...] = ("cold", "warm", "no_cache", "saved")

#: Every mode the harness collects, in reporting order. ``edit`` belongs to one
#: scenario only.
ALL_MODES: tuple[Mode, ...] = (*MODES, "edit")

WARM_MODES: tuple[Mode, ...] = ("cold", "warm")

#: Modes that run the CLI without ``--no-save``, the shape a normal user run
#: has. ``edit`` is a warm run after one unit's source changed.
PERSISTED_MODES: frozenset[Mode] = frozenset({"saved", "edit"})

BENCH_ROOT = Path(__file__).resolve().parent

DEFAULT_BASELINE = BENCH_ROOT / "baseline.json"

#: Committed branch-heavy project used for the peak-RSS ceiling. The fixture is
#: small enough to run on every benchmark job, and its latching units reproduce
#: the path frontier that once grew into gigabytes.
FIXTURE_PROJECT = BENCH_ROOT.parent / "tests" / "fixtures" / "perf_corpus" / "perf_corpus.slproj"

#: Peak RSS ceiling for the fixture. The fixed corpus peaks near 85 MB; a
#: runaway frontier reaches gigabytes. The limit leaves room for a different
#: Python build while still failing long before the runner starts swapping.
DEFAULT_MAX_FIXTURE_RSS_MB = 512.0

#: Merge-gate ratio limits. They are deliberately loose enough for a shared
#: runner and tight enough to catch a caching or scaling regression.
RATIO_LIMITS: dict[str, float] = {
    # The warm path keeps this near 0.18; the old full-load warm path was about
    # 0.36, so 0.30 catches a lost fast path without failing on runner noise.
    "warm_over_cold": 0.30,
    "large_over_small": 6.0,
    "per_line_cost": 2.0,
    # A stored run must not pay for the graph work the short cut avoids. The
    # measured value is near 1.15; the gate fails once the persisted path starts
    # loading targets again, which puts it above 4.
    "saved_over_unsaved": 3.0,
    # A one-unit edit must not invalidate the whole cache. The measured value
    # is near 1.4; a full reload of every target lands far above this.
    "edit_over_warm": 6.0,
}

#: Nightly absolute budgets allow this much growth over the checked-in medians
#: before the fixed-runner job fails.
ABSOLUTE_TOLERANCE = 0.25


class BenchmarkError(RuntimeError):
    """A measurement, correctness, or gate failure the harness reports."""


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    name: str
    units: int
    lines_per_unit: int
    modes: tuple[Mode, ...]


@dataclass(frozen=True, slots=True)
class ModeTimings:
    samples_ms: Mapping[Mode, tuple[float, ...]] = field(default_factory=dict[Mode, tuple[float, ...]])

    def samples(self, mode: Mode) -> tuple[float, ...]:
        return self.samples_ms.get(mode, ())

    def median(self, mode: Mode) -> float:
        samples = self.samples(mode)
        if not samples:
            raise BenchmarkError(f"no {mode} samples were collected")
        return float(statistics.median(samples))


@dataclass(frozen=True, slots=True)
class ScenarioMeasurement:
    spec: ScenarioSpec
    total_lines: int
    timings: ModeTimings


@dataclass(frozen=True, slots=True)
class RatioCheck:
    name: str
    value: float
    limit: float
    details: Mapping[str, float]

    @property
    def passed(self) -> bool:
        return self.value <= self.limit


@dataclass(frozen=True, slots=True)
class GateCheck:
    name: str
    value: float
    limit: float

    @property
    def passed(self) -> bool:
        return self.value <= self.limit


@dataclass(frozen=True, slots=True)
class RssCheck:
    """Peak resident memory for one fixture analysis against an absolute ceiling."""

    peak_kb: int
    limit_mb: float

    @property
    def peak_mb(self) -> float:
        return self.peak_kb / 1024.0

    @property
    def passed(self) -> bool:
        return self.peak_mb <= self.limit_mb


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer value: {value!r}") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be one or greater")
    return parsed


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid number: {value!r}") from None
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Measure SattLint analysis and gate within-run ratios.")
    parser.add_argument("--units-small", type=_positive_int, default=50, help="Units in the small scenario.")
    parser.add_argument("--units-large", type=_positive_int, default=200, help="Units in the large scenario.")
    parser.add_argument("--lines-per-unit", type=_positive_int, default=40, help="Lines per unit.")
    parser.add_argument(
        "--dense-line-multiplier",
        type=_positive_int,
        default=4,
        help="Line multiplier for the per-line-cost scenario at the small unit count.",
    )
    parser.add_argument("--repeats", type=_positive_int, default=3, help="Fresh-cache repetitions per scenario.")
    parser.add_argument("--timeout", type=_positive_float, default=180.0, help="Per-run subprocess timeout in seconds.")
    parser.add_argument(
        "--max-rss-mb",
        type=_positive_float,
        default=DEFAULT_MAX_FIXTURE_RSS_MB,
        help="Peak RSS ceiling for the committed branch-heavy fixture.",
    )
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE, help="Baseline JSON path.")
    parser.add_argument("--update-baseline", action="store_true", help="Rewrite the baseline with this run's medians.")
    parser.add_argument(
        "--absolute-budget",
        action="store_true",
        help="Also fail when a median exceeds the baseline median by the tolerance. Nightly only.",
    )
    parser.add_argument(
        "--max-ratio",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="Override one ratio limit for a local experiment; repeatable.",
    )
    parser.add_argument("--json-out", type=Path, help="Write the full result document to this path.")
    parser.add_argument("--keep-work-dir", action="store_true", help="Keep the generated projects and caches.")
    parser.add_argument("--self-check", action="store_true", help="Check the ratio gate against synthetic timings.")
    return parser


def _scenario_specs(args: argparse.Namespace) -> tuple[ScenarioSpec, ...]:
    if args.units_large <= args.units_small:
        raise BenchmarkError("--units-large must be greater than --units-small")
    dense_lines = args.lines_per_unit * args.dense_line_multiplier
    return (
        ScenarioSpec("small", args.units_small, args.lines_per_unit, MODES),
        ScenarioSpec("large", args.units_large, args.lines_per_unit, MODES),
        ScenarioSpec("dense", args.units_small, dense_lines, WARM_MODES),
        ScenarioSpec("edit", args.units_small, args.lines_per_unit, ("edit",)),
    )


def _ratio_limits(overrides: Sequence[str]) -> dict[str, float]:
    limits = dict(RATIO_LIMITS)
    for entry in overrides:
        name, separator, raw_value = entry.partition("=")
        if not separator or name not in limits:
            raise BenchmarkError(f"unknown ratio override {entry!r}; use NAME=VALUE with a known ratio name")
        try:
            limits[name] = float(raw_value)
        except ValueError:
            raise BenchmarkError(f"ratio override {entry!r} does not carry a number") from None
    return limits


def _sattlint_source_root() -> Path:
    package_file = getattr(sattlint, "__file__", None)
    if not isinstance(package_file, str):
        raise BenchmarkError("cannot locate the imported sattlint package")
    return Path(package_file).resolve().parent.parent


def _isolated_env(root: Path, source_root: Path) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("SATTLINT_")
        and key not in {"PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONPROFILEIMPORTTIME"}
    }
    for variable, leaf in (
        ("HOME", "home"),
        ("XDG_CACHE_HOME", "cache"),
        ("XDG_CONFIG_HOME", "config"),
        ("XDG_DATA_HOME", "data"),
        ("XDG_STATE_HOME", "state"),
        ("XDG_RUNTIME_DIR", "runtime"),
    ):
        path = root / leaf
        path.mkdir(parents=True, exist_ok=True)
        env[variable] = str(path)
    temporary = root / "tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    env["TMPDIR"] = str(temporary)
    env["TEMP"] = str(temporary)
    env["TMP"] = str(temporary)
    # Import the same source tree the harness itself imported, never a
    # developer's PYTHONPATH, and keep startup deterministic.
    env["PYTHONPATH"] = str(source_root)
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _analyze_command(project_file: Path, mode: Mode) -> list[str]:
    command = [
        sys.executable,
        "-m",
        "sattlint",
        "analyze",
        "--project",
        str(project_file),
        "--format",
        "json",
        "--fail-on",
        "none",
    ]
    # Only the persisted modes omit ``--no-save``: they are the shape of a
    # normal run, which stores its run record and navigation tree.
    if mode not in PERSISTED_MODES:
        command.append("--no-save")
    if mode == "no_cache":
        command.append("--no-cache")
    return command


def _mapping(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise BenchmarkError(f"{label} is not a JSON object")
    result: dict[str, object] = {}
    for key, item in cast(dict[object, object], value).items():
        if not isinstance(key, str):
            raise BenchmarkError(f"{label} has a non-string key")
        result[key] = item
    return result


def _int_field(mapping: Mapping[str, object], key: str, label: str) -> int:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise BenchmarkError(f"{label}.{key} is not an integer")
    return value


def _string_list(mapping: Mapping[str, object], key: str, label: str) -> list[str]:
    value = mapping.get(key)
    if not isinstance(value, list):
        raise BenchmarkError(f"{label}.{key} is not a JSON array")
    result: list[str] = []
    for item in cast(list[object], value):
        if not isinstance(item, str):
            raise BenchmarkError(f"{label}.{key} contains a non-string entry")
        result.append(item)
    return result


def _assert_correct(document: Mapping[str, object], generated: GeneratedProject) -> None:
    if document.get("command") != "analyze":
        raise BenchmarkError(f"unexpected command in analysis output: {document.get('command')!r}")
    project = _mapping(document.get("project"), "project")
    targets = _string_list(project, "targets", "project")
    summary = _mapping(document.get("summary"), "summary")
    by_kind = _mapping(summary.get("by_kind"), "summary.by_kind")
    observed_targets = _int_field(summary, "targets", "summary")
    observed_findings = _int_field(summary, "findings", "summary")
    never_read = _int_field(by_kind, "never_read", "summary.by_kind")
    unused_type = _int_field(by_kind, "module.unused_type", "summary.by_kind")

    if len(targets) != generated.expected_targets or observed_targets != generated.expected_targets:
        raise BenchmarkError(
            f"expected {generated.expected_targets} targets, "
            f"got {len(targets)} listed and {observed_targets} summarized"
        )
    if (
        observed_findings != generated.expected_findings
        or never_read != generated.expected_targets
        or unused_type != generated.expected_targets
    ):
        raise BenchmarkError(
            f"expected {generated.expected_findings} findings "
            f"({generated.expected_targets} never-read, {generated.expected_targets} unused-type), "
            f"got {observed_findings} total, {never_read} never-read, {unused_type} unused-type"
        )
    if set(by_kind) != {"never_read", "module.unused_type"}:
        raise BenchmarkError(f"expected only never-read and unused-type findings, got {sorted(by_kind)}")
    failures = document.get("failures")
    if isinstance(failures, list) and cast(list[object], failures):
        raise BenchmarkError(f"analysis reported {len(cast(list[object], failures))} target failures")


def _run_once(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
) -> tuple[float, Mapping[str, object]]:
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            list(command),
            cwd=cwd,
            env=dict(env),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise BenchmarkError(f"analysis timed out after {timeout:.0f} seconds: {' '.join(command)}") from error
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    if completed.returncode != 0:
        tail = "\n".join((completed.stderr or completed.stdout).strip().splitlines()[-8:])
        raise BenchmarkError(f"analysis exited {completed.returncode}:\n{tail}")
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise BenchmarkError("analysis output was not JSON") from error
    return elapsed_ms, _mapping(payload, "analysis output")


def _read_vm_hwm_kb(pid: int) -> int | None:
    """Read a process's peak resident set from ``/proc``.

    ``VmHWM`` is the kernel's high-water mark, so polling it gives the true
    peak even when the largest allocation happened between two samples.
    """
    try:
        with open(f"/proc/{pid}/status", encoding="ascii", errors="replace") as handle:
            for line in handle:
                if line.startswith("VmHWM:"):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1])
    except OSError:
        return None
    return None


def _run_with_rss(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
) -> tuple[int | None, Mapping[str, object]]:
    """Run one analysis, returning its peak RSS in kilobytes and JSON output.

    The child writes to temporary files rather than pipes, so a large finding
    payload cannot fill a pipe while the parent is polling the high-water mark.
    """
    with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
        started = time.perf_counter()
        process = subprocess.Popen(
            list(command),
            cwd=cwd,
            env=dict(env),
            stdout=stdout_file,
            stderr=stderr_file,
        )
        peak_kb = 0
        sampled = False
        try:
            while process.poll() is None:
                current = _read_vm_hwm_kb(process.pid)
                if current is not None:
                    sampled = True
                    peak_kb = max(peak_kb, current)
                if time.perf_counter() - started > timeout:
                    process.kill()
                    process.wait()
                    raise BenchmarkError(f"analysis timed out after {timeout:.0f} seconds: {' '.join(command)}")
                time.sleep(0.02)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = stdout_file.read().decode("utf-8", "replace")
        stderr = stderr_file.read().decode("utf-8", "replace")

    if process.returncode != 0:
        tail = "\n".join((stderr or stdout).strip().splitlines()[-8:])
        raise BenchmarkError(f"analysis exited {process.returncode}:\n{tail}")
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise BenchmarkError("analysis output was not JSON") from error
    return (peak_kb if sampled else None), _mapping(payload, "analysis output")


def _measure_fixture_rss(
    work_dir: Path,
    *,
    timeout: float,
    source_root: Path,
    limit_mb: float,
) -> RssCheck | None:
    """Analyze the committed branch-heavy fixture and gate its peak RSS."""
    if not FIXTURE_PROJECT.is_file():
        raise BenchmarkError(f"the fixture project is missing: {FIXTURE_PROJECT}")
    project = tomllib.loads(FIXTURE_PROJECT.read_text(encoding="utf-8"))
    raw_targets = project.get("analyzed_programs_and_libraries")
    if not isinstance(raw_targets, list) or not raw_targets:
        raise BenchmarkError(f"the fixture project has no targets: {FIXTURE_PROJECT}")
    target_count = len(cast(list[object], raw_targets))

    env = _isolated_env(work_dir / "fixture-env", source_root)
    command = [
        sys.executable,
        "-m",
        "sattlint",
        "analyze",
        "--project",
        str(FIXTURE_PROJECT),
        "--no-save",
        "--no-cache",
        "--fail-on",
        "none",
        "--format",
        "json",
        "--quiet",
    ]
    peak_kb, document = _run_with_rss(command, cwd=FIXTURE_PROJECT.parent, env=env, timeout=timeout)
    if document.get("command") != "analyze":
        raise BenchmarkError(f"unexpected command in fixture output: {document.get('command')!r}")
    summary = _mapping(document.get("summary"), "summary")
    observed_targets = _int_field(summary, "targets", "summary")
    if observed_targets != target_count:
        raise BenchmarkError(f"fixture analyzed {observed_targets} targets, expected {target_count}")
    failures = document.get("failures")
    if isinstance(failures, list) and cast(list[object], failures):
        raise BenchmarkError(f"fixture analysis reported {len(cast(list[object], failures))} target failures")
    if peak_kb is None:
        print("RSS measurement is unavailable on this platform; skipping the fixture RSS gate", file=sys.stderr)
        return None
    return RssCheck(peak_kb=peak_kb, limit_mb=limit_mb)


#: Appended to one unit's body for the edit scenario. It reads and writes the
#: variable the generated body already uses and has no literal, so the unit
#: keeps its two findings and the correctness assertion stays valid.
EDIT_STATEMENT = "      Acc = Acc + Acc;"


def edit_one_unit(generated: GeneratedProject) -> None:
    """Change exactly one generated unit's source in place."""
    target = generated.root / "libs" / f"{unit_name(0)}.s"
    text = target.read_text(encoding="utf-8")
    marker = "      Output = Acc;"
    if marker not in text:
        raise BenchmarkError("the generated unit is missing the line the edit scenario changes")
    target.write_text(
        text.replace(marker, f"{EDIT_STATEMENT}\n{marker}", 1),
        encoding="utf-8",
        newline="\n",
    )


def _measure_mode(
    generated: GeneratedProject,
    mode: Mode,
    *,
    env: Mapping[str, str],
    timeout: float,
) -> tuple[float, Mapping[str, object]]:
    """Measure one mode, priming the cache state that mode describes.

    ``cold`` is the first run in a fresh tree, and ``warm`` reuses it. The
    persisted modes prime themselves: the first stored run in a tree also
    writes the run record and the navigation tree, so only the following one is
    the steady state being measured.
    """
    if mode in PERSISTED_MODES:
        _run_once(
            _analyze_command(generated.project_file, mode),
            cwd=generated.root,
            env=env,
            timeout=timeout,
        )
    if mode == "edit":
        edit_one_unit(generated)
    return _run_once(
        _analyze_command(generated.project_file, mode),
        cwd=generated.root,
        env=env,
        timeout=timeout,
    )


def _measure(
    work_dir: Path,
    specs: Sequence[ScenarioSpec],
    *,
    repeats: int,
    timeout: float,
    source_root: Path,
) -> dict[str, ScenarioMeasurement]:
    projects = work_dir / "projects"
    projects.mkdir()
    environment_root = work_dir / "env"
    environment_root.mkdir()
    measurements: dict[str, ScenarioMeasurement] = {}
    for spec in specs:
        generated = generate_project(
            projects / spec.name,
            units=spec.units,
            lines_per_unit=spec.lines_per_unit,
        )
        collected: dict[Mode, list[float]] = {}
        for repetition in range(repeats):
            env = _isolated_env(environment_root / spec.name / f"rep-{repetition:02d}", source_root)
            for mode in spec.modes:
                elapsed_ms, document = _measure_mode(generated, mode, env=env, timeout=timeout)
                _assert_correct(document, generated)
                collected.setdefault(mode, []).append(elapsed_ms)
                print(
                    f"{spec.name} rep {repetition + 1}/{repeats} {mode}: {elapsed_ms:.1f} ms",
                    file=sys.stderr,
                    flush=True,
                )
        measurements[spec.name] = ScenarioMeasurement(
            spec=spec,
            total_lines=generated.total_lines,
            timings=ModeTimings({mode: tuple(samples) for mode, samples in collected.items()}),
        )
    return measurements


def _ratio(name: str, value: float, limit: float, details: Mapping[str, float]) -> RatioCheck:
    return RatioCheck(name=name, value=value, limit=limit, details=dict(sorted(details.items())))


def _ratio_checks(
    measurements: Mapping[str, ScenarioMeasurement],
    limits: Mapping[str, float],
) -> dict[str, RatioCheck]:
    for required in ("small", "large", "dense", "edit"):
        if required not in measurements:
            raise BenchmarkError(f"missing scenario {required!r}")
    small = measurements["small"]
    large = measurements["large"]
    dense = measurements["dense"]
    edit = measurements["edit"]

    warm_over_cold: dict[str, float] = {}
    for name, measurement in sorted(measurements.items()):
        if not measurement.timings.samples("cold") or not measurement.timings.samples("warm"):
            continue
        warm_over_cold[name] = measurement.timings.median("warm") / measurement.timings.median("cold")
    if not warm_over_cold:
        raise BenchmarkError("no scenario has both cold and warm samples")

    saved_over_unsaved: dict[str, float] = {}
    for name, measurement in sorted(measurements.items()):
        if not measurement.timings.samples("saved") or not measurement.timings.samples("warm"):
            continue
        saved_over_unsaved[name] = measurement.timings.median("saved") / measurement.timings.median("warm")
    if not saved_over_unsaved:
        raise BenchmarkError("no scenario has both warm and saved samples")

    large_over_small = large.timings.median("warm") / small.timings.median("warm")

    small_per_line = small.timings.median("warm") / small.total_lines
    dense_per_line = dense.timings.median("warm") / dense.total_lines
    per_line_cost = dense_per_line / small_per_line

    edit_over_warm = edit.timings.median("edit") / small.timings.median("warm")

    return {
        "warm_over_cold": _ratio(
            "warm_over_cold", max(warm_over_cold.values()), limits["warm_over_cold"], warm_over_cold
        ),
        "saved_over_unsaved": _ratio(
            "saved_over_unsaved",
            max(saved_over_unsaved.values()),
            limits["saved_over_unsaved"],
            saved_over_unsaved,
        ),
        "large_over_small": _ratio(
            "large_over_small",
            large_over_small,
            limits["large_over_small"],
            {"warm": large_over_small},
        ),
        "per_line_cost": _ratio(
            "per_line_cost",
            per_line_cost,
            limits["per_line_cost"],
            {"dense_over_small": per_line_cost},
        ),
        "edit_over_warm": _ratio(
            "edit_over_warm",
            edit_over_warm,
            limits["edit_over_warm"],
            {"edit_over_small_warm": edit_over_warm},
        ),
    }


def _absolute_checks(
    measurements: Mapping[str, ScenarioMeasurement],
    baseline: Mapping[str, object],
) -> list[GateCheck]:
    baseline_scenarios = _mapping(baseline.get("scenarios"), "baseline.scenarios")
    checks: list[GateCheck] = []
    for name, measurement in sorted(measurements.items()):
        raw_scenario = baseline_scenarios.get(name)
        if raw_scenario is None:
            continue
        medians = _mapping(_mapping(raw_scenario, f"baseline.scenarios.{name}").get("medians_ms"), "medians_ms")
        for mode in ALL_MODES:
            if not measurement.timings.samples(mode):
                continue
            raw_baseline = medians.get(mode)
            if isinstance(raw_baseline, bool) or not isinstance(raw_baseline, (int, float)):
                continue
            limit = float(raw_baseline) * (1.0 + ABSOLUTE_TOLERANCE)
            checks.append(
                GateCheck(
                    name=f"{name}.{mode}",
                    value=measurement.timings.median(mode),
                    limit=limit,
                )
            )
    if not checks:
        raise BenchmarkError("the baseline has no median that matches this run")
    return checks


def _host_metadata() -> dict[str, object]:
    return {
        "hostname": platform.node(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
    }


def _load_average() -> list[float] | None:
    try:
        return [round(value, 3) for value in os.getloadavg()]
    except OSError:
        return None


#: How each mode leaves the cache before it is measured. Times are only
#: comparable when the cache state behind them is known.
_CACHE_STATE: dict[str, str] = {
    "isolation": "every repetition uses a fresh HOME and XDG tree",
    "cold": "first run in the fresh tree",
    "warm": "second unsaved run in the same tree",
    "no_cache": "--no-cache in the fresh tree",
    "saved": "second stored run in the same tree",
    "edit": "stored run after one unit's source changed",
}


def _metadata(
    measurements: Mapping[str, ScenarioMeasurement],
    *,
    load_start: list[float] | None,
    load_end: list[float] | None,
) -> dict[str, object]:
    return {
        "host": _host_metadata(),
        "load_average": {"start": load_start, "end": load_end},
        "python_version": platform.python_version(),
        "parser_version": PARSER_VERSION,
        "sattlint_version": str(getattr(sattlint, "__version__", "unknown")),
        "cache_state": _CACHE_STATE,
        "samples_ms": {
            name: {
                mode: [round(sample, 3) for sample in samples]
                for mode, samples in sorted(measurement.timings.samples_ms.items())
            }
            for name, measurement in sorted(measurements.items())
        },
    }


def _scenario_document(measurement: ScenarioMeasurement, *, include_samples: bool) -> dict[str, object]:
    document: dict[str, object] = {
        "units": measurement.spec.units,
        "lines_per_unit": measurement.spec.lines_per_unit,
        "total_lines": measurement.total_lines,
        "expected_findings": measurement.spec.units * FINDINGS_PER_UNIT,
        "medians_ms": {
            mode: round(measurement.timings.median(mode), 3) for mode in ALL_MODES if measurement.timings.samples(mode)
        },
    }
    if include_samples:
        document["samples_ms"] = {
            mode: [round(sample, 3) for sample in measurement.timings.samples(mode)]
            for mode in ALL_MODES
            if measurement.timings.samples(mode)
        }
    return document


def _document(
    measurements: Mapping[str, ScenarioMeasurement],
    ratios: Mapping[str, RatioCheck],
    config: Mapping[str, object],
    *,
    metadata: Mapping[str, object],
    include_samples: bool,
    rss_check: RssCheck | None,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "config": dict(config),
        "metadata": dict(metadata),
        "scenarios": {
            name: _scenario_document(measurement, include_samples=include_samples)
            for name, measurement in sorted(measurements.items())
        },
        "ratios": {
            name: {
                "value": round(check.value, 4),
                "max": check.limit,
                "details": {key: round(value, 4) for key, value in sorted(check.details.items())},
            }
            for name, check in sorted(ratios.items())
        },
        "fixture_rss": (
            None
            if rss_check is None
            else {
                "project": FIXTURE_PROJECT.relative_to(BENCH_ROOT.parent).as_posix(),
                "peak_kb": rss_check.peak_kb,
                "limit_mb": rss_check.limit_mb,
                "passed": rss_check.passed,
            }
        ),
        "absolute_budget": {"tolerance": ABSOLUTE_TOLERANCE},
    }


def _write_json(path: Path, document: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def _load_baseline(path: Path) -> Mapping[str, object] | None:
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise BenchmarkError(f"cannot read baseline {path}: {error}") from error
    return _mapping(payload, str(path))


def _print_report(
    measurements: Mapping[str, ScenarioMeasurement],
    ratios: Mapping[str, RatioCheck],
    absolute: Sequence[GateCheck],
    baseline: Mapping[str, object] | None,
    metadata: Mapping[str, object],
    rss_check: RssCheck | None,
    *,
    repeats: int,
) -> None:
    host = _mapping(metadata.get("host"), "metadata.host")
    load_average = _mapping(metadata.get("load_average"), "metadata.load_average")
    print(
        f"Host {host.get('hostname')!s} ({host.get('platform')!s}), "
        f"load {load_average.get('start')!s} -> {load_average.get('end')!s}"
    )
    print(
        f"Python {metadata.get('python_version')!s}, "
        f"parser {metadata.get('parser_version')!s}, "
        f"sattlint {metadata.get('sattlint_version')!s}"
    )
    print(f"Cache: {_mapping(metadata.get('cache_state'), 'metadata.cache_state').get('isolation')!s}")
    print(f"Scenario timings (median of {repeats}):")
    for name, measurement in sorted(measurements.items()):
        print(
            f"  {name}: units={measurement.spec.units} "
            f"lines/unit={measurement.spec.lines_per_unit} total_lines={measurement.total_lines}"
        )
        for mode in ALL_MODES:
            samples = measurement.timings.samples(mode)
            if not samples:
                continue
            rendered = ", ".join(f"{sample:.1f}" for sample in samples)
            print(f"    {mode:<9} {measurement.timings.median(mode):9.1f} ms  [{rendered}]")

    print("Ratio gate:")
    for name, check in sorted(ratios.items()):
        outcome = "PASS" if check.passed else "FAIL"
        print(f"  {name:<18} {check.value:8.3f}  limit {check.limit:8.3f}  {outcome}")

    if rss_check is not None:
        outcome = "PASS" if rss_check.passed else "FAIL"
        project = FIXTURE_PROJECT.relative_to(BENCH_ROOT.parent).as_posix()
        print("Fixture peak RSS:")
        print(f"  {project}  {rss_check.peak_mb:8.1f} MB  limit {rss_check.limit_mb:8.1f} MB  {outcome}")

    if absolute:
        print(f"Absolute budget (baseline x {1.0 + ABSOLUTE_TOLERANCE:.2f}):")
        for check in absolute:
            outcome = "PASS" if check.passed else "FAIL"
            print(f"  {check.name:<18} {check.value:9.1f} ms  limit {check.limit:9.1f}  {outcome}")

    if baseline is not None:
        print("Baseline deltas (informational on shared runners):")
        baseline_scenarios = _mapping(baseline.get("scenarios"), "baseline.scenarios")
        for name, measurement in sorted(measurements.items()):
            raw_scenario = baseline_scenarios.get(name)
            if raw_scenario is None:
                continue
            medians = _mapping(_mapping(raw_scenario, f"baseline.scenarios.{name}").get("medians_ms"), "medians_ms")
            for mode in ALL_MODES:
                raw_value = medians.get(mode)
                if not measurement.timings.samples(mode) or isinstance(raw_value, bool):
                    continue
                if not isinstance(raw_value, (int, float)) or float(raw_value) == 0.0:
                    continue
                observed = measurement.timings.median(mode)
                delta = (observed - float(raw_value)) / float(raw_value) * 100.0
                print(f"  {name}.{mode:<9} {delta:+7.1f}%")


def _synthetic_measurement(
    spec: ScenarioSpec,
    total_lines: int,
    samples_ms: Mapping[Mode, float],
) -> ScenarioMeasurement:
    return ScenarioMeasurement(
        spec=spec,
        total_lines=total_lines,
        timings=ModeTimings({mode: (value,) for mode, value in samples_ms.items()}),
    )


def _self_check_commands() -> None:
    """Prove the harness measures the persisted path and the unsaved path."""
    project_file = Path("bench.slproj")
    for mode in PERSISTED_MODES:
        if "--no-save" in _analyze_command(project_file, mode):
            raise BenchmarkError(f"the {mode} mode must not pass --no-save")
    for mode in set(MODES) - PERSISTED_MODES:
        if "--no-save" not in _analyze_command(project_file, mode):
            raise BenchmarkError(f"the {mode} mode must pass --no-save")
    specs = _scenario_specs(
        argparse.Namespace(units_small=50, units_large=200, lines_per_unit=40, dense_line_multiplier=4)
    )
    by_name = {spec.name: spec for spec in specs}
    for name in ("small", "large"):
        if "saved" not in by_name[name].modes:
            raise BenchmarkError(f"the {name} scenario must measure the saved mode")
        if "warm" not in by_name[name].modes:
            raise BenchmarkError(f"the {name} scenario must measure the unsaved warm mode")
    if by_name["edit"].modes != ("edit",):
        raise BenchmarkError("the edit scenario must measure the warm run after one unit changed")


def _run_self_check() -> int:
    small_spec = ScenarioSpec("small", 50, 40, MODES)
    large_spec = ScenarioSpec("large", 200, 40, MODES)
    dense_spec = ScenarioSpec("dense", 50, 160, WARM_MODES)
    edit_spec = ScenarioSpec("edit", 50, 40, ("edit",))

    def measurements(
        *,
        small_warm: float,
        large_warm: float,
        dense_warm: float,
        small_saved: float = 200.0,
        large_saved: float = 800.0,
        edit: float = 300.0,
    ) -> dict[str, ScenarioMeasurement]:
        return {
            "small": _synthetic_measurement(
                small_spec, 2000, {"cold": 1000.0, "warm": small_warm, "no_cache": 450.0, "saved": small_saved}
            ),
            "large": _synthetic_measurement(
                large_spec, 8000, {"cold": 4000.0, "warm": large_warm, "no_cache": 1800.0, "saved": large_saved}
            ),
            "dense": _synthetic_measurement(dense_spec, 8000, {"cold": 2000.0, "warm": dense_warm}),
            "edit": _synthetic_measurement(edit_spec, 2000, {"edit": edit}),
        }

    cases = (
        ("normal", measurements(small_warm=180.0, large_warm=720.0, dense_warm=360.0), None),
        (
            "warm/cold regression",
            measurements(small_warm=1000.0, large_warm=720.0, dense_warm=360.0),
            "warm_over_cold",
        ),
        (
            "saved/unsaved regression",
            measurements(small_warm=180.0, large_warm=720.0, dense_warm=360.0, large_saved=4000.0),
            "saved_over_unsaved",
        ),
        (
            "size regression",
            measurements(small_warm=180.0, large_warm=4000.0, dense_warm=360.0),
            "large_over_small",
        ),
        (
            "per-line regression",
            measurements(small_warm=180.0, large_warm=720.0, dense_warm=4000.0),
            "per_line_cost",
        ),
        (
            "edit regression",
            measurements(small_warm=180.0, large_warm=720.0, dense_warm=360.0, edit=5000.0),
            "edit_over_warm",
        ),
    )
    for label, case, expected_failure in cases:
        checks = _ratio_checks(case, RATIO_LIMITS)
        failed = {name for name, check in checks.items() if not check.passed}
        if expected_failure is None:
            if failed:
                raise BenchmarkError(f"self-check {label!r} unexpectedly failed {sorted(failed)}")
        elif expected_failure not in failed:
            raise BenchmarkError(f"self-check {label!r} did not fail {expected_failure!r}")

    _self_check_commands()
    metadata = _metadata(
        measurements(small_warm=180.0, large_warm=720.0, dense_warm=360.0), load_start=[0.0], load_end=[0.0]
    )
    recorded_samples = _mapping(metadata.get("samples_ms"), "metadata.samples_ms")
    large_samples = _mapping(recorded_samples.get("large"), "metadata.samples_ms.large")
    for mode in ("warm", "saved"):
        if mode not in large_samples:
            raise BenchmarkError(f"the baseline metadata must record the {mode} samples")

    with tempfile.TemporaryDirectory(prefix="sattlint-bench-selfcheck-") as temporary:
        root = Path(temporary)
        first = generate_project(root / "first", units=3, lines_per_unit=40)
        second = generate_project(root / "second", units=3, lines_per_unit=40)
        first_files = sorted(path.relative_to(first.root) for path in first.root.rglob("*") if path.is_file())
        second_files = sorted(path.relative_to(second.root) for path in second.root.rglob("*") if path.is_file())
        if first_files != second_files:
            raise BenchmarkError("generator produced different file sets for identical arguments")
        for relative in first_files:
            if (first.root / relative).read_bytes() != (second.root / relative).read_bytes():
                raise BenchmarkError(f"generator is not deterministic: {relative}")
        edited = generate_project(root / "edited", units=3, lines_per_unit=40)
        edit_one_unit(edited)
        edited_files = {path.name: path.read_bytes() for path in edited.root.rglob("*") if path.is_file()}
        original_files = {path.name: path.read_bytes() for path in first.root.rglob("*") if path.is_file()}
        changed = [name for name, content in edited_files.items() if original_files.get(name) != content]
        if changed != [f"{unit_name(0)}.s"]:
            raise BenchmarkError(f"the edit scenario must change exactly one unit, changed {sorted(changed)}")

    if not FIXTURE_PROJECT.is_file():
        raise BenchmarkError(f"the RSS fixture project is missing: {FIXTURE_PROJECT}")
    if RssCheck(peak_kb=1024 * 1024, limit_mb=DEFAULT_MAX_FIXTURE_RSS_MB).passed:
        raise BenchmarkError("the RSS gate must fail above its limit")
    if not RssCheck(peak_kb=85 * 1024, limit_mb=DEFAULT_MAX_FIXTURE_RSS_MB).passed:
        raise BenchmarkError("the RSS gate must pass below its limit")
    if sys.platform.startswith("linux") and _read_vm_hwm_kb(os.getpid()) is None:
        raise BenchmarkError("the harness cannot read VmHWM on this Linux host")

    print(
        "Self-check passed: normal ratios pass; warm, saved, size, per-line, and edit regressions fail; "
        "both saved and unsaved modes are measured; the RSS gate fails above its ceiling; "
        "generation and the one-unit edit are deterministic."
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.self_check:
        try:
            return _run_self_check()
        except BenchmarkError as error:
            print(f"self-check failed: {error}", file=sys.stderr)
            return 1

    work_dir = Path(tempfile.mkdtemp(prefix="sattlint-bench-"))
    completed = False
    try:
        specs = _scenario_specs(args)
        limits = _ratio_limits(args.max_ratio)
        config = {
            "units_small": args.units_small,
            "units_large": args.units_large,
            "lines_per_unit": args.lines_per_unit,
            "dense_line_multiplier": args.dense_line_multiplier,
            "repeats": args.repeats,
            "timeout_seconds": args.timeout,
            "max_fixture_rss_mb": args.max_rss_mb,
        }
        baseline = _load_baseline(args.baseline)
        if args.absolute_budget and baseline is None:
            raise BenchmarkError(f"--absolute-budget needs a baseline, but {args.baseline} does not exist")
        if args.update_baseline and args.max_ratio:
            raise BenchmarkError("--update-baseline cannot be combined with --max-ratio")

        load_start = _load_average()
        measurements = _measure(
            work_dir,
            specs,
            repeats=args.repeats,
            timeout=args.timeout,
            source_root=_sattlint_source_root(),
        )
        rss_check = _measure_fixture_rss(
            work_dir,
            timeout=args.timeout,
            source_root=_sattlint_source_root(),
            limit_mb=args.max_rss_mb,
        )
        metadata = _metadata(measurements, load_start=load_start, load_end=_load_average())
        ratios = _ratio_checks(measurements, limits)
        absolute = _absolute_checks(measurements, baseline) if args.absolute_budget and baseline is not None else []
        passed = (
            all(check.passed for check in ratios.values())
            and all(check.passed for check in absolute)
            and (rss_check is None or rss_check.passed)
        )

        if args.update_baseline:
            if not passed:
                raise BenchmarkError("refusing to write a baseline that fails a gate")
            _write_json(
                args.baseline,
                _document(
                    measurements,
                    ratios,
                    config,
                    metadata=metadata,
                    include_samples=False,
                    rss_check=rss_check,
                ),
            )
            print(f"baseline written to {args.baseline}")

        if args.json_out is not None:
            result = _document(
                measurements,
                ratios,
                config,
                metadata=metadata,
                include_samples=True,
                rss_check=rss_check,
            )
            result["absolute_budget"] = {
                "tolerance": ABSOLUTE_TOLERANCE,
                "checks": [
                    {"name": check.name, "value": round(check.value, 3), "limit": round(check.limit, 3)}
                    for check in absolute
                ],
            }
            result["passed"] = passed
            _write_json(args.json_out, result)

        _print_report(measurements, ratios, absolute, baseline, metadata, rss_check, repeats=args.repeats)
        print("PASS" if passed else "FAIL")
        completed = True
        return 0 if passed else 1
    except (BenchmarkError, OSError) as error:
        print(f"benchmark failed: {error}", file=sys.stderr)
        return 1
    finally:
        if completed and not args.keep_work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)
        elif not completed:
            print(f"benchmark work directory kept for inspection: {work_dir}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())

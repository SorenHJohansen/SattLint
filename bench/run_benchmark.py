"""Measure SattLint analysis on generated projects and gate within-run ratios.

The harness runs the real CLI in a subprocess so startup, project loading, and
analysis are all inside the measurement. Each repetition gets a fresh HOME and
XDG tree, so the user configuration and cache never participate.

Ratios, not absolute wall-clock times, are the merge gate on shared CI
runners. The nightly budget job runs on one fixed runner and compares absolute
medians with a 25 percent tolerance.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import sattlint

from .generate_project import FINDINGS_PER_UNIT, GeneratedProject, generate_project

Mode = Literal["cold", "warm", "no_cache"]

MODES: tuple[Mode, ...] = ("cold", "warm", "no_cache")

WARM_MODES: tuple[Mode, ...] = ("cold", "warm")

BENCH_ROOT = Path(__file__).resolve().parent

DEFAULT_BASELINE = BENCH_ROOT / "baseline.json"

#: Merge-gate ratio limits. They are deliberately loose enough for a shared
#: runner and tight enough to catch a caching or scaling regression.
RATIO_LIMITS: dict[str, float] = {
    # The warm path keeps this near 0.18; the old full-load warm path was about
    # 0.36, so 0.30 catches a lost fast path without failing on runner noise.
    "warm_over_cold": 0.30,
    "large_over_small": 6.0,
    "per_line_cost": 2.0,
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
    cold: tuple[float, ...] = ()
    warm: tuple[float, ...] = ()
    no_cache: tuple[float, ...] = ()

    def samples(self, mode: Mode) -> tuple[float, ...]:
        if mode == "cold":
            return self.cold
        if mode == "warm":
            return self.warm
        return self.no_cache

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


def _analyze_command(project_file: Path, *, no_cache: bool) -> list[str]:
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
        "--no-save",
    ]
    if no_cache:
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
        collected: dict[Mode, list[float]] = {mode: [] for mode in MODES}
        for repetition in range(repeats):
            env = _isolated_env(environment_root / spec.name / f"rep-{repetition:02d}", source_root)
            for mode in spec.modes:
                elapsed_ms, document = _run_once(
                    _analyze_command(generated.project_file, no_cache=mode == "no_cache"),
                    cwd=generated.root,
                    env=env,
                    timeout=timeout,
                )
                _assert_correct(document, generated)
                collected[mode].append(elapsed_ms)
                print(
                    f"{spec.name} rep {repetition + 1}/{repeats} {mode}: {elapsed_ms:.1f} ms",
                    file=sys.stderr,
                    flush=True,
                )
        measurements[spec.name] = ScenarioMeasurement(
            spec=spec,
            total_lines=generated.total_lines,
            timings=ModeTimings(
                cold=tuple(collected["cold"]),
                warm=tuple(collected["warm"]),
                no_cache=tuple(collected["no_cache"]),
            ),
        )
    return measurements


def _ratio(name: str, value: float, limit: float, details: Mapping[str, float]) -> RatioCheck:
    return RatioCheck(name=name, value=value, limit=limit, details=dict(sorted(details.items())))


def _ratio_checks(
    measurements: Mapping[str, ScenarioMeasurement],
    limits: Mapping[str, float],
) -> dict[str, RatioCheck]:
    for required in ("small", "large", "dense"):
        if required not in measurements:
            raise BenchmarkError(f"missing scenario {required!r}")
    small = measurements["small"]
    large = measurements["large"]
    dense = measurements["dense"]

    warm_over_cold: dict[str, float] = {}
    for name, measurement in sorted(measurements.items()):
        if not measurement.timings.samples("cold") or not measurement.timings.samples("warm"):
            continue
        warm_over_cold[name] = measurement.timings.median("warm") / measurement.timings.median("cold")
    if not warm_over_cold:
        raise BenchmarkError("no scenario has both cold and warm samples")

    large_over_small = large.timings.median("warm") / small.timings.median("warm")

    small_per_line = small.timings.median("warm") / small.total_lines
    dense_per_line = dense.timings.median("warm") / dense.total_lines
    per_line_cost = dense_per_line / small_per_line

    return {
        "warm_over_cold": _ratio(
            "warm_over_cold", max(warm_over_cold.values()), limits["warm_over_cold"], warm_over_cold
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
        for mode in MODES:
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


def _scenario_document(measurement: ScenarioMeasurement, *, include_samples: bool) -> dict[str, object]:
    document: dict[str, object] = {
        "units": measurement.spec.units,
        "lines_per_unit": measurement.spec.lines_per_unit,
        "total_lines": measurement.total_lines,
        "expected_findings": measurement.spec.units * FINDINGS_PER_UNIT,
        "medians_ms": {
            mode: round(measurement.timings.median(mode), 3) for mode in MODES if measurement.timings.samples(mode)
        },
    }
    if include_samples:
        document["samples_ms"] = {
            mode: [round(sample, 3) for sample in measurement.timings.samples(mode)]
            for mode in MODES
            if measurement.timings.samples(mode)
        }
    return document


def _document(
    measurements: Mapping[str, ScenarioMeasurement],
    ratios: Mapping[str, RatioCheck],
    config: Mapping[str, object],
    *,
    include_samples: bool,
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "config": dict(config),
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
    *,
    repeats: int,
) -> None:
    print(f"Scenario timings (median of {repeats}):")
    for name, measurement in sorted(measurements.items()):
        print(
            f"  {name}: units={measurement.spec.units} "
            f"lines/unit={measurement.spec.lines_per_unit} total_lines={measurement.total_lines}"
        )
        for mode in MODES:
            samples = measurement.timings.samples(mode)
            if not samples:
                continue
            rendered = ", ".join(f"{sample:.1f}" for sample in samples)
            print(f"    {mode:<9} {measurement.timings.median(mode):9.1f} ms  [{rendered}]")

    print("Ratio gate:")
    for name, check in sorted(ratios.items()):
        outcome = "PASS" if check.passed else "FAIL"
        print(f"  {name:<18} {check.value:8.3f}  limit {check.limit:8.3f}  {outcome}")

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
            for mode in MODES:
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
    *,
    cold: float,
    warm: float,
    no_cache: float | None = None,
) -> ScenarioMeasurement:
    return ScenarioMeasurement(
        spec=spec,
        total_lines=total_lines,
        timings=ModeTimings(
            cold=(cold,),
            warm=(warm,),
            no_cache=() if no_cache is None else (no_cache,),
        ),
    )


def _run_self_check() -> int:
    small_spec = ScenarioSpec("small", 50, 40, MODES)
    large_spec = ScenarioSpec("large", 200, 40, MODES)
    dense_spec = ScenarioSpec("dense", 50, 160, WARM_MODES)

    def measurements(*, small_warm: float, large_warm: float, dense_warm: float) -> dict[str, ScenarioMeasurement]:
        return {
            "small": _synthetic_measurement(small_spec, 2000, cold=1000.0, warm=small_warm, no_cache=450.0),
            "large": _synthetic_measurement(large_spec, 8000, cold=4000.0, warm=large_warm, no_cache=1800.0),
            "dense": _synthetic_measurement(dense_spec, 8000, cold=2000.0, warm=dense_warm),
        }

    cases = (
        ("normal", measurements(small_warm=180.0, large_warm=720.0, dense_warm=360.0), None),
        (
            "warm/cold regression",
            measurements(small_warm=1000.0, large_warm=720.0, dense_warm=360.0),
            "warm_over_cold",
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
    )
    for label, case, expected_failure in cases:
        checks = _ratio_checks(case, RATIO_LIMITS)
        failed = {name for name, check in checks.items() if not check.passed}
        if expected_failure is None:
            if failed:
                raise BenchmarkError(f"self-check {label!r} unexpectedly failed {sorted(failed)}")
        elif expected_failure not in failed:
            raise BenchmarkError(f"self-check {label!r} did not fail {expected_failure!r}")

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
    print(
        "Self-check passed: normal ratios pass; warm, size, and per-line regressions fail; generation is deterministic."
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
        }
        baseline = _load_baseline(args.baseline)
        if args.absolute_budget and baseline is None:
            raise BenchmarkError(f"--absolute-budget needs a baseline, but {args.baseline} does not exist")
        if args.update_baseline and args.max_ratio:
            raise BenchmarkError("--update-baseline cannot be combined with --max-ratio")

        measurements = _measure(
            work_dir,
            specs,
            repeats=args.repeats,
            timeout=args.timeout,
            source_root=_sattlint_source_root(),
        )
        ratios = _ratio_checks(measurements, limits)
        absolute = _absolute_checks(measurements, baseline) if args.absolute_budget and baseline is not None else []
        passed = all(check.passed for check in ratios.values()) and all(check.passed for check in absolute)

        if args.update_baseline:
            if not passed:
                raise BenchmarkError("refusing to write a baseline that fails the ratio gate")
            _write_json(args.baseline, _document(measurements, ratios, config, include_samples=False))
            print(f"baseline written to {args.baseline}")

        if args.json_out is not None:
            result = _document(measurements, ratios, config, include_samples=True)
            result["absolute_budget"] = {
                "tolerance": ABSOLUTE_TOLERANCE,
                "checks": [
                    {"name": check.name, "value": round(check.value, 3), "limit": round(check.limit, 3)}
                    for check in absolute
                ],
            }
            result["passed"] = passed
            _write_json(args.json_out, result)

        _print_report(measurements, ratios, absolute, baseline, repeats=args.repeats)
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

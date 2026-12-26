"""Measure SattLint analysis on generated projects and gate within-run ratios.

The harness runs the real CLI in a subprocess so startup, project loading, and
analysis are all inside the measurement. Each repetition gets a fresh HOME and
XDG tree, so the user configuration and cache never participate.

The modes cover the unsaved cache states (``cold``, report-warm ``warm``,
parser-cache-warm ``no_cache`` and ``refresh_ast``), the stored path
(``saved``), and a warm run after one unit's source changed (``edit``). A
stored run is the default shape of a normal run, so the harness gates it
against the unsaved warm run instead of leaving the persisted path unmeasured.

Ratios are paired per repetition and reduced by median, rather than dividing
medians from different samples. They are the merge gate on shared CI runners.
An optional local absolute comparison against a baseline you pass with
``--baseline PATH`` remains available for a single fixed machine.

The generated scenarios include the simple single-type unit template and a
parametric layered closure project with nested types, repeated instances, and
repeated plus field-prefixed parameter mappings. Structural counts are recorded
in the result JSON. A default structural fixture gate generates a large structural project with
hundreds of record and module-type definitions, thousands of contexts and
mappings, and graphics companions. It runs in CI together with analyze,
inspect modules, inspect mappings, and startup cache-readiness workloads, each
under hard RSS and wall-clock ceilings.

A separate fixture check analyzes the committed branch-heavy performance corpus
and gates three things: peak RSS against ``--max-rss-mb`` (512 MB by default),
wall time against ``--max-fixture-seconds`` (60 seconds by default), and each
analyzer's share of total analyzer time against the checked-in
``bench/analyzer_budget.json``. The fixture exercises the reset-path frontier,
and the share gate catches one analyzer that becomes slow while the rest stay
flat.

A second fixture check analyzes the committed library-only project, cold and
warm, and gates peak RSS and wall time for each run against
``--max-library-rss-mb`` (256 MB) and ``--max-library-seconds`` (30 seconds).
Its three targets are library units, so it measures the target shape whose
sequential cost was previously unmeasured.
"""

from __future__ import annotations

import argparse
import copy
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
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

import sattlint
from sattlint.analyzers.registry import get_selectable_analyzer_keys
from sattlint.cache import analysis_report_cache_generation
from sattlint.parser_api import PARSER_VERSION

from .generate_project import (
    BENCHMARK_ANALYZERS,
    FINDINGS_PER_UNIT,
    GeneratedProject,
    ParametricShape,
    StructuralCounts,
    generate_parametric_project,
    generate_project,
    unit_name,
)

if TYPE_CHECKING:
    from .post_adoption import PostAdoptionResult

Mode = Literal["cold", "warm", "no_cache", "refresh_ast", "saved", "edit"]
ShapeName = Literal["simple", "parametric"]

MODES: tuple[Mode, ...] = ("cold", "warm", "no_cache", "refresh_ast", "saved")

#: Every mode the harness collects, in reporting order. ``edit`` belongs to one
#: scenario only.
ALL_MODES: tuple[Mode, ...] = (*MODES, "edit")

WARM_MODES: tuple[Mode, ...] = ("cold", "warm")

#: Modes that run the CLI without ``--no-save``, the shape a normal user run
#: has. ``edit`` is a warm run after one unit's source changed.
PERSISTED_MODES: frozenset[Mode] = frozenset({"saved", "edit"})

BENCH_ROOT = Path(__file__).resolve().parent

#: Committed branch-heavy project used for the peak-RSS ceiling. The fixture is
#: small enough to run on every benchmark job, and its latching units reproduce
#: the path frontier that once grew into gigabytes.
FIXTURE_PROJECT = BENCH_ROOT.parent / "tests" / "fixtures" / "perf_corpus" / "perf_corpus.slproj"

#: Peak RSS ceiling for the fixture. The fixed corpus peaks near 85 MB; a
#: runaway frontier reaches gigabytes. The limit leaves room for a different
#: Python build while still failing long before the runner starts swapping.
DEFAULT_MAX_FIXTURE_RSS_MB = 512.0

#: Wall-clock ceiling for the same fixture. The fixed corpus runs in about 2.5
#: seconds; this catches a severe regression or a hang without flaking on a
#: shared runner.
DEFAULT_MAX_FIXTURE_SECONDS = 60.0

#: Committed library-only project. Its three targets are the latching library
#: units, the shape whose complete sequential cost was previously unmeasured.
LIBRARY_FIXTURE_PROJECT = BENCH_ROOT.parent / "tests" / "fixtures" / "perf_corpus" / "library_targets.slproj"

#: Peak RSS and wall-clock ceilings for the library project. The measured cold
#: run peaks near 63 MB and finishes in about 1.4 seconds; the ceilings leave
#: room for a different Python build and a busy shared runner while still
#: failing long before a runaway library frontier starts swapping.
DEFAULT_MAX_LIBRARY_RSS_MB = 256.0
DEFAULT_MAX_LIBRARY_SECONDS = 30.0

#: Default shape of the generated parametric closure scenario measured in the
#: merge gate. The shape stays small enough for shared CI while exercising
#: layered roots, nested instances, repeated mappings, and field-prefixed
#: mappings.
DEFAULT_CLOSURE_LAYERS = 2
DEFAULT_CLOSURE_UNITS_PER_LAYER = 2
DEFAULT_CLOSURE_INSTANCES_PER_UNIT = 2
DEFAULT_CLOSURE_NESTED_INSTANCES = 1
DEFAULT_CLOSURE_TYPES_PER_UNIT = 24

#: Default structural fixture shape. It generates hundreds of record and
#: module-type definitions, thousands of concrete contexts and mappings, and
#: graphics companions. The gate runs in every benchmark CI job together with
#: analyze, inspect, and startup workloads; an optional larger shape can still
#: be selected with the --large-* options for local profiling.
DEFAULT_LARGE_LAYERS = 2
DEFAULT_LARGE_UNITS_PER_LAYER = 1
DEFAULT_LARGE_INSTANCES_PER_UNIT = 4
DEFAULT_LARGE_NESTED_INSTANCES = 3
DEFAULT_LARGE_TYPES_PER_UNIT = 300
DEFAULT_LARGE_BODY_REPETITIONS = 1
DEFAULT_LARGE_GRAPHICS_COMPANIONS = 2
DEFAULT_LARGE_MAX_RSS_MB = 1024.0
DEFAULT_LARGE_MAX_SECONDS = 120.0
DEFAULT_LARGE_INSPECT_MAX_SECONDS = 45.0
DEFAULT_LARGE_STARTUP_MAX_SECONDS = 15.0
DEFAULT_LARGE_MIN_DEFINITIONS = 400
DEFAULT_LARGE_MIN_RECORD_DEFINITIONS = 400
DEFAULT_LARGE_MIN_CONTEXTS = 3000
DEFAULT_LARGE_MIN_MAPPING_LINKS = 3000
DEFAULT_LARGE_MIN_UNIQUE_LINKS = 1000
DEFAULT_LARGE_MIN_GRAPHICS_COMPANIONS = 2

#: Minimum finding counts by kind for the branch-heavy fixture. The fixture is
#: deterministic, so a zero or sharply lower count means an analyzer stopped
#: reporting on the shape the benchmark is meant to exercise. Floors leave a
#: little room for legitimate rule changes without letting the fixture decay
#: into a parse-only measurement.
FIXTURE_FINDING_FLOORS: Mapping[str, int] = {
    "dataflow.condition_always_false": 3,
    "dataflow.condition_always_true": 1,
    "dataflow.dead_overwrite": 1,
    "dataflow.unreachable_branch": 1,
    "equation.cyclomatic_complexity": 1,
    "high_fan_in_out": 4,
    "magic_number": 8,
    "module.cyclomatic_complexity": 2,
    "module.unused_type": 2,
    "never_read": 90,
    "read_only_non_const": 2,
    "step.cyclomatic_complexity": 1,
    "unused": 2,
    "unused_datatype_field": 1,
    "write_without_effect": 2,
}

#: The library fixture analyzes only the three latching units, so it has no
#: program-level fan-in or write-without-effect findings. The remaining kinds
#: still have to be present.
LIBRARY_FIXTURE_FINDING_FLOORS: Mapping[str, int] = {
    kind: floor
    for kind, floor in FIXTURE_FINDING_FLOORS.items()
    if kind not in {"high_fan_in_out", "write_without_effect"}
}

#: Per-analyzer budget file and share tolerance. A single analyzer that doubles
#: while the rest stay flat roughly doubles its share of the total analyzer
#: time, so a 1.5x share limit catches it without needing a fixed-runner
#: baseline for every analyzer.
ANALYZER_BUDGET_PATH = BENCH_ROOT / "analyzer_budget.json"
DEFAULT_ANALYZER_TOLERANCE = 1.5
MIN_GATED_ANALYZER_MS = 10.0
ANALYZER_RATIO_ALLOWANCE = 0.05

#: Merge-gate ratio limits. They are deliberately loose enough for a shared
#: runner and tight enough to catch a caching or scaling regression.
RATIO_LIMITS: dict[str, float] = {
    # The warm path keeps this near 0.18 on the report-cache short cut; 0.35
    # catches a lost fast path without failing on shared-runner noise.
    "warm_over_cold": 0.35,
    "large_over_small": 6.0,
    "per_line_cost": 2.0,
    # A stored run must not pay for the graph work the short cut avoids. The
    # measured value is near 1.15; the gate fails once the persisted path starts
    # loading targets again, which puts it above 4.
    "saved_over_unsaved": 3.0,
    # A one-unit edit must not invalidate the whole cache. The measured value
    # is near 1.4; a full reload of every target lands far above this.
    "edit_over_warm": 6.0,
    # Parser-owned per-file AST cache. The warm parser cache saves about a
    # tenth of a full load on the closure scenario, so the ratio sits near
    # 0.90. Losing the parser cache moves both ratios toward 1.0.
    "refresh_over_cold": 0.98,
    "graph_warm_over_cold": 0.98,
}

#: The optional local absolute budget allows this much growth over the baseline
#: medians before it fails.
ABSOLUTE_TOLERANCE = 0.25


class BenchmarkError(RuntimeError):
    """A measurement, correctness, or gate failure the harness reports."""


@dataclass(frozen=True, slots=True)
class ScenarioSpec:
    name: str
    units: int
    lines_per_unit: int
    modes: tuple[Mode, ...]
    shape: ShapeName = "simple"
    parametric_shape: ParametricShape | None = None


@dataclass(frozen=True, slots=True)
class CacheStats:
    """On-disk cache contents after one measured invocation."""

    ast_entries: int
    ast_bytes: int
    max_ast_payload_bytes: int
    report_entries: int
    report_bytes: int
    manifest_entries: int
    run_records: int

    def as_dict(self) -> dict[str, int]:
        return {
            "ast_entries": self.ast_entries,
            "ast_bytes": self.ast_bytes,
            "max_ast_payload_bytes": self.max_ast_payload_bytes,
            "report_entries": self.report_entries,
            "report_bytes": self.report_bytes,
            "manifest_entries": self.manifest_entries,
            "run_records": self.run_records,
        }


@dataclass(frozen=True, slots=True)
class ModeTimings:
    samples_ms: Mapping[Mode, tuple[float, ...]] = field(default_factory=dict[Mode, tuple[float, ...]])
    peak_kb: Mapping[Mode, tuple[int | None, ...]] = field(default_factory=dict[Mode, tuple[int | None, ...]])

    def samples(self, mode: Mode) -> tuple[float, ...]:
        return self.samples_ms.get(mode, ())

    def peaks(self, mode: Mode) -> tuple[int | None, ...]:
        return self.peak_kb.get(mode, ())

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
    units: int = 0
    lines_per_unit: int = 0
    structure: StructuralCounts | None = None
    cache_stats: Mapping[Mode, tuple[CacheStats, ...]] = field(default_factory=dict[Mode, tuple[CacheStats, ...]])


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
class AnalyzerBudgetEntry:
    """Baseline time share for one analyzer, independent of host speed."""

    ratio: float
    baseline_ms: float


@dataclass(frozen=True, slots=True)
class AnalyzerBudget:
    entries: Mapping[str, AnalyzerBudgetEntry]


@dataclass(frozen=True, slots=True)
class AnalyzerCheck:
    key: str
    observed_ms: float
    observed_ratio: float
    baseline_ms: float
    baseline_ratio: float
    limit_ratio: float

    @property
    def passed(self) -> bool:
        return self.observed_ms < MIN_GATED_ANALYZER_MS or self.observed_ratio <= self.limit_ratio


@dataclass(frozen=True, slots=True)
class FixtureMeasurement:
    peak_kb: int | None
    elapsed_ms: float
    analyzer_ms: Mapping[str, float]


@dataclass(frozen=True, slots=True)
class FixtureCheck:
    """RSS, wall-clock, and per-analyzer gates for the committed fixture."""

    measurement: FixtureMeasurement
    rss_limit_mb: float
    time_limit_seconds: float
    analyzer_checks: tuple[AnalyzerCheck, ...]

    @property
    def peak_mb(self) -> float | None:
        return None if self.measurement.peak_kb is None else self.measurement.peak_kb / 1024.0

    @property
    def rss_passed(self) -> bool:
        return self.peak_mb is None or self.peak_mb <= self.rss_limit_mb

    @property
    def time_passed(self) -> bool:
        return self.measurement.elapsed_ms <= self.time_limit_seconds * 1000.0

    @property
    def analyzers_passed(self) -> bool:
        return all(check.passed for check in self.analyzer_checks)

    @property
    def passed(self) -> bool:
        return self.rss_passed and self.time_passed and self.analyzers_passed


@dataclass(frozen=True, slots=True)
class LibraryRunMeasurement:
    peak_kb: int | None
    elapsed_ms: float


@dataclass(frozen=True, slots=True)
class LibraryFixtureMeasurement:
    """One cold and one warm run of the library-only project."""

    cold: LibraryRunMeasurement
    warm: LibraryRunMeasurement

    def peak_mb(self, run: LibraryRunMeasurement) -> float | None:
        return None if run.peak_kb is None else run.peak_kb / 1024.0


@dataclass(frozen=True, slots=True)
class LibraryFixtureCheck:
    """RSS and wall-clock gates for the library-only fixture, per mode."""

    measurement: LibraryFixtureMeasurement
    rss_limit_mb: float
    time_limit_seconds: float

    @property
    def runs(self) -> tuple[LibraryRunMeasurement, ...]:
        return (self.measurement.cold, self.measurement.warm)

    @property
    def rss_passed(self) -> bool:
        return all(
            peak is None or peak <= self.rss_limit_mb for peak in (self.measurement.peak_mb(run) for run in self.runs)
        )

    @property
    def time_passed(self) -> bool:
        return all(run.elapsed_ms <= self.time_limit_seconds * 1000.0 for run in self.runs)

    @property
    def passed(self) -> bool:
        return self.rss_passed and self.time_passed


LARGE_MODES: tuple[Mode, ...] = ("cold", "no_cache", "warm")


@dataclass(frozen=True, slots=True)
class LargeFixtureRun:
    peak_kb: int | None
    elapsed_ms: float
    cache_stats: CacheStats


@dataclass(frozen=True, slots=True)
class StructuralServiceRun:
    """One bounded inspect or startup command over the structural fixture."""

    peak_kb: int | None
    elapsed_ms: float
    ready: bool = True


@dataclass(frozen=True, slots=True)
class LargeFixtureCheck:
    """RSS, wall-clock, structure, and query gates for the structural fixture."""

    structure: StructuralCounts
    runs: Mapping[Mode, LargeFixtureRun]
    rss_limit_mb: float
    time_limit_seconds: float
    min_definitions: int
    min_contexts: int
    min_mapping_links: int
    min_unique_links: int
    min_record_definitions: int = 0
    min_graphics_companions: int = 0
    inspect_modules: StructuralServiceRun | None = None
    inspect_mappings: StructuralServiceRun | None = None
    startup: StructuralServiceRun | None = None
    inspect_time_limit_seconds: float = 0.0
    startup_time_limit_seconds: float = 0.0

    @property
    def ordered_runs(self) -> tuple[tuple[Mode, LargeFixtureRun], ...]:
        return tuple((mode, self.runs[mode]) for mode in LARGE_MODES if mode in self.runs)

    @property
    def service_runs(self) -> tuple[StructuralServiceRun | None, ...]:
        return (self.inspect_modules, self.inspect_mappings, self.startup)

    @property
    def structure_passed(self) -> bool:
        return (
            self.structure.targets >= 1
            and self.structure.module_type_definitions >= self.min_definitions
            and self.structure.record_definitions >= self.min_record_definitions
            and self.structure.concrete_contexts >= self.min_contexts
            and self.structure.mapping_links >= self.min_mapping_links
            and self.structure.unique_mapping_links >= self.min_unique_links
            and self.structure.graphics_companions >= self.min_graphics_companions
            and self.structure.expected_findings > 0
        )

    @property
    def rss_passed(self) -> bool:
        analyze_rss = all(
            run.peak_kb is None or run.peak_kb / 1024.0 <= self.rss_limit_mb for _mode, run in self.ordered_runs
        )
        service_rss = all(
            run is None or run.peak_kb is None or run.peak_kb / 1024.0 <= self.rss_limit_mb for run in self.service_runs
        )
        return analyze_rss and service_rss

    @property
    def time_passed(self) -> bool:
        analyze_time = all(run.elapsed_ms <= self.time_limit_seconds * 1000.0 for _mode, run in self.ordered_runs)
        inspect_time = all(
            run is None or run.elapsed_ms <= self.inspect_time_limit_seconds * 1000.0
            for run in (self.inspect_modules, self.inspect_mappings)
        )
        startup_time = self.startup is None or self.startup.elapsed_ms <= self.startup_time_limit_seconds * 1000.0
        return analyze_time and inspect_time and startup_time

    @property
    def services_present(self) -> bool:
        return (
            self.inspect_modules is not None
            and self.inspect_mappings is not None
            and self.startup is not None
            and self.startup.ready
        )

    @property
    def runs_present(self) -> bool:
        return all(mode in self.runs for mode in LARGE_MODES)

    @property
    def passed(self) -> bool:
        return (
            self.runs_present
            and self.services_present
            and self.structure_passed
            and self.rss_passed
            and self.time_passed
        )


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
    parser.add_argument(
        "--max-fixture-seconds",
        type=_positive_float,
        default=DEFAULT_MAX_FIXTURE_SECONDS,
        help="Wall-clock ceiling for the committed branch-heavy fixture.",
    )
    parser.add_argument(
        "--max-library-rss-mb",
        type=_positive_float,
        default=DEFAULT_MAX_LIBRARY_RSS_MB,
        help="Peak RSS ceiling for each run of the committed library-only fixture.",
    )
    parser.add_argument(
        "--max-library-seconds",
        type=_positive_float,
        default=DEFAULT_MAX_LIBRARY_SECONDS,
        help="Wall-clock ceiling for each run of the committed library-only fixture.",
    )
    parser.add_argument(
        "--analyzer-tolerance",
        type=_positive_float,
        default=DEFAULT_ANALYZER_TOLERANCE,
        help="Allowed growth of one analyzer's share of fixture analyzer time.",
    )
    parser.add_argument(
        "--update-analyzer-budget",
        action="store_true",
        help="Rewrite bench/analyzer_budget.json from this fixture run.",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Baseline JSON for an optional local absolute comparison.",
    )
    parser.add_argument(
        "--update-baseline",
        action="store_true",
        help="Rewrite the explicit --baseline file with this run's medians.",
    )
    parser.add_argument(
        "--absolute-budget",
        action="store_true",
        help="Also fail when a median exceeds the explicit --baseline median by the tolerance. Local only.",
    )
    parser.add_argument(
        "--allow-baseline-mismatch",
        action="store_true",
        help="Allow a baseline recorded under different metadata or config; local investigation only.",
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
    parser.add_argument(
        "--post-adoption",
        action="store_true",
        help="Also run the post-adoption parser-system benchmark scenarios.",
    )
    parser.add_argument("--closure-layers", type=_positive_int, default=DEFAULT_CLOSURE_LAYERS)
    parser.add_argument("--closure-units-per-layer", type=_positive_int, default=DEFAULT_CLOSURE_UNITS_PER_LAYER)
    parser.add_argument("--closure-instances-per-unit", type=_positive_int, default=DEFAULT_CLOSURE_INSTANCES_PER_UNIT)
    parser.add_argument("--closure-nested-instances", type=_positive_int, default=DEFAULT_CLOSURE_NESTED_INSTANCES)
    parser.add_argument("--closure-types-per-unit", type=_positive_int, default=DEFAULT_CLOSURE_TYPES_PER_UNIT)
    parser.add_argument("--large-layers", type=_positive_int, default=DEFAULT_LARGE_LAYERS)
    parser.add_argument("--large-units-per-layer", type=_positive_int, default=DEFAULT_LARGE_UNITS_PER_LAYER)
    parser.add_argument("--large-instances-per-unit", type=_positive_int, default=DEFAULT_LARGE_INSTANCES_PER_UNIT)
    parser.add_argument("--large-nested-instances", type=_positive_int, default=DEFAULT_LARGE_NESTED_INSTANCES)
    parser.add_argument("--large-types-per-unit", type=_positive_int, default=DEFAULT_LARGE_TYPES_PER_UNIT)
    parser.add_argument("--large-body-repetitions", type=_positive_int, default=DEFAULT_LARGE_BODY_REPETITIONS)
    parser.add_argument(
        "--large-graphics-companions",
        type=_positive_int,
        default=DEFAULT_LARGE_GRAPHICS_COMPANIONS,
        help="Units in the structural fixture that receive a graphics companion.",
    )
    parser.add_argument("--large-max-rss-mb", type=_positive_float, default=DEFAULT_LARGE_MAX_RSS_MB)
    parser.add_argument("--large-max-seconds", type=_positive_float, default=DEFAULT_LARGE_MAX_SECONDS)
    parser.add_argument(
        "--large-inspect-max-seconds",
        type=_positive_float,
        default=DEFAULT_LARGE_INSPECT_MAX_SECONDS,
    )
    parser.add_argument(
        "--large-startup-max-seconds",
        type=_positive_float,
        default=DEFAULT_LARGE_STARTUP_MAX_SECONDS,
    )
    return parser


def _closure_shape(args: argparse.Namespace) -> ParametricShape:
    return ParametricShape(
        layers=args.closure_layers,
        units_per_layer=args.closure_units_per_layer,
        instances_per_unit=args.closure_instances_per_unit,
        nested_instances=args.closure_nested_instances,
        types_per_unit=args.closure_types_per_unit,
    )


def _scenario_specs(args: argparse.Namespace) -> tuple[ScenarioSpec, ...]:
    if args.units_large <= args.units_small:
        raise BenchmarkError("--units-large must be greater than --units-small")
    dense_lines = args.lines_per_unit * args.dense_line_multiplier
    shape = _closure_shape(args)
    closure_units = shape.layers * shape.units_per_layer
    return (
        ScenarioSpec("small", args.units_small, args.lines_per_unit, MODES),
        ScenarioSpec("large", args.units_large, args.lines_per_unit, MODES),
        ScenarioSpec("dense", args.units_small, dense_lines, WARM_MODES),
        ScenarioSpec("closure", closure_units, 0, MODES, shape="parametric", parametric_shape=shape),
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
    elif mode == "refresh_ast":
        command.extend(["--no-cache", "--refresh-ast"])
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


def _float_field(mapping: Mapping[str, object], key: str, label: str) -> float:
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BenchmarkError(f"{label}.{key} is not a number")
    result = float(value)
    if result < 0.0:
        raise BenchmarkError(f"{label}.{key} must not be negative")
    return result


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

    if len(targets) != generated.expected_targets or observed_targets != generated.expected_targets:
        raise BenchmarkError(
            f"expected {generated.expected_targets} targets, "
            f"got {len(targets)} listed and {observed_targets} summarized"
        )
    failures = document.get("failures")
    if isinstance(failures, list) and cast(list[object], failures):
        raise BenchmarkError(f"analysis reported {len(cast(list[object], failures))} target failures")
    if "status" in document and document.get("status") != "ok":
        raise BenchmarkError(f"analysis status was {document.get('status')!r}, expected 'ok'")
    completeness = summary.get("completeness")
    if isinstance(completeness, dict):
        failed = cast(dict[object, object], completeness).get("failed")
        if isinstance(failed, list) and cast(list[object], failed):
            raise BenchmarkError(f"analysis completeness reported failed targets: {failed!r}")
    if generated.shape == "parametric":
        if observed_findings < generated.expected_findings:
            raise BenchmarkError(
                f"expected at least {generated.expected_findings} findings for the parametric shape, "
                f"got {observed_findings} total in {dict(by_kind)}"
            )
        if not by_kind:
            raise BenchmarkError("expected the parametric shape to report findings, got an empty by_kind map")
        return

    never_read = _int_field(by_kind, "never_read", "summary.by_kind")
    unused_type = _int_field(by_kind, "module.unused_type", "summary.by_kind")
    write_without_effect = _int_field(by_kind, "write_without_effect", "summary.by_kind")
    if (
        observed_findings != generated.expected_findings
        or never_read != generated.expected_targets
        or unused_type != generated.expected_targets
        or write_without_effect != generated.expected_targets
    ):
        raise BenchmarkError(
            f"expected {generated.expected_findings} findings "
            f"({generated.expected_targets} never-read, {generated.expected_targets} unused-type, "
            f"{generated.expected_targets} write-without-effect), "
            f"got {observed_findings} total, {never_read} never-read, "
            f"{unused_type} unused-type, {write_without_effect} write-without-effect"
        )
    if set(by_kind) != {"never_read", "module.unused_type", "write_without_effect"}:
        raise BenchmarkError(
            f"expected only never-read, unused-type, and write-without-effect findings, got {sorted(by_kind)}"
        )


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


def _run_capped_command(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
) -> tuple[int | None, float, str, str]:
    """Run one command, returning peak RSS in kilobytes, wall time, stdout, stderr.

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
                    raise BenchmarkError(f"command timed out after {timeout:.0f} seconds: {' '.join(command)}")
                time.sleep(0.02)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = stdout_file.read().decode("utf-8", "replace")
        stderr = stderr_file.read().decode("utf-8", "replace")

    if process.returncode != 0:
        tail = "\n".join((stderr or stdout).strip().splitlines()[-8:])
        raise BenchmarkError(f"command exited {process.returncode}:\n{tail}")
    return (peak_kb if sampled else None), elapsed_ms, stdout, stderr


def _run_with_rss(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
) -> tuple[int | None, float, Mapping[str, object]]:
    """Run one analysis, returning peak RSS in kilobytes, wall time, and JSON output."""
    peak_kb, elapsed_ms, stdout, _stderr = _run_capped_command(command, cwd=cwd, env=env, timeout=timeout)
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise BenchmarkError("analysis output was not JSON") from error
    return peak_kb, elapsed_ms, _mapping(payload, "analysis output")


def _cache_stats(env: Mapping[str, str]) -> CacheStats:
    """Summarize active cache artifacts left in an isolated environment.

    Only the parser's per-file AST cache and the current report-cache
    generation are counted. A stale report generation from another build is
    prunable storage, not part of this run's working set.
    """
    cache_root = Path(env["XDG_CACHE_HOME"]) / "sattlint"
    parser_cache_root = cache_root / "file_ast"
    ast_payloads = sorted(parser_cache_root.glob("*.pickle")) if parser_cache_root.is_dir() else []
    ast_sizes = [path.stat().st_size for path in ast_payloads]
    active_report_root = cache_root / "analysis_reports" / analysis_report_cache_generation()
    report_payloads = sorted(active_report_root.glob("*.pickle")) if active_report_root.is_dir() else []
    report_sizes = [path.stat().st_size for path in report_payloads]
    manifests = sorted(active_report_root.glob("*.manifest.json")) if active_report_root.is_dir() else []
    runs_root = cache_root / "runs"
    run_records = sorted(runs_root.glob("*.json")) if runs_root.is_dir() else []
    return CacheStats(
        ast_entries=len(ast_payloads),
        ast_bytes=sum(ast_sizes),
        max_ast_payload_bytes=max(ast_sizes, default=0),
        report_entries=len(report_payloads),
        report_bytes=sum(report_sizes),
        manifest_entries=len(manifests),
        run_records=len(run_records),
    )


def _load_analyzer_budget(path: Path) -> AnalyzerBudget:
    if not path.is_file():
        raise BenchmarkError(f"analyzer budget is missing: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise BenchmarkError(f"cannot read analyzer budget {path}: {error}") from error
    document = _mapping(payload, str(path))
    if document.get("schema_version") != 1:
        raise BenchmarkError(f"unsupported analyzer budget schema in {path}")
    raw_entries = _mapping(document.get("analyzers"), "analyzer_budget.analyzers")
    entries: dict[str, AnalyzerBudgetEntry] = {}
    for key, raw_entry in raw_entries.items():
        label = f"analyzer_budget.analyzers.{key}"
        entry = _mapping(raw_entry, label)
        entries[key] = AnalyzerBudgetEntry(
            ratio=_float_field(entry, "ratio", label),
            baseline_ms=_float_field(entry, "ms", label),
        )
    return AnalyzerBudget(entries=entries)


def _write_analyzer_budget(
    path: Path,
    analyzer_ms: Mapping[str, float],
    *,
    known_keys: Sequence[str],
) -> None:
    total = sum(max(value, 0.0) for value in analyzer_ms.values())
    if total <= 0.0:
        raise BenchmarkError("the fixture reported no analyzer time to record")
    entries: dict[str, object] = {}
    for key in sorted(known_keys):
        value = max(analyzer_ms.get(key, 0.0), 0.0)
        other = total - value
        entries[key] = {
            "ratio": round(value / other, 6) if other > 0.0 else 0.0,
            "ms": round(value, 3),
        }
    _write_json(path, {"schema_version": 1, "analyzers": entries})


def _project_list(project: Path, key: str) -> tuple[str, ...]:
    """The string entries of one project-file list, with a missing list reported."""
    document = tomllib.loads(project.read_text(encoding="utf-8"))
    raw_values = document.get(key)
    if not isinstance(raw_values, list):
        raise BenchmarkError(f"{project} has no {key} list")
    return tuple(item for item in cast(list[object], raw_values) if isinstance(item, str))


def _fixture_project_analyzers() -> tuple[str, ...]:
    return _project_list(FIXTURE_PROJECT, "analyzers")


def _check_analyzer_coverage(budget: AnalyzerBudget | None) -> None:
    registered = set(get_selectable_analyzer_keys())
    groups: list[tuple[str, set[str]]] = [
        ("bench/generate_project.py BENCHMARK_ANALYZERS", set(BENCHMARK_ANALYZERS)),
        ("the fixture project", set(_fixture_project_analyzers())),
        ("the library fixture project", set(_project_list(LIBRARY_FIXTURE_PROJECT, "analyzers"))),
    ]
    if budget is not None:
        groups.append(("bench/analyzer_budget.json", set(budget.entries)))
    for label, keys in groups:
        missing = sorted(registered - keys)
        unknown = sorted(keys - registered)
        if missing or unknown:
            raise BenchmarkError(
                f"{label} does not match the analyzer registry; "
                f"missing {missing}, unknown {unknown}. "
                "Update the list and run --update-analyzer-budget."
            )


def _read_analyzer_totals(path: Path) -> dict[str, float]:
    if not path.is_file():
        raise BenchmarkError(f"the fixture profiling log is missing: {path}")
    totals: dict[str, float] = {}
    checks_events = 0
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            raw_event = json.loads(line)
        except json.JSONDecodeError as error:
            raise BenchmarkError(f"invalid profile event at {path}:{line_number}") from error
        if not isinstance(raw_event, dict):
            continue
        event = cast(dict[str, object], raw_event)
        if event.get("operation") != "checks":
            continue
        payload = _mapping(event.get("payload"), f"profile event {line_number}")
        timings = _mapping(payload.get("analyzer_timings_ms"), f"profile event {line_number} analyzer timings")
        for key, value in timings.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            totals[key] = totals.get(key, 0.0) + float(value)
        checks_events += 1
    if checks_events == 0:
        raise BenchmarkError(f"the fixture profile log has no checks events: {path}")
    return totals


def _fixture_check(
    measurement: FixtureMeasurement,
    budget: AnalyzerBudget,
    *,
    rss_limit_mb: float,
    time_limit_seconds: float,
    tolerance: float,
) -> FixtureCheck:
    total = sum(max(value, 0.0) for value in measurement.analyzer_ms.values())
    checks: list[AnalyzerCheck] = []
    for key in sorted(set(budget.entries) | set(measurement.analyzer_ms)):
        observed_ms = measurement.analyzer_ms.get(key, 0.0)
        other_ms = total - observed_ms
        observed_ratio = observed_ms / other_ms if other_ms > 0.0 else 0.0
        entry = budget.entries.get(key)
        baseline_ms = 0.0 if entry is None else entry.baseline_ms
        baseline_ratio = 0.0 if entry is None else entry.ratio
        checks.append(
            AnalyzerCheck(
                key=key,
                observed_ms=round(observed_ms, 3),
                observed_ratio=round(observed_ratio, 6),
                baseline_ms=baseline_ms,
                baseline_ratio=baseline_ratio,
                limit_ratio=round(baseline_ratio * tolerance + ANALYZER_RATIO_ALLOWANCE, 6),
            )
        )
    return FixtureCheck(
        measurement=measurement,
        rss_limit_mb=rss_limit_mb,
        time_limit_seconds=time_limit_seconds,
        analyzer_checks=tuple(checks),
    )


def _assert_fixture_targets(
    document: Mapping[str, object],
    expected_targets: int,
    label: str,
    finding_floors: Mapping[str, int],
) -> None:
    """Fail unless the document is a complete analysis with the expected findings."""
    if document.get("command") != "analyze":
        raise BenchmarkError(f"unexpected command in {label} output: {document.get('command')!r}")
    summary = _mapping(document.get("summary"), "summary")
    observed_targets = _int_field(summary, "targets", "summary")
    if observed_targets != expected_targets:
        raise BenchmarkError(f"{label} analyzed {observed_targets} targets, expected {expected_targets}")
    failures = document.get("failures")
    if isinstance(failures, list) and cast(list[object], failures):
        raise BenchmarkError(f"{label} analysis reported {len(cast(list[object], failures))} target failures")

    observed_findings = _int_field(summary, "findings", "summary")
    by_kind = _mapping(summary.get("by_kind"), "summary.by_kind")
    shortfalls: list[str] = []
    total_floor = sum(finding_floors.values())
    if observed_findings < total_floor:
        shortfalls.append(f"total {observed_findings} (floor {total_floor})")
    for kind, floor in sorted(finding_floors.items()):
        observed = _int_field(by_kind, kind, "summary.by_kind")
        if observed < floor:
            shortfalls.append(f"{kind} {observed} (floor {floor})")
    if shortfalls:
        raise BenchmarkError(f"{label} findings fell below the pinned floors: " + "; ".join(shortfalls))


def _measure_fixture(
    work_dir: Path,
    *,
    timeout: float,
    time_limit_seconds: float,
    source_root: Path,
) -> tuple[FixtureMeasurement, Path]:
    """Analyze the committed branch-heavy fixture with profiling enabled."""
    if not FIXTURE_PROJECT.is_file():
        raise BenchmarkError(f"the fixture project is missing: {FIXTURE_PROJECT}")
    target_count = len(_project_list(FIXTURE_PROJECT, "analyzed_programs_and_libraries"))
    if target_count == 0:
        raise BenchmarkError(f"the fixture project has no targets: {FIXTURE_PROJECT}")

    env = _isolated_env(work_dir / "fixture-env", source_root)
    env["SATTLINT_PROFILE_ANALYZERS"] = "1"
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
    hard_timeout = min(timeout, time_limit_seconds + 5.0)
    peak_kb, elapsed_ms, document = _run_with_rss(command, cwd=FIXTURE_PROJECT.parent, env=env, timeout=hard_timeout)
    _assert_fixture_targets(document, target_count, "the fixture", FIXTURE_FINDING_FLOORS)
    profile_log = Path(env["XDG_CACHE_HOME"]) / "sattlint" / "profile" / "profile.jsonl"
    analyzer_ms = _read_analyzer_totals(profile_log)
    return (
        FixtureMeasurement(peak_kb=peak_kb, elapsed_ms=elapsed_ms, analyzer_ms=analyzer_ms),
        profile_log,
    )


def _run_fixture_check(
    args: argparse.Namespace,
    work_dir: Path,
    *,
    source_root: Path,
) -> FixtureCheck:
    """Measure the fixture, optionally refresh its budget, and evaluate every gate."""
    budget = None if args.update_analyzer_budget else _load_analyzer_budget(ANALYZER_BUDGET_PATH)
    _check_analyzer_coverage(budget)
    measurement, _profile_log = _measure_fixture(
        work_dir,
        timeout=args.timeout,
        time_limit_seconds=args.max_fixture_seconds,
        source_root=source_root,
    )
    if args.update_analyzer_budget:
        _write_analyzer_budget(
            ANALYZER_BUDGET_PATH,
            measurement.analyzer_ms,
            known_keys=get_selectable_analyzer_keys(),
        )
        budget = _load_analyzer_budget(ANALYZER_BUDGET_PATH)
        _check_analyzer_coverage(budget)
        print(f"analyzer budget written to {ANALYZER_BUDGET_PATH}")
    if budget is None:
        raise BenchmarkError("the analyzer budget is unavailable")
    return _fixture_check(
        measurement,
        budget,
        rss_limit_mb=args.max_rss_mb,
        time_limit_seconds=args.max_fixture_seconds,
        tolerance=args.analyzer_tolerance,
    )


def _measure_library_fixture(
    work_dir: Path,
    *,
    timeout: float,
    source_root: Path,
) -> LibraryFixtureMeasurement:
    """Analyze the library-only fixture once cold and once warm."""
    if not LIBRARY_FIXTURE_PROJECT.is_file():
        raise BenchmarkError(f"the library fixture project is missing: {LIBRARY_FIXTURE_PROJECT}")
    target_count = len(_project_list(LIBRARY_FIXTURE_PROJECT, "analyzed_programs_and_libraries"))
    if target_count == 0:
        raise BenchmarkError(f"the library fixture project has no targets: {LIBRARY_FIXTURE_PROJECT}")

    env = _isolated_env(work_dir / "library-env", source_root)
    runs: dict[Mode, LibraryRunMeasurement] = {}
    for mode in WARM_MODES:
        peak_kb, elapsed_ms, document = _run_with_rss(
            _analyze_command(LIBRARY_FIXTURE_PROJECT, mode),
            cwd=LIBRARY_FIXTURE_PROJECT.parent,
            env=env,
            timeout=timeout,
        )
        _assert_fixture_targets(
            document,
            target_count,
            f"the library fixture {mode} run",
            LIBRARY_FIXTURE_FINDING_FLOORS,
        )
        runs[mode] = LibraryRunMeasurement(peak_kb=peak_kb, elapsed_ms=elapsed_ms)
    return LibraryFixtureMeasurement(cold=runs["cold"], warm=runs["warm"])


def _library_fixture_check(
    measurement: LibraryFixtureMeasurement,
    *,
    rss_limit_mb: float,
    time_limit_seconds: float,
) -> LibraryFixtureCheck:
    return LibraryFixtureCheck(
        measurement=measurement,
        rss_limit_mb=rss_limit_mb,
        time_limit_seconds=time_limit_seconds,
    )


def _run_library_fixture_check(
    args: argparse.Namespace,
    work_dir: Path,
    *,
    source_root: Path,
) -> LibraryFixtureCheck:
    """Measure the library-only fixture and evaluate its RSS and time gates."""
    measurement = _measure_library_fixture(work_dir, timeout=args.timeout, source_root=source_root)
    return _library_fixture_check(
        measurement,
        rss_limit_mb=args.max_library_rss_mb,
        time_limit_seconds=args.max_library_seconds,
    )


def _large_fixture_shape(args: argparse.Namespace) -> ParametricShape:
    return ParametricShape(
        layers=args.large_layers,
        units_per_layer=args.large_units_per_layer,
        instances_per_unit=args.large_instances_per_unit,
        nested_instances=args.large_nested_instances,
        body_repetitions=args.large_body_repetitions,
        types_per_unit=args.large_types_per_unit,
        graphics_companions=args.large_graphics_companions,
    )


def _structural_target(shape: ParametricShape) -> str:
    return f"Layer{shape.layers - 1}Unit0"


def _assert_inspect_output(
    payload: Mapping[str, object],
    *,
    command: str,
    target: str,
    minimum_count: int,
) -> None:
    if payload.get("command") != command:
        raise BenchmarkError(f"unexpected inspect command in output: {payload.get('command')!r}")
    if payload.get("target") != target:
        raise BenchmarkError(f"inspect target was {payload.get('target')!r}, expected {target!r}")
    records = payload.get("records")
    if not isinstance(records, list):
        raise BenchmarkError(f"{command} records must be a JSON array")
    count = _int_field(payload, "count", command)
    if count != len(cast(list[object], records)):
        raise BenchmarkError(f"{command} count {count} does not match {len(cast(list[object], records))} records")
    if count < minimum_count:
        raise BenchmarkError(f"{command} returned {count} records, expected at least {minimum_count}")


def _startup_probe_script() -> str:
    return """\
import json
import sys
from pathlib import Path

from sattlint.application import project as project_application
from sattlint.cli._project import effective_project_config, resolve_project_file

loaded = []
lines = []
cfg = effective_project_config(resolve_project_file(str(Path(sys.argv[1]).resolve())), quiet=True)

def fail_load(*_args, **kwargs):
    loaded.append(kwargs.get("target_name"))
    raise RuntimeError("project open must not eagerly load targets")

project_application.load_project = fail_load
diagnostics = project_application.startup_cache_diagnostics(cfg)
lines.append(diagnostics.format_line())
print(json.dumps({
    "ok": diagnostics.refresh_ast_ran is False,
    "loaded": loaded,
    "lines": lines,
    "parser_cache_enabled": diagnostics.parser_cache.enabled,
    "parser_cache_identity": diagnostics.parser_cache.identity_digest,
}))
"""


def _measure_large_fixture(
    work_dir: Path,
    args: argparse.Namespace,
    *,
    source_root: Path,
) -> LargeFixtureCheck:
    """Generate and measure the default structural fixture."""
    shape = _large_fixture_shape(args)
    generated = generate_parametric_project(
        work_dir / "large" / "project",
        shape=shape,
    )
    env = _isolated_env(work_dir / "large" / "env", source_root)
    runs: dict[Mode, LargeFixtureRun] = {}
    for mode in LARGE_MODES:
        peak_kb, elapsed_ms, document = _run_with_rss(
            _analyze_command(generated.project_file, mode),
            cwd=generated.root,
            env=env,
            timeout=args.large_max_seconds,
        )
        _assert_correct(document, generated)
        runs[mode] = LargeFixtureRun(
            peak_kb=peak_kb,
            elapsed_ms=elapsed_ms,
            cache_stats=_cache_stats(env),
        )
        print(
            f"large {mode}: {elapsed_ms:.1f} ms" + ("" if peak_kb is None else f" peak {peak_kb / 1024.0:.1f} MB"),
            file=sys.stderr,
            flush=True,
        )

    target = _structural_target(shape)
    inspect_runs: dict[str, StructuralServiceRun] = {}
    minimums = {
        "modules": max(1, generated.structure.concrete_contexts // 2),
        "mappings": max(1, generated.structure.mapping_links // 2),
    }
    for subcommand in ("modules", "mappings"):
        peak_kb, elapsed_ms, stdout, _stderr = _run_capped_command(
            [
                sys.executable,
                "-m",
                "sattlint",
                "inspect",
                subcommand,
                "--project",
                str(generated.project_file),
                "--target",
                target,
                "--format",
                "json",
                "--quiet",
            ],
            cwd=generated.root,
            env=env,
            timeout=args.large_inspect_max_seconds,
        )
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as error:
            raise BenchmarkError(f"inspect {subcommand} output was not JSON") from error
        inspect_payload = _mapping(payload, f"inspect {subcommand} output")
        _assert_inspect_output(
            inspect_payload,
            command=f"inspect {subcommand}",
            target=target,
            minimum_count=minimums[subcommand],
        )
        inspect_runs[subcommand] = StructuralServiceRun(peak_kb=peak_kb, elapsed_ms=elapsed_ms)
        print(
            f"large inspect {subcommand}: {elapsed_ms:.1f} ms"
            + ("" if peak_kb is None else f" peak {peak_kb / 1024.0:.1f} MB"),
            file=sys.stderr,
            flush=True,
        )

    peak_kb, elapsed_ms, stdout, _stderr = _run_capped_command(
        [sys.executable, "-c", _startup_probe_script(), str(generated.project_file)],
        cwd=generated.root,
        env=env,
        timeout=args.large_startup_max_seconds,
    )
    try:
        startup_payload = _mapping(json.loads(stdout), "startup probe output")
    except json.JSONDecodeError as error:
        raise BenchmarkError("startup probe output was not JSON") from error
    startup_ready = bool(startup_payload.get("ok")) and not startup_payload.get("loaded")
    startup_run = StructuralServiceRun(peak_kb=peak_kb, elapsed_ms=elapsed_ms, ready=startup_ready)
    print(
        f"large startup: {elapsed_ms:.1f} ms"
        + ("" if peak_kb is None else f" peak {peak_kb / 1024.0:.1f} MB")
        + f" ready={startup_ready}",
        file=sys.stderr,
        flush=True,
    )

    return _large_fixture_check(
        generated.structure,
        runs,
        rss_limit_mb=args.large_max_rss_mb,
        time_limit_seconds=args.large_max_seconds,
        min_definitions=DEFAULT_LARGE_MIN_DEFINITIONS,
        min_contexts=DEFAULT_LARGE_MIN_CONTEXTS,
        min_mapping_links=DEFAULT_LARGE_MIN_MAPPING_LINKS,
        min_unique_links=DEFAULT_LARGE_MIN_UNIQUE_LINKS,
        min_record_definitions=DEFAULT_LARGE_MIN_RECORD_DEFINITIONS,
        min_graphics_companions=DEFAULT_LARGE_MIN_GRAPHICS_COMPANIONS,
        inspect_modules=inspect_runs["modules"],
        inspect_mappings=inspect_runs["mappings"],
        startup=startup_run,
        inspect_time_limit_seconds=args.large_inspect_max_seconds,
        startup_time_limit_seconds=args.large_startup_max_seconds,
    )


def _large_fixture_check(
    structure: StructuralCounts,
    runs: Mapping[Mode, LargeFixtureRun],
    *,
    rss_limit_mb: float,
    time_limit_seconds: float,
    min_definitions: int,
    min_contexts: int,
    min_mapping_links: int,
    min_unique_links: int,
    min_record_definitions: int = 0,
    min_graphics_companions: int = 0,
    inspect_modules: StructuralServiceRun | None = None,
    inspect_mappings: StructuralServiceRun | None = None,
    startup: StructuralServiceRun | None = None,
    inspect_time_limit_seconds: float = 0.0,
    startup_time_limit_seconds: float = 0.0,
) -> LargeFixtureCheck:
    return LargeFixtureCheck(
        structure=structure,
        runs=dict(runs),
        rss_limit_mb=rss_limit_mb,
        time_limit_seconds=time_limit_seconds,
        min_definitions=min_definitions,
        min_contexts=min_contexts,
        min_mapping_links=min_mapping_links,
        min_unique_links=min_unique_links,
        min_record_definitions=min_record_definitions,
        min_graphics_companions=min_graphics_companions,
        inspect_modules=inspect_modules,
        inspect_mappings=inspect_mappings,
        startup=startup,
        inspect_time_limit_seconds=inspect_time_limit_seconds,
        startup_time_limit_seconds=startup_time_limit_seconds,
    )


def _run_large_fixture_check(
    args: argparse.Namespace,
    work_dir: Path,
    *,
    source_root: Path,
) -> LargeFixtureCheck:
    return _measure_large_fixture(work_dir, args, source_root=source_root)


#: Appended to one unit's body for the edit scenario. It reads and writes the
#: variable the generated body already uses and has no literal, so the unit
#: keeps its findings and the correctness assertion stays valid.
EDIT_STATEMENT = "      Acc = Acc + Acc;"


def edit_one_unit(generated: GeneratedProject) -> None:
    """Change exactly one generated unit's source in place."""
    target = generated.root / generated.edit_relative_path
    text = target.read_text(encoding="utf-8")
    marker = generated.edit_marker
    if marker not in text:
        raise BenchmarkError("the generated unit is missing the line the edit scenario changes")
    target.write_text(
        text.replace(marker, f"{generated.edit_statement}\n{marker}", 1),
        encoding="utf-8",
        newline="\n",
    )


def _measure_mode(
    generated: GeneratedProject,
    mode: Mode,
    *,
    env: Mapping[str, str],
    timeout: float,
) -> tuple[int | None, float, Mapping[str, object]]:
    """Measure one mode, priming the cache state that mode describes.

    ``cold`` is the first run in a fresh tree. ``warm`` reuses the reports,
    ``no_cache`` reuses the parser per-file cache with report reuse bypassed,
    and ``refresh_ast`` reuses the parser cache while bypassing the
    cached-target shortcut and report reuse. The persisted modes prime
    themselves: the first stored run in a tree also writes the run record and
    the navigation tree, so only the following one is the steady state being
    measured.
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
    return _run_with_rss(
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
        if spec.shape == "parametric":
            generated = generate_parametric_project(
                projects / spec.name,
                shape=spec.parametric_shape,
            )
        else:
            generated = generate_project(
                projects / spec.name,
                units=spec.units,
                lines_per_unit=spec.lines_per_unit,
            )
        collected: dict[Mode, list[float]] = {}
        collected_peaks: dict[Mode, list[int | None]] = {}
        collected_cache: dict[Mode, list[CacheStats]] = defaultdict(list)
        for repetition in range(repeats):
            env = _isolated_env(environment_root / spec.name / f"rep-{repetition:02d}", source_root)
            for mode in spec.modes:
                peak_kb, elapsed_ms, document = _measure_mode(generated, mode, env=env, timeout=timeout)
                _assert_correct(document, generated)
                collected.setdefault(mode, []).append(elapsed_ms)
                collected_peaks.setdefault(mode, []).append(peak_kb)
                collected_cache[mode].append(_cache_stats(env))
                print(
                    f"{spec.name} rep {repetition + 1}/{repeats} {mode}: {elapsed_ms:.1f} ms",
                    file=sys.stderr,
                    flush=True,
                )
        measurements[spec.name] = ScenarioMeasurement(
            spec=spec,
            total_lines=generated.total_lines,
            timings=ModeTimings(
                samples_ms={mode: tuple(samples) for mode, samples in collected.items()},
                peak_kb={mode: tuple(peaks) for mode, peaks in collected_peaks.items()},
            ),
            units=generated.units,
            lines_per_unit=generated.lines_per_unit,
            structure=generated.structure,
            cache_stats={mode: tuple(stats) for mode, stats in collected_cache.items()},
        )
    return measurements


def _ratio(name: str, value: float, limit: float, details: Mapping[str, float]) -> RatioCheck:
    return RatioCheck(name=name, value=value, limit=limit, details=dict(sorted(details.items())))


def _paired_ratio_samples(
    numerator: Sequence[float],
    denominator: Sequence[float],
    *,
    label: str,
) -> list[float]:
    if len(numerator) != len(denominator):
        raise BenchmarkError(
            f"cannot pair {label}: {len(numerator)} numerator samples against {len(denominator)} denominator samples"
        )
    ratios: list[float] = []
    for num, den in zip(numerator, denominator, strict=True):
        if den <= 0.0:
            raise BenchmarkError(f"cannot pair {label}: non-positive denominator sample {den!r}")
        ratios.append(num / den)
    return ratios


def _paired_mode_ratio(measurement: ScenarioMeasurement, numerator: Mode, denominator: Mode) -> float | None:
    numerator_samples = measurement.timings.samples(numerator)
    denominator_samples = measurement.timings.samples(denominator)
    if not numerator_samples or not denominator_samples:
        return None
    ratios = _paired_ratio_samples(
        numerator_samples,
        denominator_samples,
        label=f"{measurement.spec.name}.{numerator}/{denominator}",
    )
    return float(statistics.median(ratios))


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

    def paired_across_scenarios(numerator: Mode, denominator: Mode, label: str) -> dict[str, float]:
        details: dict[str, float] = {}
        for name, measurement in sorted(measurements.items()):
            ratio = _paired_mode_ratio(measurement, numerator, denominator)
            if ratio is not None:
                details[name] = ratio
        if not details:
            raise BenchmarkError(f"no scenario has both {numerator} and {denominator} samples for {label}")
        return details

    warm_over_cold = paired_across_scenarios("warm", "cold", "warm_over_cold")
    saved_over_unsaved = paired_across_scenarios("saved", "warm", "saved_over_unsaved")
    refresh_over_cold = paired_across_scenarios("refresh_ast", "cold", "refresh_over_cold")
    graph_warm_over_cold = paired_across_scenarios("no_cache", "cold", "graph_warm_over_cold")

    large_warm_samples = large.timings.samples("warm")
    small_warm_samples = small.timings.samples("warm")
    large_over_small = float(
        statistics.median(_paired_ratio_samples(large_warm_samples, small_warm_samples, label="large.warm/small.warm"))
    )

    dense_warm_samples = dense.timings.samples("warm")
    small_per_line_factor = dense.total_lines / small.total_lines
    per_line_ratios = [
        ratio / small_per_line_factor
        for ratio in _paired_ratio_samples(dense_warm_samples, small_warm_samples, label="dense.warm/small.warm")
    ]
    per_line_cost = float(statistics.median(per_line_ratios))

    edit_over_warm = float(
        statistics.median(
            _paired_ratio_samples(
                edit.timings.samples("edit"),
                small_warm_samples,
                label="edit/small.warm",
            )
        )
    )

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
        "refresh_over_cold": _ratio(
            "refresh_over_cold", max(refresh_over_cold.values()), limits["refresh_over_cold"], refresh_over_cold
        ),
        "graph_warm_over_cold": _ratio(
            "graph_warm_over_cold",
            max(graph_warm_over_cold.values()),
            limits["graph_warm_over_cold"],
            graph_warm_over_cold,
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


_BASELINE_IDENTITY_FIELDS: tuple[str, ...] = ("python_version", "parser_version", "sattlint_version")
_BASELINE_HOST_FIELDS: tuple[str, ...] = ("machine", "cpu_count")
_BASELINE_CONFIG_FIELDS: tuple[str, ...] = (
    "units_small",
    "units_large",
    "lines_per_unit",
    "dense_line_multiplier",
    "repeats",
    "closure_layers",
    "closure_units_per_layer",
    "closure_instances_per_unit",
    "closure_nested_instances",
    "closure_types_per_unit",
)


def _baseline_mismatches(
    baseline: Mapping[str, object],
    *,
    metadata: Mapping[str, object],
    config: Mapping[str, object],
) -> list[str]:
    """Metadata and config differences that make a baseline incomparable."""
    problems: list[str] = []
    baseline_metadata = _mapping(baseline.get("metadata"), "baseline.metadata")
    for key in _BASELINE_IDENTITY_FIELDS:
        expected = baseline_metadata.get(key)
        current = metadata.get(key)
        if expected != current:
            problems.append(f"{key}: baseline {expected!r}, current {current!r}")
    baseline_host = _mapping(baseline_metadata.get("host"), "baseline.metadata.host")
    current_host = _mapping(metadata.get("host"), "metadata.host")
    for key in _BASELINE_HOST_FIELDS:
        expected = baseline_host.get(key)
        current = current_host.get(key)
        if expected != current:
            problems.append(f"host.{key}: baseline {expected!r}, current {current!r}")
    baseline_config = _mapping(baseline.get("config"), "baseline.config")
    for key in _BASELINE_CONFIG_FIELDS:
        expected = baseline_config.get(key)
        current = config.get(key)
        if expected != current:
            problems.append(f"config.{key}: baseline {expected!r}, current {current!r}")
    return problems


def _absolute_checks(
    measurements: Mapping[str, ScenarioMeasurement],
    baseline: Mapping[str, object],
    *,
    metadata: Mapping[str, object],
    config: Mapping[str, object],
    allow_mismatch: bool,
) -> list[GateCheck]:
    mismatches = _baseline_mismatches(baseline, metadata=metadata, config=config)
    if mismatches and not allow_mismatch:
        raise BenchmarkError(
            "baseline metadata does not match this run: "
            + "; ".join(mismatches)
            + ". Regenerate the baseline with --update-baseline, "
            "or pass --allow-baseline-mismatch for a local check."
        )
    baseline_scenarios = _mapping(baseline.get("scenarios"), "baseline.scenarios")
    checks: list[GateCheck] = []
    for name, measurement in sorted(measurements.items()):
        raw_scenario = baseline_scenarios.get(name)
        if raw_scenario is None:
            raise BenchmarkError(f"baseline has no scenario {name!r}; regenerate the baseline with --update-baseline")
        scenario = _mapping(raw_scenario, f"baseline.scenarios.{name}")
        medians = _mapping(scenario.get("medians_ms"), f"baseline.scenarios.{name}.medians_ms")
        for mode in ALL_MODES:
            if not measurement.timings.samples(mode):
                continue
            raw_baseline = medians.get(mode)
            if isinstance(raw_baseline, bool) or not isinstance(raw_baseline, (int, float)):
                raise BenchmarkError(
                    f"baseline has no numeric {mode} median for scenario {name!r}; "
                    "regenerate the baseline with --update-baseline"
                )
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
    "cold": "first cache-enabled unsaved run in the fresh tree",
    "warm": "second unsaved run in the same tree, report cache reusable",
    "no_cache": "--no-cache after cold: warm parser cache, report reuse bypassed",
    "refresh_ast": "--no-cache --refresh-ast after cold: warm parser cache, cached-target shortcut bypassed",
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
        "peak_kb": {
            name: {mode: list(peaks) for mode, peaks in sorted(measurement.timings.peak_kb.items())}
            for name, measurement in sorted(measurements.items())
        },
    }


def _scenario_document(measurement: ScenarioMeasurement, *, include_samples: bool) -> dict[str, object]:
    units = measurement.units or measurement.spec.units
    lines_per_unit = measurement.lines_per_unit or measurement.spec.lines_per_unit
    expected_findings = (
        measurement.structure.expected_findings if measurement.structure is not None else units * FINDINGS_PER_UNIT
    )
    document: dict[str, object] = {
        "shape": measurement.spec.shape,
        "units": units,
        "lines_per_unit": lines_per_unit,
        "total_lines": measurement.total_lines,
        "expected_findings": expected_findings,
        "medians_ms": {
            mode: round(measurement.timings.median(mode), 3) for mode in ALL_MODES if measurement.timings.samples(mode)
        },
        "peak_kb": {
            mode: list(measurement.timings.peaks(mode)) for mode in ALL_MODES if measurement.timings.peaks(mode)
        },
    }
    if measurement.structure is not None:
        document["structural_counts"] = measurement.structure.as_dict()
    if measurement.cache_stats:
        document["cache_stats"] = {
            mode: [stats.as_dict() for stats in stats_samples]
            for mode, stats_samples in sorted(measurement.cache_stats.items())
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
    fixture_check: FixtureCheck | None,
    library_check: LibraryFixtureCheck | None,
    large_check: LargeFixtureCheck | None = None,
) -> dict[str, object]:
    fixture_document: dict[str, object] | None = None
    if fixture_check is not None:
        fixture_document = {
            "project": FIXTURE_PROJECT.relative_to(BENCH_ROOT.parent).as_posix(),
            "rss": {
                "peak_kb": fixture_check.measurement.peak_kb,
                "limit_mb": fixture_check.rss_limit_mb,
                "passed": fixture_check.rss_passed,
            },
            "wall_time": {
                "elapsed_ms": round(fixture_check.measurement.elapsed_ms, 3),
                "limit_seconds": fixture_check.time_limit_seconds,
                "passed": fixture_check.time_passed,
            },
            "analyzers": {
                check.key: {
                    "observed_ms": check.observed_ms,
                    "observed_ratio": check.observed_ratio,
                    "baseline_ms": check.baseline_ms,
                    "baseline_ratio": check.baseline_ratio,
                    "limit_ratio": check.limit_ratio,
                    "passed": check.passed,
                }
                for check in fixture_check.analyzer_checks
            },
            "passed": fixture_check.passed,
        }
    library_document: dict[str, object] | None = None
    if library_check is not None:
        library_document = {
            "project": LIBRARY_FIXTURE_PROJECT.relative_to(BENCH_ROOT.parent).as_posix(),
            "runs": {
                mode: {
                    "peak_kb": run.peak_kb,
                    "elapsed_ms": round(run.elapsed_ms, 3),
                }
                for mode, run in (
                    ("cold", library_check.measurement.cold),
                    ("warm", library_check.measurement.warm),
                )
            },
            "rss": {
                "limit_mb": library_check.rss_limit_mb,
                "passed": library_check.rss_passed,
            },
            "wall_time": {
                "limit_seconds": library_check.time_limit_seconds,
                "passed": library_check.time_passed,
            },
            "passed": library_check.passed,
        }
    large_document: dict[str, object] | None = None
    if large_check is not None:
        large_document = {
            "structural_counts": large_check.structure.as_dict(),
            "runs": {
                mode: {
                    "peak_kb": run.peak_kb,
                    "elapsed_ms": round(run.elapsed_ms, 3),
                    "cache_stats": run.cache_stats.as_dict(),
                }
                for mode, run in large_check.ordered_runs
            },
            "services": {
                name: None
                if run is None
                else {
                    "peak_kb": run.peak_kb,
                    "elapsed_ms": round(run.elapsed_ms, 3),
                    "ready": run.ready,
                }
                for name, run in (
                    ("inspect_modules", large_check.inspect_modules),
                    ("inspect_mappings", large_check.inspect_mappings),
                    ("startup", large_check.startup),
                )
            },
            "structure": {
                "min_definitions": large_check.min_definitions,
                "min_record_definitions": large_check.min_record_definitions,
                "min_contexts": large_check.min_contexts,
                "min_mapping_links": large_check.min_mapping_links,
                "min_unique_links": large_check.min_unique_links,
                "min_graphics_companions": large_check.min_graphics_companions,
                "passed": large_check.structure_passed,
            },
            "rss": {
                "limit_mb": large_check.rss_limit_mb,
                "passed": large_check.rss_passed,
            },
            "wall_time": {
                "limit_seconds": large_check.time_limit_seconds,
                "inspect_limit_seconds": large_check.inspect_time_limit_seconds,
                "startup_limit_seconds": large_check.startup_time_limit_seconds,
                "passed": large_check.time_passed,
            },
            "services_passed": large_check.services_present,
            "passed": large_check.passed,
        }
    return {
        "schema_version": 1,
        "mode_schema": list(ALL_MODES),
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
        "fixture": fixture_document,
        "library_fixture": library_document,
        "large_fixture": large_document,
        "absolute_budget": {"tolerance": ABSOLUTE_TOLERANCE},
    }


def _write_json(path: Path, document: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def _load_baseline(path: Path | None) -> Mapping[str, object] | None:
    if path is None or not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise BenchmarkError(f"cannot read baseline {path}: {error}") from error
    return _mapping(payload, str(path))


def _resolve_baseline(args: argparse.Namespace) -> Mapping[str, object] | None:
    """Load the explicit baseline and reject the absolute modes without one."""
    baseline = _load_baseline(args.baseline)
    if args.absolute_budget and args.baseline is None:
        raise BenchmarkError("--absolute-budget needs an explicit --baseline PATH")
    if args.absolute_budget and baseline is None:
        raise BenchmarkError(f"--absolute-budget needs a baseline, but {args.baseline} does not exist")
    if args.update_baseline and args.baseline is None:
        raise BenchmarkError("--update-baseline needs an explicit --baseline PATH")
    return baseline


def _print_library_gates(check: LibraryFixtureCheck) -> None:
    project = LIBRARY_FIXTURE_PROJECT.relative_to(BENCH_ROOT.parent).as_posix()
    print("Library target gates:")
    print(f"  {project}")
    for mode, run in (("cold", check.measurement.cold), ("warm", check.measurement.warm)):
        peak_mb = check.measurement.peak_mb(run)
        peak = "unavailable" if peak_mb is None else f"{peak_mb:8.1f} MB"
        print(
            f"  {mode:<5} RSS {peak:>12}  limit {check.rss_limit_mb:8.1f} MB  "
            f"time {run.elapsed_ms / 1000.0:8.1f} s  limit {check.time_limit_seconds:8.1f} s"
        )
    print(f"  result {'PASS' if check.passed else 'FAIL'}")


def _print_large_gates(check: LargeFixtureCheck) -> None:
    print("Structural fixture gates:")
    print(
        f"  structure: targets={check.structure.targets} "
        f"module_type_definitions={check.structure.module_type_definitions} "
        f"record_definitions={check.structure.record_definitions} "
        f"concrete_contexts={check.structure.concrete_contexts} "
        f"mapping_links={check.structure.mapping_links} "
        f"unique_mapping_links={check.structure.unique_mapping_links} "
        f"graphics_companions={check.structure.graphics_companions} "
        f"{'PASS' if check.structure_passed else 'FAIL'}"
    )
    for mode, run in check.ordered_runs:
        peak_mb = None if run.peak_kb is None else run.peak_kb / 1024.0
        peak = "unavailable" if peak_mb is None else f"{peak_mb:8.1f} MB"
        print(
            f"  {mode:<11} RSS {peak:>12}  limit {check.rss_limit_mb:8.1f} MB  "
            f"time {run.elapsed_ms / 1000.0:8.1f} s  limit {check.time_limit_seconds:8.1f} s  "
            f"ast_entries={run.cache_stats.ast_entries} "
            f"report_entries={run.cache_stats.report_entries}"
        )
    for name, run, time_limit in (
        ("inspect modules", check.inspect_modules, check.inspect_time_limit_seconds),
        ("inspect mappings", check.inspect_mappings, check.inspect_time_limit_seconds),
        ("startup", check.startup, check.startup_time_limit_seconds),
    ):
        if run is None:
            print(f"  {name:<16} missing FAIL")
            continue
        peak_mb = None if run.peak_kb is None else run.peak_kb / 1024.0
        peak = "unavailable" if peak_mb is None else f"{peak_mb:8.1f} MB"
        print(
            f"  {name:<16} RSS {peak:>12}  limit {check.rss_limit_mb:8.1f} MB  "
            f"time {run.elapsed_ms / 1000.0:8.1f} s  limit {time_limit:8.1f} s  "
            f"ready={run.ready}"
        )
    print(
        f"  rss {'PASS' if check.rss_passed else 'FAIL'}  "
        f"wall {'PASS' if check.time_passed else 'FAIL'}  "
        f"services {'PASS' if check.services_present else 'FAIL'}  "
        f"result {'PASS' if check.passed else 'FAIL'}"
    )


def _print_scenario_timings(measurements: Mapping[str, ScenarioMeasurement], *, repeats: int) -> None:
    print(f"Scenario timings (median of {repeats}):")
    for name, measurement in sorted(measurements.items()):
        units = measurement.units or measurement.spec.units
        lines_per_unit = measurement.lines_per_unit or measurement.spec.lines_per_unit
        print(f"  {name}: units={units} lines/unit={lines_per_unit} total_lines={measurement.total_lines}")
        if measurement.structure is not None:
            print(
                f"    structure: targets={measurement.structure.targets} "
                f"module_type_definitions={measurement.structure.module_type_definitions} "
                f"concrete_contexts={measurement.structure.concrete_contexts} "
                f"mapping_links={measurement.structure.mapping_links} "
                f"unique_mapping_links={measurement.structure.unique_mapping_links} "
                f"expected_findings={measurement.structure.expected_findings}"
            )
        for mode in ALL_MODES:
            samples = measurement.timings.samples(mode)
            if not samples:
                continue
            rendered = ", ".join(f"{sample:.1f}" for sample in samples)
            peaks = [peak for peak in measurement.timings.peaks(mode) if peak is not None]
            peak_text = "" if not peaks else f"  peak {max(peaks) / 1024.0:7.1f} MB"
            print(f"    {mode:<11} {measurement.timings.median(mode):9.1f} ms  [{rendered}]{peak_text}")


def _print_fixture_gates(check: FixtureCheck) -> None:
    project = FIXTURE_PROJECT.relative_to(BENCH_ROOT.parent).as_posix()
    peak = "unavailable" if check.peak_mb is None else f"{check.peak_mb:8.1f} MB"
    print("Fixture gates:")
    print(f"  {project}")
    print(f"  peak RSS   {peak:>12}  limit {check.rss_limit_mb:8.1f} MB  {'PASS' if check.rss_passed else 'FAIL'}")
    print(
        f"  wall time  {check.measurement.elapsed_ms / 1000.0:8.1f} s   "
        f"limit {check.time_limit_seconds:8.1f} s   {'PASS' if check.time_passed else 'FAIL'}"
    )
    print("Analyzer time shares:")
    for analyzer_check in sorted(check.analyzer_checks, key=lambda item: (-item.observed_ms, item.key)):
        if analyzer_check.observed_ms <= 0.0:
            continue
        outcome = "PASS" if analyzer_check.passed else "FAIL"
        print(
            f"  {analyzer_check.key:<24} {analyzer_check.observed_ms:9.1f} ms  "
            f"share {analyzer_check.observed_ratio:7.3f}  limit {analyzer_check.limit_ratio:7.3f}  {outcome}"
        )


def _print_baseline_deltas(
    measurements: Mapping[str, ScenarioMeasurement],
    baseline: Mapping[str, object],
) -> None:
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


def _print_report(
    measurements: Mapping[str, ScenarioMeasurement],
    ratios: Mapping[str, RatioCheck],
    absolute: Sequence[GateCheck],
    baseline: Mapping[str, object] | None,
    metadata: Mapping[str, object],
    fixture_check: FixtureCheck | None,
    library_check: LibraryFixtureCheck | None,
    large_check: LargeFixtureCheck | None = None,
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
    _print_scenario_timings(measurements, repeats=repeats)

    print("Ratio gate:")
    for name, check in sorted(ratios.items()):
        outcome = "PASS" if check.passed else "FAIL"
        print(f"  {name:<18} {check.value:8.3f}  limit {check.limit:8.3f}  {outcome}")

    if fixture_check is not None:
        _print_fixture_gates(fixture_check)
    if library_check is not None:
        _print_library_gates(library_check)
    if large_check is not None:
        _print_large_gates(large_check)
    if absolute:
        print(f"Absolute budget (baseline x {1.0 + ABSOLUTE_TOLERANCE:.2f}):")
        for check in absolute:
            outcome = "PASS" if check.passed else "FAIL"
            print(f"  {check.name:<18} {check.value:9.1f} ms  limit {check.limit:9.1f}  {outcome}")
    if baseline is not None:
        _print_baseline_deltas(measurements, baseline)


def _synthetic_measurement(
    spec: ScenarioSpec,
    total_lines: int,
    samples_ms: Mapping[Mode, float],
) -> ScenarioMeasurement:
    return ScenarioMeasurement(
        spec=spec,
        total_lines=total_lines,
        timings=ModeTimings({mode: (value,) for mode, value in samples_ms.items()}),
        units=spec.units,
        lines_per_unit=spec.lines_per_unit,
    )


def _self_check_namespace() -> argparse.Namespace:
    return argparse.Namespace(
        units_small=50,
        units_large=200,
        lines_per_unit=40,
        dense_line_multiplier=4,
        closure_layers=DEFAULT_CLOSURE_LAYERS,
        closure_units_per_layer=DEFAULT_CLOSURE_UNITS_PER_LAYER,
        closure_instances_per_unit=DEFAULT_CLOSURE_INSTANCES_PER_UNIT,
        closure_nested_instances=DEFAULT_CLOSURE_NESTED_INSTANCES,
        closure_types_per_unit=DEFAULT_CLOSURE_TYPES_PER_UNIT,
    )


def _self_check_commands() -> None:
    """Prove the harness measures the persisted, graph-warm, and refresh paths."""
    project_file = Path("bench.slproj")
    for mode in PERSISTED_MODES:
        if "--no-save" in _analyze_command(project_file, mode):
            raise BenchmarkError(f"the {mode} mode must not pass --no-save")
    for mode in set(MODES) - PERSISTED_MODES:
        if "--no-save" not in _analyze_command(project_file, mode):
            raise BenchmarkError(f"the {mode} mode must pass --no-save")
    no_cache_command = _analyze_command(project_file, "no_cache")
    if "--no-cache" not in no_cache_command or "--refresh-ast" in no_cache_command:
        raise BenchmarkError("the no_cache mode must pass --no-cache without --refresh-ast")
    refresh_command = _analyze_command(project_file, "refresh_ast")
    if "--refresh-ast" not in refresh_command or "--no-cache" not in refresh_command:
        raise BenchmarkError("the refresh_ast mode must pass --refresh-ast with --no-cache")

    specs = _scenario_specs(_self_check_namespace())
    by_name = {spec.name: spec for spec in specs}
    for name in ("small", "large", "closure"):
        for mode in ("cold", "warm", "no_cache", "refresh_ast", "saved"):
            if mode not in by_name[name].modes:
                raise BenchmarkError(f"the {name} scenario must measure the {mode} mode")
    if by_name["closure"].shape != "parametric" or by_name["closure"].parametric_shape is None:
        raise BenchmarkError("the closure scenario must use the parametric shape")
    if by_name["edit"].modes != ("edit",):
        raise BenchmarkError("the edit scenario must measure the warm run after one unit changed")


def _self_check_generators() -> None:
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

        shape = ParametricShape(
            layers=2,
            units_per_layer=1,
            instances_per_unit=1,
            nested_instances=1,
            body_repetitions=1,
            types_per_unit=2,
        )
        param_first = generate_parametric_project(root / "param-first", shape=shape)
        param_second = generate_parametric_project(root / "param-second", shape=shape)
        param_first_files = sorted(
            path.relative_to(param_first.root) for path in param_first.root.rglob("*") if path.is_file()
        )
        param_second_files = sorted(
            path.relative_to(param_second.root) for path in param_second.root.rglob("*") if path.is_file()
        )
        if param_first_files != param_second_files:
            raise BenchmarkError("parametric generator produced different file sets for identical arguments")
        for relative in param_first_files:
            if (param_first.root / relative).read_bytes() != (param_second.root / relative).read_bytes():
                raise BenchmarkError(f"parametric generator is not deterministic: {relative}")
        expected_counts = {
            "targets": 1,
            "module_type_definitions": 4,
            "record_definitions": 4,
            "concrete_contexts": 4,
            "mapping_links": 12,
            "unique_mapping_links": 12,
            "graphics_companions": 0,
            "expected_findings": 15,
        }
        if param_first.structure.as_dict() != expected_counts:
            raise BenchmarkError(
                f"parametric structural counts changed: {param_first.structure.as_dict()} != {expected_counts}"
            )
        param_edited = generate_parametric_project(root / "param-edited", shape=shape)
        edit_one_unit(param_edited)
        changed_param = [
            relative
            for relative in param_first_files
            if (param_edited.root / relative).read_bytes() != (param_first.root / relative).read_bytes()
        ]
        relative_edit = Path(param_edited.edit_relative_path)
        if changed_param != [relative_edit]:
            raise BenchmarkError(
                f"the parametric edit must change exactly {relative_edit}, changed {[str(path) for path in changed_param]}"
            )


def _self_check_large_fixture_gates() -> None:
    structure = StructuralCounts(
        targets=2,
        module_type_definitions=DEFAULT_LARGE_MIN_DEFINITIONS + 1,
        record_definitions=DEFAULT_LARGE_MIN_RECORD_DEFINITIONS + 1,
        concrete_contexts=DEFAULT_LARGE_MIN_CONTEXTS + 1,
        mapping_links=DEFAULT_LARGE_MIN_MAPPING_LINKS + 1,
        unique_mapping_links=DEFAULT_LARGE_MIN_MAPPING_LINKS + 1,
        graphics_companions=DEFAULT_LARGE_MIN_GRAPHICS_COMPANIONS,
        expected_findings=10,
    )
    stats = CacheStats(
        ast_entries=2,
        ast_bytes=1024,
        max_ast_payload_bytes=512,
        report_entries=16,
        report_bytes=1024,
        manifest_entries=2,
        run_records=0,
    )
    runs: dict[Mode, LargeFixtureRun] = {
        mode: LargeFixtureRun(peak_kb=100 * 1024, elapsed_ms=1000.0, cache_stats=stats) for mode in LARGE_MODES
    }
    inspect_modules = StructuralServiceRun(peak_kb=100 * 1024, elapsed_ms=1000.0)
    inspect_mappings = StructuralServiceRun(peak_kb=100 * 1024, elapsed_ms=1000.0)
    startup = StructuralServiceRun(peak_kb=64 * 1024, elapsed_ms=500.0, ready=True)

    def checked(
        structure_counts: StructuralCounts,
        runs_by_mode: Mapping[Mode, LargeFixtureRun],
        *,
        inspect_modules_run: StructuralServiceRun = inspect_modules,
        inspect_mappings_run: StructuralServiceRun = inspect_mappings,
        startup_run: StructuralServiceRun = startup,
    ) -> LargeFixtureCheck:
        return _large_fixture_check(
            structure_counts,
            runs_by_mode,
            rss_limit_mb=DEFAULT_LARGE_MAX_RSS_MB,
            time_limit_seconds=DEFAULT_LARGE_MAX_SECONDS,
            min_definitions=DEFAULT_LARGE_MIN_DEFINITIONS,
            min_contexts=DEFAULT_LARGE_MIN_CONTEXTS,
            min_mapping_links=DEFAULT_LARGE_MIN_MAPPING_LINKS,
            min_unique_links=DEFAULT_LARGE_MIN_UNIQUE_LINKS,
            min_record_definitions=DEFAULT_LARGE_MIN_RECORD_DEFINITIONS,
            min_graphics_companions=DEFAULT_LARGE_MIN_GRAPHICS_COMPANIONS,
            inspect_modules=inspect_modules_run,
            inspect_mappings=inspect_mappings_run,
            startup=startup_run,
            inspect_time_limit_seconds=DEFAULT_LARGE_INSPECT_MAX_SECONDS,
            startup_time_limit_seconds=DEFAULT_LARGE_STARTUP_MAX_SECONDS,
        )

    within = checked(structure, runs)
    if not within.passed:
        raise BenchmarkError("the structural fixture gates must pass within their thresholds")
    low_structure = checked(
        StructuralCounts(
            targets=1,
            module_type_definitions=1,
            record_definitions=1,
            concrete_contexts=1,
            mapping_links=1,
            unique_mapping_links=1,
            graphics_companions=0,
            expected_findings=1,
        ),
        runs,
    )
    if low_structure.structure_passed:
        raise BenchmarkError("the structural fixture structure gate must fail below its thresholds")
    over_rss = checked(
        structure,
        {
            mode: LargeFixtureRun(
                peak_kb=int(DEFAULT_LARGE_MAX_RSS_MB * 1024) + 1024,
                elapsed_ms=1000.0,
                cache_stats=stats,
            )
            for mode in LARGE_MODES
        },
    )
    if over_rss.rss_passed:
        raise BenchmarkError("the structural fixture RSS gate must fail above its limit")
    over_time = checked(
        structure,
        {
            mode: LargeFixtureRun(
                peak_kb=100 * 1024,
                elapsed_ms=DEFAULT_LARGE_MAX_SECONDS * 1000.0 + 1.0,
                cache_stats=stats,
            )
            for mode in LARGE_MODES
        },
    )
    if over_time.time_passed:
        raise BenchmarkError("the structural fixture wall-time gate must fail above its limit")
    missing_run = checked(structure, {"cold": runs["cold"]})
    if missing_run.passed:
        raise BenchmarkError("the structural fixture gate must fail when a measured mode is missing")
    over_inspect_time = checked(
        structure,
        runs,
        inspect_modules_run=StructuralServiceRun(
            peak_kb=100 * 1024,
            elapsed_ms=DEFAULT_LARGE_INSPECT_MAX_SECONDS * 1000.0 + 1.0,
        ),
    )
    if over_inspect_time.time_passed:
        raise BenchmarkError("the inspect wall-time gate must fail above its limit")
    over_startup_rss = checked(
        structure,
        runs,
        startup_run=StructuralServiceRun(
            peak_kb=int(DEFAULT_LARGE_MAX_RSS_MB * 1024) + 1024,
            elapsed_ms=100.0,
            ready=True,
        ),
    )
    if over_startup_rss.rss_passed:
        raise BenchmarkError("the startup RSS gate must fail above its limit")
    eager_startup = checked(
        structure,
        runs,
        startup_run=StructuralServiceRun(peak_kb=64 * 1024, elapsed_ms=100.0, ready=False),
    )
    if eager_startup.passed:
        raise BenchmarkError("the startup gate must fail when the cache refresh loads targets")


def _self_check_fixture_gates() -> None:
    if not FIXTURE_PROJECT.is_file():
        raise BenchmarkError(f"the fixture project is missing: {FIXTURE_PROJECT}")
    budget = _load_analyzer_budget(ANALYZER_BUDGET_PATH)
    _check_analyzer_coverage(budget)
    if AnalyzerCheck(
        key="sample",
        observed_ms=100.0,
        observed_ratio=1.0,
        baseline_ms=10.0,
        baseline_ratio=0.1,
        limit_ratio=0.2,
    ).passed:
        raise BenchmarkError("the analyzer share gate must fail above its limit")
    if not AnalyzerCheck(
        key="sample",
        observed_ms=20.0,
        observed_ratio=0.1,
        baseline_ms=10.0,
        baseline_ratio=0.1,
        limit_ratio=0.2,
    ).passed:
        raise BenchmarkError("the analyzer share gate must pass below its limit")
    over_rss = _fixture_check(
        FixtureMeasurement(peak_kb=600 * 1024, elapsed_ms=1000.0, analyzer_ms={"variables": 10.0}),
        budget,
        rss_limit_mb=DEFAULT_MAX_FIXTURE_RSS_MB,
        time_limit_seconds=DEFAULT_MAX_FIXTURE_SECONDS,
        tolerance=DEFAULT_ANALYZER_TOLERANCE,
    )
    if over_rss.rss_passed:
        raise BenchmarkError("the fixture RSS gate must fail above its limit")
    over_time = _fixture_check(
        FixtureMeasurement(
            peak_kb=100 * 1024,
            elapsed_ms=DEFAULT_MAX_FIXTURE_SECONDS * 1000.0 + 1.0,
            analyzer_ms={"variables": 10.0},
        ),
        budget,
        rss_limit_mb=DEFAULT_MAX_FIXTURE_RSS_MB,
        time_limit_seconds=DEFAULT_MAX_FIXTURE_SECONDS,
        tolerance=DEFAULT_ANALYZER_TOLERANCE,
    )
    if over_time.time_passed:
        raise BenchmarkError("the fixture wall-time gate must fail above its limit")
    if not LIBRARY_FIXTURE_PROJECT.is_file():
        raise BenchmarkError(f"the library fixture project is missing: {LIBRARY_FIXTURE_PROJECT}")
    if not _project_list(LIBRARY_FIXTURE_PROJECT, "analyzed_programs_and_libraries"):
        raise BenchmarkError(f"the library fixture project has no targets: {LIBRARY_FIXTURE_PROJECT}")
    library_limits = {
        "rss_limit_mb": DEFAULT_MAX_LIBRARY_RSS_MB,
        "time_limit_seconds": DEFAULT_MAX_LIBRARY_SECONDS,
    }
    library_over_rss = _library_fixture_check(
        LibraryFixtureMeasurement(
            cold=LibraryRunMeasurement(peak_kb=int(DEFAULT_MAX_LIBRARY_RSS_MB) * 1024 + 1024, elapsed_ms=1000.0),
            warm=LibraryRunMeasurement(peak_kb=40 * 1024, elapsed_ms=300.0),
        ),
        **library_limits,
    )
    if library_over_rss.rss_passed:
        raise BenchmarkError("the library RSS gate must fail above its limit")
    library_over_time = _library_fixture_check(
        LibraryFixtureMeasurement(
            cold=LibraryRunMeasurement(
                peak_kb=60 * 1024,
                elapsed_ms=DEFAULT_MAX_LIBRARY_SECONDS * 1000.0 + 1.0,
            ),
            warm=LibraryRunMeasurement(peak_kb=40 * 1024, elapsed_ms=300.0),
        ),
        **library_limits,
    )
    if library_over_time.time_passed:
        raise BenchmarkError("the library wall-time gate must fail above its limit")
    library_within_limits = _library_fixture_check(
        LibraryFixtureMeasurement(
            cold=LibraryRunMeasurement(peak_kb=63 * 1024, elapsed_ms=1400.0),
            warm=LibraryRunMeasurement(peak_kb=44 * 1024, elapsed_ms=340.0),
        ),
        **library_limits,
    )
    if not library_within_limits.passed:
        raise BenchmarkError("the library gates must pass below their limits")

    fixture_targets = len(_project_list(FIXTURE_PROJECT, "analyzed_programs_and_libraries"))

    def fixture_document(by_kind: Mapping[str, int], findings: int) -> dict[str, object]:
        return {
            "command": "analyze",
            "summary": {"targets": fixture_targets, "findings": findings, "by_kind": dict(by_kind)},
            "failures": [],
        }

    floor_document = fixture_document(FIXTURE_FINDING_FLOORS, sum(FIXTURE_FINDING_FLOORS.values()))
    _assert_fixture_targets(floor_document, fixture_targets, "self-check", FIXTURE_FINDING_FLOORS)
    zero_document = fixture_document(dict.fromkeys(FIXTURE_FINDING_FLOORS, 0), 0)
    try:
        _assert_fixture_targets(zero_document, fixture_targets, "self-check", FIXTURE_FINDING_FLOORS)
    except BenchmarkError:
        pass
    else:
        raise BenchmarkError("the fixture finding gate must fail a zero-finding document")
    low_total_document = fixture_document(FIXTURE_FINDING_FLOORS, 0)
    try:
        _assert_fixture_targets(low_total_document, fixture_targets, "self-check", FIXTURE_FINDING_FLOORS)
    except BenchmarkError:
        pass
    else:
        raise BenchmarkError("the fixture finding gate must fail a low total even when each kind clears its floor")

    if sys.platform.startswith("linux") and _read_vm_hwm_kb(os.getpid()) is None:
        raise BenchmarkError("the harness cannot read VmHWM on this Linux host")


def _self_check_absolute_budget() -> None:
    """Prove the absolute budget rejects missing modes and metadata drift."""
    small_spec = ScenarioSpec("small", 50, 40, MODES)
    large_spec = ScenarioSpec("large", 200, 40, MODES)
    dense_spec = ScenarioSpec("dense", 50, 160, WARM_MODES)
    edit_spec = ScenarioSpec("edit", 50, 40, ("edit",))
    measurements = {
        "small": _synthetic_measurement(
            small_spec,
            2000,
            {
                "cold": 1000.0,
                "warm": 180.0,
                "no_cache": 450.0,
                "refresh_ast": 700.0,
                "saved": 200.0,
            },
        ),
        "large": _synthetic_measurement(
            large_spec,
            8000,
            {
                "cold": 4000.0,
                "warm": 720.0,
                "no_cache": 1800.0,
                "refresh_ast": 2800.0,
                "saved": 800.0,
            },
        ),
        "dense": _synthetic_measurement(dense_spec, 8000, {"cold": 2000.0, "warm": 360.0}),
        "edit": _synthetic_measurement(edit_spec, 2000, {"edit": 300.0}),
    }
    config: dict[str, object] = {
        "units_small": 50,
        "units_large": 200,
        "lines_per_unit": 40,
        "dense_line_multiplier": 4,
        "repeats": 3,
        "closure_layers": DEFAULT_CLOSURE_LAYERS,
        "closure_units_per_layer": DEFAULT_CLOSURE_UNITS_PER_LAYER,
        "closure_instances_per_unit": DEFAULT_CLOSURE_INSTANCES_PER_UNIT,
        "closure_nested_instances": DEFAULT_CLOSURE_NESTED_INSTANCES,
        "closure_types_per_unit": DEFAULT_CLOSURE_TYPES_PER_UNIT,
    }
    metadata = _metadata(measurements, load_start=[0.0], load_end=[0.0])
    baseline: dict[str, object] = {
        "schema_version": 1,
        "config": dict(config),
        "metadata": metadata,
        "scenarios": {
            name: {
                "medians_ms": {
                    mode: measurement.timings.median(mode) for mode in ALL_MODES if measurement.timings.samples(mode)
                }
            }
            for name, measurement in measurements.items()
        },
    }
    checks = _absolute_checks(measurements, baseline, metadata=metadata, config=config, allow_mismatch=False)
    if not checks:
        raise BenchmarkError("the absolute budget must produce checks for this run")
    document = _document(
        measurements,
        {},
        config,
        metadata=metadata,
        include_samples=False,
        fixture_check=None,
        library_check=None,
    )
    if document.get("mode_schema") != list(ALL_MODES):
        raise BenchmarkError("the baseline schema must name every measured mode")

    missing_mode = copy.deepcopy(baseline)
    missing_scenarios = cast(dict[str, object], missing_mode["scenarios"])
    missing_small = cast(dict[str, object], missing_scenarios["small"])
    missing_medians = cast(dict[str, object], missing_small["medians_ms"])
    missing_medians.pop("saved")
    try:
        _absolute_checks(measurements, missing_mode, metadata=metadata, config=config, allow_mismatch=False)
    except BenchmarkError as error:
        if "no numeric saved median" not in str(error):
            raise BenchmarkError(f"the absolute budget reported the wrong missing-mode error: {error}") from error
    else:
        raise BenchmarkError("the absolute budget must fail when a measured mode has no baseline")

    missing_scenario = copy.deepcopy(baseline)
    cast(dict[str, object], missing_scenario["scenarios"]).pop("edit")
    try:
        _absolute_checks(measurements, missing_scenario, metadata=metadata, config=config, allow_mismatch=False)
    except BenchmarkError as error:
        if "no scenario 'edit'" not in str(error):
            raise BenchmarkError(f"the absolute budget reported the wrong missing-scenario error: {error}") from error
    else:
        raise BenchmarkError("the absolute budget must fail when a measured scenario has no baseline")

    mismatched = copy.deepcopy(baseline)
    mismatched_metadata = cast(dict[str, object], mismatched["metadata"])
    mismatched_metadata["python_version"] = "0.0"
    try:
        _absolute_checks(measurements, mismatched, metadata=metadata, config=config, allow_mismatch=False)
    except BenchmarkError as error:
        if "python_version" not in str(error):
            raise BenchmarkError(f"the absolute budget reported the wrong metadata error: {error}") from error
    else:
        raise BenchmarkError("the absolute budget must fail when baseline metadata disagrees")
    _absolute_checks(measurements, mismatched, metadata=metadata, config=config, allow_mismatch=True)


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
        small_refresh: float = 700.0,
        large_refresh: float = 2800.0,
        small_no_cache: float = 450.0,
        large_no_cache: float = 1800.0,
    ) -> dict[str, ScenarioMeasurement]:
        return {
            "small": _synthetic_measurement(
                small_spec,
                2000,
                {
                    "cold": 1000.0,
                    "warm": small_warm,
                    "no_cache": small_no_cache,
                    "refresh_ast": small_refresh,
                    "saved": small_saved,
                },
            ),
            "large": _synthetic_measurement(
                large_spec,
                8000,
                {
                    "cold": 4000.0,
                    "warm": large_warm,
                    "no_cache": large_no_cache,
                    "refresh_ast": large_refresh,
                    "saved": large_saved,
                },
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
            "graph-warm regression",
            measurements(small_warm=180.0, large_warm=720.0, dense_warm=360.0, large_no_cache=4000.0),
            "graph_warm_over_cold",
        ),
        (
            "refresh regression",
            measurements(small_warm=180.0, large_warm=720.0, dense_warm=360.0, small_refresh=1000.0),
            "refresh_over_cold",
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

    _self_check_generators()
    _self_check_fixture_gates()
    _self_check_large_fixture_gates()
    _self_check_absolute_budget()

    print(
        "Self-check passed: normal ratios pass; warm, saved, graph-warm, refresh, size, per-line, and edit "
        "regressions fail; saved, unsaved, graph-warm, refresh, and persisted modes are measured; analyzer "
        "coverage, share, RSS, wall-time, and finding gates fail above or below their limits; the large fixture "
        "structure, RSS, and wall-time gates behave the same way; the absolute budget rejects missing "
        "modes and metadata drift; simple and parametric generation and one-unit edits are deterministic."
    )
    return 0


def _run_post_adoption(args: argparse.Namespace, work_dir: Path) -> PostAdoptionResult | None:
    if not args.post_adoption:
        return None
    from .post_adoption import run_post_adoption_benchmark  # noqa: PLC0415

    return run_post_adoption_benchmark(
        work_dir / "post-adoption",
        timeout=args.timeout,
        source_root=_sattlint_source_root(),
    )


def _print_post_adoption(result: PostAdoptionResult | None) -> None:
    if result is None:
        return
    from .post_adoption import print_result  # noqa: PLC0415

    print_result(result)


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
            "closure_layers": args.closure_layers,
            "closure_units_per_layer": args.closure_units_per_layer,
            "closure_instances_per_unit": args.closure_instances_per_unit,
            "closure_nested_instances": args.closure_nested_instances,
            "closure_types_per_unit": args.closure_types_per_unit,
            "timeout_seconds": args.timeout,
            "max_fixture_rss_mb": args.max_rss_mb,
            "max_fixture_seconds": args.max_fixture_seconds,
            "max_library_rss_mb": args.max_library_rss_mb,
            "max_library_seconds": args.max_library_seconds,
            "analyzer_tolerance": args.analyzer_tolerance,
            "large_layers": args.large_layers,
            "large_units_per_layer": args.large_units_per_layer,
            "large_instances_per_unit": args.large_instances_per_unit,
            "large_nested_instances": args.large_nested_instances,
            "large_types_per_unit": args.large_types_per_unit,
            "large_body_repetitions": args.large_body_repetitions,
            "large_graphics_companions": args.large_graphics_companions,
            "large_max_rss_mb": args.large_max_rss_mb,
            "large_max_seconds": args.large_max_seconds,
            "large_inspect_max_seconds": args.large_inspect_max_seconds,
            "large_startup_max_seconds": args.large_startup_max_seconds,
        }
        budget = None if args.update_analyzer_budget else _load_analyzer_budget(ANALYZER_BUDGET_PATH)
        _check_analyzer_coverage(budget)
        baseline = _resolve_baseline(args)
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
        fixture_check = _run_fixture_check(args, work_dir, source_root=_sattlint_source_root())
        library_check = _run_library_fixture_check(args, work_dir, source_root=_sattlint_source_root())
        large_check = _run_large_fixture_check(args, work_dir, source_root=_sattlint_source_root())
        metadata = _metadata(measurements, load_start=load_start, load_end=_load_average())
        ratios = _ratio_checks(measurements, limits)
        absolute = (
            _absolute_checks(
                measurements,
                baseline,
                metadata=metadata,
                config=config,
                allow_mismatch=args.allow_baseline_mismatch,
            )
            if args.absolute_budget and baseline is not None
            else []
        )
        passed = (
            all(check.passed for check in ratios.values())
            and all(check.passed for check in absolute)
            and fixture_check.passed
            and library_check.passed
            and large_check.passed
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
                    fixture_check=fixture_check,
                    library_check=library_check,
                    large_check=large_check,
                ),
            )
            print(f"baseline written to {args.baseline}")

        post_adoption_result = _run_post_adoption(args, work_dir)

        if args.json_out is not None:
            result = _document(
                measurements,
                ratios,
                config,
                metadata=metadata,
                include_samples=True,
                fixture_check=fixture_check,
                library_check=library_check,
                large_check=large_check,
            )
            result["absolute_budget"] = {
                "tolerance": ABSOLUTE_TOLERANCE,
                "checks": [
                    {"name": check.name, "value": round(check.value, 3), "limit": round(check.limit, 3)}
                    for check in absolute
                ],
            }
            if post_adoption_result is not None:
                result["post_adoption"] = post_adoption_result.as_dict()
            result["passed"] = passed
            _write_json(args.json_out, result)

        _print_report(
            measurements,
            ratios,
            absolute,
            baseline,
            metadata,
            fixture_check,
            library_check,
            large_check,
            repeats=args.repeats,
        )
        _print_post_adoption(post_adoption_result)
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

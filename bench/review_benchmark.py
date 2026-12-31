"""Cold and warm Change Review measurements with work counts and stage timings.

The benchmark generates a deterministic layered project, writes an official
``.x`` tree that differs from the draft ``.s`` tree in one statement, and runs
the real review pipeline twice in one process within an isolated cache tree.
The first run measures cold loading and projection; the second measures reuse
through the review cache. Counted work, stage timings, per-run sampled peak
RSS, retained RSS, and a timestamp-independent review digest are reported for
both runs. Review no longer builds parser module snapshots; a regression test
guards against reintroducing snapshot fingerprinting instead of keeping a
vacuous zero counter.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from bench.generate_project import ParametricShape, generate_parametric_project
from sattlint.change_review import ChangeReview, generate_change_review
from sattlint.change_review.loader import clear_review_cache
from sattlint.change_review.serialization.json_serializer import review_to_dict
from sattlint.config.types import ConfigDict
from sattlint.project.io import load_project

__all__ = [
    "DEFAULT_REVIEW_BUDGET",
    "ReviewBenchmarkResult",
    "ReviewBudget",
    "ReviewRunMeasurement",
    "main",
    "run_review_benchmark",
]

DEFAULT_SHAPE = ParametricShape(
    layers=2,
    units_per_layer=2,
    instances_per_unit=4,
    nested_instances=2,
    types_per_unit=40,
)


#: Default budget for the generated review scenario. It requires the cold path
#: to stay under a bounded amount of counted work and peak memory, not only a
#: fast warm cache.
def _default_max_cold_ms() -> float:
    """Cold-wall budget calibrated per platform.

    Windows CI runners measure roughly 1.6x slower wall time for this
    workload than Linux runners (file I/O and process spawn overhead).
    The budget still catches regressions on both platforms; it is
    calibrated per platform rather than uniformly tightened.
    """
    return 50_000.0 if os.name == "nt" else 30_000.0


@dataclass(frozen=True, slots=True)
class ReviewBudget:
    max_cold_ms: float = field(default_factory=_default_max_cold_ms)
    max_peak_mb: float = 120.0
    max_declaration_index_candidates: int = 3_000
    max_tree_nodes_indexed: int = 5_000
    max_definition_source_slices: int = 40
    max_impact_blocks_scanned: int = 200
    min_declarations_skipped_by_matching_datecode: int = 1

    def failures(self, result: ReviewBenchmarkResult) -> tuple[str, ...]:
        problems: list[str] = []
        cold = result.cold
        warm = result.warm
        if not result.parity:
            problems.append("cold and warm review digests differ")
        if cold.elapsed_ms > self.max_cold_ms:
            problems.append(f"cold wall {cold.elapsed_ms:.1f} ms exceeds {self.max_cold_ms:.1f} ms")
        for label, measurement in (("cold", cold), ("warm", warm)):
            peak = measurement.peak_kb
            if peak is not None and peak / 1024.0 > self.max_peak_mb:
                problems.append(f"{label} peak RSS {peak / 1024.0:.1f} MB exceeds {self.max_peak_mb:.1f} MB")
        checks = (
            ("declaration_index_candidates", self.max_declaration_index_candidates),
            ("tree_nodes_indexed", self.max_tree_nodes_indexed),
            ("definition_source_slices", self.max_definition_source_slices),
            ("impact_blocks_scanned", self.max_impact_blocks_scanned),
        )
        for name, limit in checks:
            value = cold.work_counts.get(name, 0)
            if value > limit:
                problems.append(f"cold {name} {value} exceeds {limit}")
        skipped = cold.work_counts.get("declarations_skipped_by_matching_datecode", 0)
        if skipped < self.min_declarations_skipped_by_matching_datecode:
            problems.append(
                "cold declarations_skipped_by_matching_datecode "
                f"{skipped} is below {self.min_declarations_skipped_by_matching_datecode}"
            )
        for name in (
            "declaration_index_candidates",
            "tree_nodes_indexed",
            "definition_source_slices",
            "impact_blocks_scanned",
            "definition_scans",
        ):
            if warm.work_counts.get(name, 0) > cold.work_counts.get(name, 0):
                problems.append(f"warm review performed more {name} work than cold")
        if warm.work_counts.get("review_loads", 0) != 0:
            problems.append("warm review loaded a parser project")
        if warm.work_counts.get("review_cache_hits", 0) < 2:
            problems.append("warm review did not hit both review-cache entries")
        return tuple(problems)


DEFAULT_REVIEW_BUDGET = ReviewBudget()


@dataclass(frozen=True, slots=True)
class ReviewRunMeasurement:
    """One cold or warm Change Review measurement."""

    label: str
    elapsed_ms: float
    peak_kb: int | None
    current_rss_kb: int | None
    stage_timings_ms: dict[str, float]
    work_counts: dict[str, int]
    changes: int
    artifact_bytes: int
    review_digest: str

    def as_dict(self) -> dict[str, object]:
        return {
            "label": self.label,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "peak_kb": self.peak_kb,
            "current_rss_kb": self.current_rss_kb,
            "stage_timings_ms": dict(self.stage_timings_ms),
            "work_counts": dict(self.work_counts),
            "changes": self.changes,
            "artifact_bytes": self.artifact_bytes,
            "review_digest": self.review_digest,
        }


@dataclass(frozen=True, slots=True)
class ReviewBenchmarkResult:
    """Cold and warm Change Review results for one generated target."""

    shape: dict[str, int]
    target: str
    cold: ReviewRunMeasurement
    warm: ReviewRunMeasurement
    parity: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "shape": dict(self.shape),
            "target": self.target,
            "cold": self.cold.as_dict(),
            "warm": self.warm.as_dict(),
            "parity": self.parity,
        }


def _proc_status_text() -> str | None:
    try:
        return Path("/proc/self/status").read_text(encoding="utf-8")
    except OSError:
        return None


def _current_rss_kb() -> int | None:
    """Current resident set size in KiB from Linux procfs, or ``None``."""
    status = _proc_status_text()
    if status is None:
        return None
    for line in status.splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1])
    return None


class _PeakRssSampler:
    """Sample current RSS only while one measured review call is running."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._peak_kb: int | None = None
        self.current_kb: int | None = None

    @property
    def peak_kb(self) -> int | None:
        return self._peak_kb

    def _sample(self) -> None:
        current = _current_rss_kb()
        if current is None:
            return
        if self._peak_kb is None or current > self._peak_kb:
            self._peak_kb = current

    def _run(self) -> None:
        while not self._stop.wait(0.002):
            self._sample()

    def __enter__(self) -> _PeakRssSampler:
        self._sample()
        if self._peak_kb is not None:
            self._thread = threading.Thread(target=self._run, name="sattlint-review-rss", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, _exc_type: object, _exc: object, _traceback: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(1.0)
        self._sample()
        self.current_kb = _current_rss_kb()


def _stable_review_digest(review: ChangeReview) -> str:
    document = review_to_dict(review)
    metadata = document["metadata"]
    document["metadata"] = {
        "project": metadata["project"],
        "official_revision": metadata["official_revision"],
        "draft_revision": metadata["draft_revision"],
        "generated_at": "",
    }
    encoded = json.dumps(document, sort_keys=True, ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class _PreparedScenario:
    target: str
    cfg: ConfigDict
    shape: dict[str, int]


def _prepare_project(work_dir: Path, shape: ParametricShape) -> _PreparedScenario:
    root = work_dir / "project"
    generated = generate_parametric_project(root, shape=shape)
    for source_path in sorted(root.rglob("*.s")):
        text = source_path.read_text(encoding="utf-8")
        official = text
        if source_path.stem == "Layer1Unit0":
            official = text.replace("      Acc = Acc + Input;", "      Acc = Acc + Input + 1;", 1).replace(
                "   Layer1Unit0Type = MODULEDEFINITION DateCode_ 10",
                "   Layer1Unit0Type = MODULEDEFINITION DateCode_ 11",
                1,
            )
        source_path.with_suffix(".x").write_text(official, encoding="utf-8", newline="\n")
    project = load_project(generated.project_file)
    cfg = project.to_default_merged_config_dict()
    cfg["mode"] = "draft"
    shape_dict = {
        "layers": shape.layers,
        "units_per_layer": shape.units_per_layer,
        "instances_per_unit": shape.instances_per_unit,
        "nested_instances": shape.nested_instances,
        "body_repetitions": shape.body_repetitions,
        "types_per_unit": shape.types_per_unit,
        "graphics_companions": shape.graphics_companions,
    }
    return _PreparedScenario(target="Layer1Unit0", cfg=cfg, shape=shape_dict)


def run_review_benchmark(
    work_dir: Path,
    *,
    shape: ParametricShape = DEFAULT_SHAPE,
) -> ReviewBenchmarkResult:
    """Run one cold and one warm review and return typed measurements."""
    work_dir.mkdir(parents=True, exist_ok=True)
    prepared = _prepare_project(work_dir, shape)
    cfg = prepared.cfg
    target = prepared.target
    output_cold = work_dir / "out-cold"
    output_warm = work_dir / "out-warm"

    def measure(label: str, output_dir: Path) -> ReviewRunMeasurement:
        gc.collect()
        with _PeakRssSampler() as sampler:
            started = time.perf_counter()
            result = generate_change_review(cfg, target, output_dir=output_dir)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
        return ReviewRunMeasurement(
            label=label,
            elapsed_ms=elapsed_ms,
            peak_kb=sampler.peak_kb,
            current_rss_kb=sampler.current_kb,
            stage_timings_ms=result.stage_timings.to_dict(),
            work_counts=result.work_counts.to_dict(),
            changes=len(result.review.changes),
            artifact_bytes=result.html_path.stat().st_size,
            review_digest=_stable_review_digest(result.review),
        )

    clear_review_cache()
    cold = measure("cold", output_cold)
    warm = measure("warm", output_warm)
    return ReviewBenchmarkResult(
        shape=dict(prepared.shape),
        target=target,
        cold=cold,
        warm=warm,
        parity=cold.review_digest == warm.review_digest,
    )


def _isolate_environment(root: Path) -> None:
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
        os.environ[variable] = str(path)
    cache_root = root / "cache" / "sattlint"
    cache_root.mkdir(parents=True, exist_ok=True)
    cache_root.chmod(0o700)
    temporary = root / "tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(temporary)
    os.environ["TEMP"] = str(temporary)
    os.environ["TMP"] = str(temporary)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Measure cold and warm Change Review work.")
    parser.add_argument("--work-dir", type=Path, help="Directory for the generated scenario.")
    parser.add_argument("--json-out", type=Path, help="Write the result document to this path.")
    parser.add_argument("--keep-work-dir", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.work_dir is None:
        temporary_work_dir = True
        work_dir = Path(tempfile.mkdtemp(prefix="sattlint-review-bench-"))
    else:
        temporary_work_dir = False
        work_dir = args.work_dir
    try:
        _isolate_environment(work_dir / "env")
        result = run_review_benchmark(work_dir / "scenario")
        document = result.as_dict()
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps(document, sort_keys=True))
        failures = DEFAULT_REVIEW_BUDGET.failures(result)
        for failure in failures:
            print(f"BUDGET FAILURE: {failure}", file=sys.stderr)
        return 0 if not failures else 1
    finally:
        if temporary_work_dir and not args.keep_work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())

# pyright: reportPrivateUsage=false
"""Change Review cold/warm work, memory, and parity benchmark gates."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from bench import review_benchmark
from sattlint.types import JsonObject, JsonValue
from sattlint.utils.decoding import as_int, as_json_object, as_str

pytestmark = pytest.mark.slow

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _json_object(value: JsonValue) -> JsonObject:
    assert as_json_object(value)
    return value


def _int_field(mapping: JsonObject, key: str) -> int:
    value = mapping[key]
    assert as_int(value)
    return value


def _str_field(mapping: JsonObject, key: str) -> str:
    value = mapping[key]
    assert as_str(value)
    return value


def _run_benchmark(arguments: list[str] | None = None) -> JsonObject:
    environment = {
        **os.environ,
        "PYTHONPATH": str(_REPO_ROOT / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }
    completed = subprocess.run(
        [sys.executable, "-m", "bench.review_benchmark", *(arguments or ())],
        cwd=_REPO_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    raw: JsonValue = json.loads(completed.stdout)
    return _json_object(raw)


def test_change_review_benchmark_reports_lower_work_and_parity() -> None:
    document = _run_benchmark()
    assert _int_field(document, "schema_version") == 1
    assert document["parity"] is True
    cold = _json_object(document["cold"])
    warm = _json_object(document["warm"])
    cold_work = _json_object(cold["work_counts"])
    warm_work = _json_object(warm["work_counts"])

    assert _int_field(cold_work, "review_loads") == 2
    assert _int_field(cold_work, "review_cache_misses") == 2
    assert _int_field(warm_work, "review_loads") == 0
    assert _int_field(warm_work, "review_cache_hits") == 2
    assert _int_field(warm_work, "declaration_index_candidates") == 0
    assert _int_field(warm_work, "tree_nodes_indexed") == 0
    assert _int_field(warm_work, "definition_scans") == 0
    assert _int_field(cold_work, "declaration_index_candidates") <= 3000
    assert _int_field(cold_work, "tree_nodes_indexed") <= 5000
    assert _int_field(cold_work, "definition_source_slices") <= 40
    assert _int_field(cold_work, "impact_blocks_scanned") <= 200
    assert (
        _int_field(cold_work, "declarations_skipped_by_matching_datecode")
        >= review_benchmark.DEFAULT_REVIEW_BUDGET.min_declarations_skipped_by_matching_datecode
    )
    assert _int_field(warm_work, "declarations_skipped_by_matching_datecode") == _int_field(
        cold_work, "declarations_skipped_by_matching_datecode"
    )
    assert _int_field(cold, "changes") == _int_field(warm, "changes")
    assert _str_field(cold, "review_digest") == _str_field(warm, "review_digest")
    stages = _json_object(cold["stage_timings_ms"])
    assert "snapshot_query_build" in stages
    assert "review_assembly" in stages
    assert "serialization" in stages
    if os.name == "posix":
        cold_peak_kb = _int_field(cold, "peak_kb")
        warm_peak_kb = _int_field(warm, "peak_kb")
        assert cold_peak_kb > 0
        assert warm_peak_kb > 0
        assert cold_peak_kb / 1024.0 <= review_benchmark.DEFAULT_REVIEW_BUDGET.max_peak_mb
        assert warm_peak_kb / 1024.0 <= review_benchmark.DEFAULT_REVIEW_BUDGET.max_peak_mb
        assert warm_peak_kb <= cold_peak_kb + 4096
        assert _int_field(warm, "current_rss_kb") <= _int_field(cold, "current_rss_kb") + 4096


def test_review_budget_rejects_work_and_memory_regressions() -> None:
    measurement = review_benchmark.ReviewRunMeasurement(
        label="cold",
        elapsed_ms=1.0,
        peak_kb=120 * 1024,
        current_rss_kb=120 * 1024,
        stage_timings_ms={},
        work_counts={
            "declaration_index_candidates": 9999,
            "tree_nodes_indexed": 1,
            "definition_source_slices": 1,
            "impact_blocks_scanned": 1,
            "review_loads": 2,
            "review_cache_hits": 0,
        },
        changes=1,
        artifact_bytes=1,
        review_digest="digest",
    )
    warm = review_benchmark.ReviewRunMeasurement(
        label="warm",
        elapsed_ms=1.0,
        peak_kb=120 * 1024,
        current_rss_kb=120 * 1024,
        stage_timings_ms={},
        work_counts={
            "declaration_index_candidates": 2,
            "tree_nodes_indexed": 1,
            "definition_source_slices": 1,
            "impact_blocks_scanned": 1,
            "review_loads": 1,
            "review_cache_hits": 1,
            "definition_scans": 5,
        },
        changes=1,
        artifact_bytes=1,
        review_digest="digest",
    )
    result = review_benchmark.ReviewBenchmarkResult(
        shape={},
        target="Demo",
        cold=measurement,
        warm=warm,
        parity=True,
    )
    failures = review_benchmark.DEFAULT_REVIEW_BUDGET.failures(result)
    assert any("peak RSS" in failure for failure in failures)
    assert any("declaration_index_candidates" in failure for failure in failures)
    assert any("warm review loaded" in failure for failure in failures)
    assert any("warm review did not hit" in failure for failure in failures)
    assert any("warm review performed more definition_scans" in failure for failure in failures)
    assert any("declarations_skipped_by_matching_datecode" in failure for failure in failures)
    assert not any("cold wall" in failure for failure in failures)


def test_review_benchmark_keeps_work_dir_with_json_output(tmp_path: Path) -> None:
    json_path = tmp_path / "result.json"
    work_dir = tmp_path / "work"
    _run_benchmark(
        [
            "--work-dir",
            str(work_dir),
            "--json-out",
            str(json_path),
            "--keep-work-dir",
        ]
    )
    raw: JsonValue = json.loads(json_path.read_text(encoding="utf-8"))
    saved = _json_object(raw)
    assert saved["parity"] is True
    assert (work_dir / "scenario" / "out-cold").is_dir()
    assert (work_dir / "scenario" / "out-warm").is_dir()


def _measurement(label: str, *, peak_kb: int, work_counts: dict[str, int]) -> review_benchmark.ReviewRunMeasurement:
    return review_benchmark.ReviewRunMeasurement(
        label=label,
        elapsed_ms=1.0,
        peak_kb=peak_kb,
        current_rss_kb=peak_kb,
        stage_timings_ms={},
        work_counts=work_counts,
        changes=1,
        artifact_bytes=1,
        review_digest=label,
    )


def test_review_budget_rejects_parity_mismatch_and_warm_peak() -> None:
    good_cold_work = {
        "declaration_index_candidates": 1,
        "tree_nodes_indexed": 1,
        "definition_source_slices": 1,
        "impact_blocks_scanned": 1,
        "review_loads": 2,
        "review_cache_hits": 0,
    }
    good_warm_work = {
        "declaration_index_candidates": 0,
        "tree_nodes_indexed": 0,
        "definition_source_slices": 1,
        "impact_blocks_scanned": 1,
        "definition_scans": 0,
        "review_loads": 0,
        "review_cache_hits": 2,
    }
    result = review_benchmark.ReviewBenchmarkResult(
        shape={"layers": 1},
        target="Demo",
        cold=_measurement("cold", peak_kb=50 * 1024, work_counts=good_cold_work),
        warm=_measurement("warm", peak_kb=120 * 1024, work_counts=good_warm_work),
        parity=False,
    )
    failures = review_benchmark.DEFAULT_REVIEW_BUDGET.failures(result)
    assert any("digests differ" in failure for failure in failures)
    assert any("warm peak RSS" in failure for failure in failures)
    assert not any("cold peak RSS" in failure for failure in failures)


def test_review_benchmark_main_returns_nonzero_on_parity_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_counts = {
        "declaration_index_candidates": 0,
        "tree_nodes_indexed": 0,
        "definition_source_slices": 0,
        "impact_blocks_scanned": 0,
        "review_loads": 0,
        "review_cache_hits": 2,
    }
    result = review_benchmark.ReviewBenchmarkResult(
        shape={"layers": 1},
        target="Demo",
        cold=_measurement(
            "cold", peak_kb=50 * 1024, work_counts={**work_counts, "review_loads": 2, "review_cache_hits": 0}
        ),
        warm=_measurement("warm", peak_kb=50 * 1024, work_counts=work_counts),
        parity=False,
    )

    def fake_isolate(_root: Path) -> None:
        return None

    def fake_run(
        _work_dir: Path, *, shape: review_benchmark.ParametricShape = review_benchmark.DEFAULT_SHAPE
    ) -> review_benchmark.ReviewBenchmarkResult:
        del shape
        return result

    monkeypatch.setattr(review_benchmark, "_isolate_environment", fake_isolate)
    monkeypatch.setattr(review_benchmark, "run_review_benchmark", fake_run)
    assert review_benchmark.main(["--work-dir", str(tmp_path / "work")]) == 1
    assert '"parity": false' in capsys.readouterr().out


def test_current_rss_kb_parses_proc_status_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        review_benchmark,
        "_proc_status_text",
        lambda: "Name:\tpython\nVmRSS:\t4096 kB\n",
    )
    assert review_benchmark._current_rss_kb() == 4096
    monkeypatch.setattr(review_benchmark, "_proc_status_text", lambda: "Name:\tpython\n")
    assert review_benchmark._current_rss_kb() is None
    monkeypatch.setattr(review_benchmark, "_proc_status_text", lambda: None)
    assert review_benchmark._current_rss_kb() is None

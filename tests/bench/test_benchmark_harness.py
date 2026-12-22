# pyright: reportPrivateUsage=false, reportUnknownMemberType=false
"""Structural tests for the benchmark generator and within-run ratio gates."""

from __future__ import annotations

from pathlib import Path

import pytest

from bench import generate_project as generator
from bench import run_benchmark as benchmark
from sattlint.cache import analysis_report_cache_generation


def _measurement(
    spec: benchmark.ScenarioSpec,
    samples: dict[benchmark.Mode, list[float]],
    *,
    total_lines: int,
) -> benchmark.ScenarioMeasurement:
    return benchmark.ScenarioMeasurement(
        spec=spec,
        total_lines=total_lines,
        timings=benchmark.ModeTimings(
            samples_ms={mode: tuple(values) for mode, values in samples.items()},
        ),
        units=spec.units,
        lines_per_unit=spec.lines_per_unit,
    )


def test_default_scenarios_include_the_parametric_closure_shape() -> None:
    args = benchmark._build_parser().parse_args([])
    specs = benchmark._scenario_specs(args)
    closure = {spec.name: spec for spec in specs}["closure"]
    assert closure.shape == "parametric"
    assert closure.parametric_shape is not None
    structure = generator._parametric_structure(closure.parametric_shape).as_dict()
    assert structure == {
        "targets": 2,
        "module_type_definitions": 96,
        "record_definitions": 96,
        "concrete_contexts": 288,
        "mapping_links": 864,
        "unique_mapping_links": 432,
        "graphics_companions": 0,
        "expected_findings": 390,
    }


def test_the_large_fixture_shape_meets_its_structural_floors() -> None:
    args = benchmark._build_parser().parse_args([])
    shape = benchmark._large_fixture_shape(args)
    structure = generator._parametric_structure(shape)
    assert structure.targets >= 1
    assert structure.module_type_definitions >= benchmark.DEFAULT_LARGE_MIN_DEFINITIONS
    assert structure.record_definitions >= benchmark.DEFAULT_LARGE_MIN_RECORD_DEFINITIONS
    assert structure.concrete_contexts >= benchmark.DEFAULT_LARGE_MIN_CONTEXTS
    assert structure.mapping_links >= benchmark.DEFAULT_LARGE_MIN_MAPPING_LINKS
    assert structure.unique_mapping_links >= benchmark.DEFAULT_LARGE_MIN_UNIQUE_LINKS
    assert structure.graphics_companions >= benchmark.DEFAULT_LARGE_MIN_GRAPHICS_COMPANIONS


def test_parametric_generation_is_deterministic_and_edits_only_one_unit(tmp_path: Path) -> None:
    shape = generator.ParametricShape(
        layers=2,
        units_per_layer=1,
        instances_per_unit=1,
        nested_instances=1,
        body_repetitions=1,
        types_per_unit=2,
    )
    first = generator.generate_parametric_project(tmp_path / "first", shape=shape)
    second = generator.generate_parametric_project(tmp_path / "second", shape=shape)
    first_files = sorted(path.relative_to(first.root) for path in first.root.rglob("*") if path.is_file())
    second_files = sorted(path.relative_to(second.root) for path in second.root.rglob("*") if path.is_file())
    assert first_files == second_files
    for relative in first_files:
        assert (first.root / relative).read_bytes() == (second.root / relative).read_bytes()
    assert first.structure.as_dict() == {
        "targets": 1,
        "module_type_definitions": 4,
        "record_definitions": 4,
        "concrete_contexts": 4,
        "mapping_links": 12,
        "unique_mapping_links": 12,
        "graphics_companions": 0,
        "expected_findings": 15,
    }

    edited = generator.generate_parametric_project(tmp_path / "edited", shape=shape)
    benchmark.edit_one_unit(edited)
    changed = [
        relative
        for relative in first_files
        if (edited.root / relative).read_bytes() != (first.root / relative).read_bytes()
    ]
    assert changed == [Path(edited.edit_relative_path)]


def test_ratio_checks_pair_samples_per_repetition_before_taking_the_median() -> None:
    small_spec = benchmark.ScenarioSpec("small", 1, 1, benchmark.MODES)
    large_spec = benchmark.ScenarioSpec("large", 4, 1, benchmark.MODES)
    dense_spec = benchmark.ScenarioSpec("dense", 1, 4, benchmark.WARM_MODES)
    edit_spec = benchmark.ScenarioSpec("edit", 1, 1, ("edit",))
    small = _measurement(
        small_spec,
        {
            "cold": [100.0, 1000.0],
            "warm": [10.0, 200.0],
            "no_cache": [50.0, 100.0],
            "refresh_ast": [70.0, 700.0],
            "saved": [20.0, 200.0],
        },
        total_lines=100,
    )
    large = _measurement(
        large_spec,
        {
            "cold": [100.0, 1000.0],
            "warm": [20.0, 400.0],
            "no_cache": [60.0, 120.0],
            "refresh_ast": [60.0, 600.0],
            "saved": [25.0, 250.0],
        },
        total_lines=400,
    )
    dense = _measurement(
        dense_spec,
        {"cold": [100.0, 1000.0], "warm": [10.0, 200.0]},
        total_lines=400,
    )
    edit = _measurement(edit_spec, {"edit": [20.0, 200.0]}, total_lines=100)
    measurements = {"small": small, "large": large, "dense": dense, "edit": edit}

    checks = benchmark._ratio_checks(measurements, benchmark.RATIO_LIMITS)

    # Median of paired ratios (0.1, 0.2) is 0.15, not median(warm)/median(cold).
    assert benchmark._paired_mode_ratio(small, "warm", "cold") == pytest.approx(0.15)
    assert checks["warm_over_cold"].details["small"] == pytest.approx(0.15)
    assert checks["warm_over_cold"].value == pytest.approx(0.30)
    # Refresh ratios are (0.7, 0.7) and no-cache ratios are (0.5, 0.1) and (0.6, 0.12).
    assert checks["refresh_over_cold"].details["small"] == pytest.approx(0.7)
    assert checks["graph_warm_over_cold"].details["large"] == pytest.approx(0.36)
    # Dense and small warm samples are identical, so per-line cost is 1/4.
    assert checks["per_line_cost"].value == pytest.approx(0.25)


def test_parametric_correctness_uses_the_structural_finding_floor() -> None:
    structure = generator.StructuralCounts(
        targets=2,
        module_type_definitions=8,
        concrete_contexts=24,
        mapping_links=72,
        unique_mapping_links=36,
        expected_findings=38,
    )
    generated_project = generator.GeneratedProject(
        root=Path("unused"),
        units=4,
        lines_per_unit=10,
        total_lines=40,
        expected_targets=2,
        expected_findings=38,
        structure=structure,
        shape="parametric",
    )
    document: dict[str, object] = {
        "command": "analyze",
        "project": {"targets": ["Layer1Unit0", "Layer1Unit1"]},
        "summary": {"targets": 2, "findings": 38, "by_kind": {"unused": 38}},
        "failures": [],
    }
    benchmark._assert_correct(document, generated_project)
    low: dict[str, object] = {
        "command": "analyze",
        "project": {"targets": ["Layer1Unit0", "Layer1Unit1"]},
        "summary": {"targets": 2, "findings": 37, "by_kind": {"unused": 37}},
        "failures": [],
    }
    with pytest.raises(benchmark.BenchmarkError, match="at least 38 findings"):
        benchmark._assert_correct(low, generated_project)


def test_cache_stats_counts_only_the_active_report_generation(tmp_path: Path) -> None:
    env = {"XDG_CACHE_HOME": str(tmp_path / "cache")}
    cache_root = tmp_path / "cache" / "sattlint"
    parser_cache = cache_root / "file_ast"
    parser_cache.mkdir(parents=True)
    (parser_cache / "unit.pickle").write_bytes(b"g" * 10)
    (cache_root / "graph.pickle").write_bytes(b"not-parser-cache")
    active = cache_root / "analysis_reports" / analysis_report_cache_generation()
    active.mkdir(parents=True)
    (active / "report.pickle").write_bytes(b"r" * 5)
    (active / "report.manifest.json").write_text("{}", encoding="utf-8")
    stale = cache_root / "analysis_reports" / "v0-p0.0.1"
    stale.mkdir(parents=True)
    (stale / "stale.pickle").write_bytes(b"s" * 999)
    runs = cache_root / "runs"
    runs.mkdir()
    (runs / "run.json").write_text("{}", encoding="utf-8")

    stats = benchmark._cache_stats(env)

    assert stats.ast_entries == 1
    assert stats.ast_bytes == 10
    assert stats.max_ast_payload_bytes == 10
    assert stats.report_entries == 1
    assert stats.report_bytes == 5
    assert stats.manifest_entries == 1
    assert stats.run_records == 1


def test_isolated_env_uses_only_fresh_paths_and_strips_profiling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SATTLINT_PROFILE", "1")
    monkeypatch.setenv("SATTLINT_PROFILE_ANALYZERS", "1")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "user-cache"))
    root = tmp_path / "isolated"
    source_root = tmp_path / "src-tree"
    env = benchmark._isolated_env(root, source_root)

    assert "SATTLINT_PROFILE" not in env
    assert "SATTLINT_PROFILE_ANALYZERS" not in env
    assert Path(env["HOME"]) == root / "home"
    assert Path(env["XDG_CACHE_HOME"]) == root / "cache"
    assert Path(env["PYTHONPATH"]) == source_root
    assert env["PYTHONHASHSEED"] == "0"
    assert not str(env["XDG_CACHE_HOME"]).startswith(str(tmp_path / "user-cache"))


def test_harness_self_check_passes() -> None:
    assert benchmark._run_self_check() == 0


def test_graphics_companions_are_generated_within_the_structure(tmp_path: Path) -> None:
    shape = generator.ParametricShape(
        layers=2,
        units_per_layer=1,
        instances_per_unit=1,
        nested_instances=1,
        types_per_unit=1,
        graphics_companions=2,
    )
    generated = generator.generate_parametric_project(tmp_path / "graphics", shape=shape)

    companions = sorted(generated.root.rglob("*.g"))
    assert len(companions) == 2
    assert generated.structure.graphics_companions == 2
    assert all("#" not in path.read_text(encoding="utf-8") for path in companions)

    invalid = generator.ParametricShape(
        layers=2,
        units_per_layer=1,
        instances_per_unit=1,
        nested_instances=1,
        types_per_unit=1,
        graphics_companions=3,
    )
    with pytest.raises(ValueError, match="graphics_companions must be between 0 and 2"):
        invalid.validated()

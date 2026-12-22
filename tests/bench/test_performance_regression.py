"""End-to-end resource regressions for large structural projects.

The small fixtures in the rest of the benchmark suite are useful for ratios,
but they did not model a project whose scoped picture carries hundreds of
module-type and record definitions, deep dependency module-type expansion,
repeated module-type bodies, graphics companions, or inspect queries over
thousands of instances. These tests deliberately run production entry points
in a child process and kill them when they exceed a hard RSS or wall-time
ceiling, so a superlinear or retained-object regression fails quickly instead
of consuming gigabytes or hanging a CI worker.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bench import generate_project as generator
from sattlint.config.types import ConfigDict

pytestmark = pytest.mark.slow

_REPO_ROOT = Path(__file__).resolve().parents[2]
_STRESS_SHAPE = generator.ParametricShape(
    layers=2,
    units_per_layer=1,
    instances_per_unit=3,
    nested_instances=3,
    body_repetitions=1,
    types_per_unit=250,
    graphics_companions=2,
)
_ANALYZE_MAX_SECONDS = 90.0
_ANALYZE_MAX_RSS_MB = 768.0
_INSPECT_MAX_SECONDS = 30.0
_INSPECT_MAX_RSS_MB = 512.0


def _write_project(tmp_path: Path) -> tuple[Path, generator.GeneratedProject]:
    generated = generator.generate_parametric_project(tmp_path / "stress" / "project", shape=_STRESS_SHAPE)
    return generated.project_file, generated


def _environment(tmp_path: Path) -> dict[str, str]:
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
        directory = tmp_path / "stress" / leaf
        directory.mkdir(parents=True, exist_ok=True)
        env[variable] = str(directory)
    env["PYTHONPATH"] = str(_REPO_ROOT / "src")
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _rss_mib(pid: int) -> int:
    status = Path(f"/proc/{pid}/status")
    try:
        for line in status.read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) // 1024
    except OSError:
        return 0
    return 0


def _run_capped(
    args: list[str],
    *,
    env: dict[str, str],
    max_seconds: float,
    max_rss_mb: float,
    label: str,
) -> tuple[float, int, str, str]:
    process = subprocess.Popen(
        [sys.executable, "-m", "sattlint", *args],
        cwd=_REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    started = time.perf_counter()
    peak_rss = 0
    reason: str | None = None
    try:
        while process.poll() is None:
            peak_rss = max(peak_rss, _rss_mib(process.pid))
            elapsed = time.perf_counter() - started
            if elapsed > max_seconds:
                reason = f"{label} exceeded {max_seconds:.1f}s (elapsed {elapsed:.1f}s)"
                process.kill()
                break
            if peak_rss > max_rss_mb:
                reason = f"{label} exceeded {max_rss_mb:.0f} MB RSS (observed {peak_rss} MB)"
                process.kill()
                break
            time.sleep(0.05)
        stdout, stderr = process.communicate(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    elapsed = time.perf_counter() - started
    if reason is not None:
        pytest.fail(f"{reason}\nstdout: {stdout[-2000:]}\nstderr: {stderr[-4000:]}")
    assert process.returncode == 0, f"{label} exited {process.returncode}:\n{stderr[-4000:]}"
    return elapsed, peak_rss, stdout, stderr


def _project_payload(project_file: Path) -> ConfigDict:
    from sattlint.project.io import load_project as load_project_file  # noqa: PLC0415

    return load_project_file(project_file).to_default_merged_config_dict()


@pytest.mark.timeout(240)
def test_large_structural_project_analysis_and_inspect_stay_bounded(tmp_path: Path) -> None:
    project_file, generated = _write_project(tmp_path)
    payload = _project_payload(project_file)
    target = str(payload["analyzed_programs_and_libraries"][0])
    assert target == "Layer1Unit0"
    assert generated.structure.module_type_definitions >= 400
    assert generated.structure.record_definitions >= 400
    assert generated.structure.concrete_contexts >= 3000
    assert generated.structure.graphics_companions >= 2
    graphics_files = sorted(generated.root.rglob("*.g"))
    assert len(graphics_files) == generated.structure.graphics_companions
    env = _environment(tmp_path)
    analyze_output = tmp_path / "analyze.json"

    analyze_elapsed, analyze_rss, _stdout, _stderr = _run_capped(
        [
            "analyze",
            "--project",
            str(project_file),
            "--no-cache",
            "--no-save",
            "--fail-on",
            "none",
            "--format",
            "json",
            "--quiet",
            "--output",
            str(analyze_output),
        ],
        env=env,
        max_seconds=_ANALYZE_MAX_SECONDS,
        max_rss_mb=_ANALYZE_MAX_RSS_MB,
        label="stress analyze",
    )
    document = json.loads(analyze_output.read_text(encoding="utf-8"))
    assert document["summary"]["targets"] == generated.structure.targets
    assert document["summary"]["findings"] >= generated.structure.expected_findings
    assert document["summary"]["by_kind"]["picture_display_paths.unresolved"] >= 1
    assert document["status"] == "ok"
    assert document["summary"]["completeness"]["failed"] == []

    for subcommand, minimum in (
        ("modules", generated.structure.concrete_contexts // 2),
        ("mappings", generated.structure.mapping_links // 2),
    ):
        inspect_output = tmp_path / f"inspect-{subcommand}.json"
        inspect_elapsed, inspect_rss, _stdout, _stderr = _run_capped(
            [
                "inspect",
                subcommand,
                "--project",
                str(project_file),
                "--target",
                target,
                "--format",
                "json",
                "--quiet",
                "--output",
                str(inspect_output),
            ],
            env=env,
            max_seconds=_INSPECT_MAX_SECONDS,
            max_rss_mb=_INSPECT_MAX_RSS_MB,
            label=f"stress inspect {subcommand}",
        )
        inspected = json.loads(inspect_output.read_text(encoding="utf-8"))
        assert inspected["count"] == len(inspected["records"])
        assert inspected["count"] >= minimum
        assert inspect_elapsed <= _INSPECT_MAX_SECONDS
        assert inspect_rss <= _INSPECT_MAX_RSS_MB
    assert analyze_elapsed <= _ANALYZE_MAX_SECONDS
    assert analyze_rss <= _ANALYZE_MAX_RSS_MB

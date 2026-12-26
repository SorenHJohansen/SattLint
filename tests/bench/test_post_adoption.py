# pyright: reportPrivateUsage=false
"""Post-adoption benchmark scenario builders and result parsing."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from bench import post_adoption


@pytest.fixture
def isolated_env_root(tmp_path: Path) -> Path:
    return tmp_path / "env"


def test_self_check_and_parser_options() -> None:
    parser = post_adoption._build_parser()
    args = parser.parse_args([])
    assert args.self_check is False
    assert args.keep_work_dir is False
    assert post_adoption._self_check() == 0
    assert post_adoption.main(["--self-check"]) == 0


def test_generated_post_adoption_projects_are_deterministic(tmp_path: Path) -> None:
    first, target = post_adoption._many_instance_project(tmp_path / "first")
    second, other_target = post_adoption._many_instance_project(tmp_path / "second")
    assert target == other_target == "Layer0Unit0"
    first_files = sorted(path.relative_to(first.root) for path in first.root.rglob("*") if path.is_file())
    second_files = sorted(path.relative_to(second.root) for path in second.root.rglob("*") if path.is_file())
    assert first_files == second_files
    for relative in first_files:
        assert (first.root / relative).read_bytes() == (second.root / relative).read_bytes()

    simple, review_project = post_adoption._prepare_simple_projects(tmp_path / "simple-projects")
    assert simple.project_file.is_file()
    assert review_project.is_file()
    official_000 = (review_project.parent / "libs" / "BenchUnit000.x").read_text(encoding="utf-8")
    official_001 = (review_project.parent / "libs" / "BenchUnit001.x").read_text(encoding="utf-8")
    assert "Acc = Acc + 1;" in official_000
    assert "Acc = Acc + 1;" not in official_001


def test_isolated_env_creates_private_parser_cache_directory(isolated_env_root: Path) -> None:
    env = post_adoption._isolated_env(isolated_env_root, Path("/tmp/source-root"))
    cache_root = Path(env["XDG_CACHE_HOME"]) / "sattlint"
    assert cache_root.is_dir()
    if stat.S_IMODE(cache_root.stat().st_mode) != 0o700:
        pytest.skip("mode bits are not meaningful on this platform")
    assert env["XDG_CONFIG_HOME"].endswith("config")
    assert env["PYTHONPATH"] == "/tmp/source-root"


def test_command_measurement_helpers_validate_json_and_failures(
    tmp_path: Path,
    isolated_env_root: Path,
) -> None:
    env = post_adoption._isolated_env(isolated_env_root, Path("/tmp/source-root"))
    ok = post_adoption._measure_single(
        "json-ok",
        [sys.executable, "-c", "print('{}')"],
        cwd=tmp_path,
        env=env,
        timeout=10.0,
    )
    assert ok.name == "json-ok"
    assert ok.elapsed_ms >= 0.0
    assert ok.as_dict()["name"] == "json-ok"
    assert ok.peak_mb is None or ok.peak_mb >= 0.0

    with pytest.raises(RuntimeError, match="output was not JSON"):
        post_adoption._measure_single(
            "bad-json",
            [sys.executable, "-c", "print('not json')"],
            cwd=tmp_path,
            env=env,
            timeout=10.0,
        )

    with pytest.raises(RuntimeError, match="command exited 3"):
        post_adoption._measure_single(
            "failing",
            [sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"],
            cwd=tmp_path,
            env=env,
            timeout=10.0,
        )


def test_profile_counter_extraction_and_result_document(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    profile_path = tmp_path / "profile.jsonl"
    profile_path.write_text(
        "\n".join(
            [
                json.dumps({"operation": "checks", "payload": {"counters": {"report_probes": 9}}}),
                json.dumps(
                    {
                        "operation": "inspect",
                        "payload": {
                            "counters": {"ast_cache_hits": 2, "ast_cache_misses": 1, "parser_cache_enabled": True}
                        },
                    }
                ),
                json.dumps(
                    {
                        "operation": "inspect",
                        "payload": {
                            "counters": {"ast_cache_hits": 3, "ast_cache_misses": 0, "parser_cache_enabled": False}
                        },
                    }
                ),
                "not-json",
                json.dumps({"operation": "inspect", "payload": {}}),
            ]
        ),
        encoding="utf-8",
    )
    counters = post_adoption._inspect_profile_counters(profile_path)
    assert len(counters) == 2
    assert post_adoption._counter_int(counters[0], "ast_cache_hits") == 2
    assert post_adoption._counter_optional_bool(counters[1], "parser_cache_enabled") is False
    with pytest.raises(RuntimeError, match="missing or not an integer"):
        post_adoption._counter_int(counters[0], "missing")
    assert post_adoption._counter_optional_bool(counters[0], "missing") is None

    measurement = post_adoption.CommandMeasurement(
        name="scenario",
        command="sattlint analyze",
        elapsed_ms=12.5,
        peak_kb=2048,
    )
    cache = post_adoption.ParserCacheMeasurement(
        cold=measurement,
        warm=measurement,
        ast_entries=1,
        ast_bytes=64,
        cold_ast_hits=0,
        cold_ast_misses=1,
        warm_ast_hits=1,
        warm_ast_misses=0,
        parser_cache_enabled=True,
    )
    result = post_adoption.PostAdoptionResult(
        many_instance_fanout=measurement,
        inspect_filtered=measurement,
        semantic_query_references_off=measurement,
        change_review=measurement,
        parser_cache=cache,
    )
    post_adoption.print_result(result)
    captured = capsys.readouterr().out
    assert "Post-adoption benchmark scenarios:" in captured
    assert "scenario" in captured
    assert cache.as_dict()["warm_over_cold"] == 1.0
    assert result.as_dict()["parser_cache"] == cache.as_dict()

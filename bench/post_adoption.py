# pyright: reportPrivateUsage=false, reportUnknownArgumentType=false
"""Post-adoption benchmark scenarios for parser-system costs.

Each scenario runs the real ``sattlint`` CLI in an isolated subprocess with a
fresh HOME and XDG tree, matching the existing analysis benchmark. The
scenarios cover many-instance fan-out, filtered inspect commands, a semantic
query that does not build the references family, Change Review generation, and
parser AST cache cold and warm loads.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import sattlint

from . import run_benchmark as benchmark
from .generate_project import GeneratedProject, ParametricShape, generate_parametric_project, generate_project

__all__ = [
    "CommandMeasurement",
    "ParserCacheMeasurement",
    "PostAdoptionResult",
    "main",
    "print_result",
    "run_post_adoption_benchmark",
]


@dataclass(frozen=True, slots=True)
class CommandMeasurement:
    """One measured scenario command or command sequence."""

    name: str
    command: str
    elapsed_ms: float
    peak_kb: int | None

    @property
    def peak_mb(self) -> float | None:
        return None if self.peak_kb is None else self.peak_kb / 1024.0

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "command": self.command,
            "elapsed_ms": round(self.elapsed_ms, 3),
            "peak_kb": self.peak_kb,
        }


@dataclass(frozen=True, slots=True)
class ParserCacheMeasurement:
    """Cold and warm parser-cache loads for one unchanged generated project."""

    cold: CommandMeasurement
    warm: CommandMeasurement
    ast_entries: int
    ast_bytes: int
    cold_ast_hits: int
    cold_ast_misses: int
    warm_ast_hits: int
    warm_ast_misses: int
    parser_cache_enabled: bool | None

    def as_dict(self) -> dict[str, object]:
        return {
            "cold": self.cold.as_dict(),
            "warm": self.warm.as_dict(),
            "warm_over_cold": round(self.warm.elapsed_ms / self.cold.elapsed_ms, 4)
            if self.cold.elapsed_ms > 0.0
            else None,
            "ast_entries": self.ast_entries,
            "ast_bytes": self.ast_bytes,
            "cold_ast_hits": self.cold_ast_hits,
            "cold_ast_misses": self.cold_ast_misses,
            "warm_ast_hits": self.warm_ast_hits,
            "warm_ast_misses": self.warm_ast_misses,
            "parser_cache_enabled": self.parser_cache_enabled,
        }


@dataclass(frozen=True, slots=True)
class PostAdoptionResult:
    """All post-adoption benchmark scenario measurements."""

    many_instance_fanout: CommandMeasurement
    inspect_filtered: CommandMeasurement
    semantic_query_references_off: CommandMeasurement
    change_review: CommandMeasurement
    parser_cache: ParserCacheMeasurement

    def as_dict(self) -> dict[str, object]:
        return {
            "many_instance_fanout": self.many_instance_fanout.as_dict(),
            "inspect_filtered": self.inspect_filtered.as_dict(),
            "semantic_query_references_off": self.semantic_query_references_off.as_dict(),
            "change_review": self.change_review.as_dict(),
            "parser_cache": self.parser_cache.as_dict(),
        }


def _source_root() -> Path:
    package_file = getattr(sattlint, "__file__", None)
    if not isinstance(package_file, str):
        raise RuntimeError("cannot locate the imported sattlint package")
    return Path(package_file).resolve().parent.parent


def _command_text(command: Sequence[str]) -> str:
    return " ".join(command)


def _assert_ok(command: Sequence[str], returncode: int, stderr_path: Path) -> None:
    if returncode == 0:
        return
    detail = stderr_path.read_text(encoding="utf-8", errors="replace").strip() if stderr_path.is_file() else ""
    tail = "\n".join(detail.splitlines()[-8:])
    raise RuntimeError(f"command exited {returncode}: {_command_text(command)}\n{tail}")


def _run_command(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
    profile: bool = False,
) -> tuple[int | None, float, str]:
    """Run one CLI command, returning peak RSS (Linux only), wall time, and stdout."""
    run_env = dict(env)
    if profile:
        run_env["SATTLINT_PROFILE"] = "1"
    stdout_path = cwd / f".bench-stdout-{time.perf_counter_ns()}.json"
    stderr_path = cwd / f".bench-stderr-{time.perf_counter_ns()}.txt"
    with stdout_path.open("wb") as stdout_handle, stderr_path.open("wb") as stderr_handle:
        started = time.perf_counter()
        process = subprocess.Popen(
            list(command),
            cwd=cwd,
            env=run_env,
            stdout=stdout_handle,
            stderr=stderr_handle,
        )
        peak_kb = 0
        sampled = False
        try:
            while process.poll() is None:
                current = benchmark._read_vm_hwm_kb(process.pid)
                if current is not None:
                    sampled = True
                    peak_kb = max(peak_kb, current)
                if time.perf_counter() - started > timeout:
                    process.kill()
                    process.wait()
                    raise RuntimeError(f"command timed out after {timeout:.0f}s: {_command_text(command)}")
                time.sleep(0.02)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
    _assert_ok(command, process.returncode, stderr_path)
    stdout = stdout_path.read_text(encoding="utf-8", errors="replace")
    stdout_path.unlink(missing_ok=True)
    stderr_path.unlink(missing_ok=True)
    return (peak_kb if sampled else None), elapsed_ms, stdout


def _assert_json_command(stdout: str) -> Mapping[str, object]:
    try:
        decoded = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError("benchmark command output was not JSON") from error
    return benchmark._mapping(decoded, "command output")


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
    # The parser caches only accept a private 0700 cache root. Pre-create the
    # SattLint cache directory that way so these scenarios measure the parser
    # cache itself rather than a fresh-directory permission refusal.
    sattlint_cache = root / "cache" / "sattlint"
    sattlint_cache.mkdir(parents=True, exist_ok=True)
    sattlint_cache.chmod(0o700)
    temporary = root / "tmp"
    temporary.mkdir(parents=True, exist_ok=True)
    env["TMPDIR"] = str(temporary)
    env["TEMP"] = str(temporary)
    env["TMP"] = str(temporary)
    env["PYTHONPATH"] = str(source_root)
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _cli_command(*arguments: str) -> list[str]:
    return [sys.executable, "-m", "sattlint", *arguments]


def _measure_single(
    name: str,
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
    expect_json: bool = True,
    profile: bool = False,
) -> CommandMeasurement:
    peak_kb, elapsed_ms, stdout = _run_command(
        command,
        cwd=cwd,
        env=env,
        timeout=timeout,
        profile=profile,
    )
    if expect_json:
        _assert_json_command(stdout)
    return CommandMeasurement(
        name=name,
        command=_command_text(command),
        elapsed_ms=elapsed_ms,
        peak_kb=peak_kb,
    )


def _many_instance_project(root: Path) -> tuple[GeneratedProject, str]:
    shape = ParametricShape(
        layers=1,
        units_per_layer=1,
        instances_per_unit=6,
        nested_instances=1,
        types_per_unit=2,
    )
    generated = generate_parametric_project(root, shape=shape)
    return generated, "Layer0Unit0"


def _prepare_simple_projects(root: Path) -> tuple[GeneratedProject, Path]:
    simple = generate_project(root / "simple", units=2, lines_per_unit=40)
    review = generate_project(root / "review", units=2, lines_per_unit=40)
    for source_path in sorted((review.root / "libs").glob("*.s")):
        text = source_path.read_text(encoding="utf-8")
        if source_path.stem == "BenchUnit000":
            text = text.replace("Acc = Acc + Input;", "Acc = Acc + 1;", 1)
        source_path.with_suffix(".x").write_text(text, encoding="utf-8", newline="\n")
    return simple, review.project_file


def _inspect_profile_counters(profile_path: Path) -> list[Mapping[str, object]]:
    counters: list[Mapping[str, object]] = []
    if not profile_path.is_file():
        return counters
    for line in profile_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            raw_event = json.loads(line)
        except json.JSONDecodeError:
            continue
        event = benchmark._mapping(raw_event, "profile event")
        if event.get("operation") != "inspect":
            continue
        payload = benchmark._mapping(event.get("payload"), "profile payload")
        raw_counters = payload.get("counters")
        if isinstance(raw_counters, dict):
            counters.append(benchmark._mapping(raw_counters, "profile counters"))
    return counters


def _counter_int(counters: Mapping[str, object], key: str) -> int:
    value = counters.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise RuntimeError(f"profile counter {key!r} is missing or not an integer")
    return value


def _counter_optional_bool(counters: Mapping[str, object], key: str) -> bool | None:
    value = counters.get(key)
    return value if isinstance(value, bool) else None


def run_post_adoption_benchmark(
    work_dir: Path,
    *,
    timeout: float = 180.0,
    source_root: Path | None = None,
) -> PostAdoptionResult:
    """Run every post-adoption scenario and return typed measurements."""
    work_dir.mkdir(parents=True, exist_ok=True)
    resolved_source = _source_root() if source_root is None else source_root

    fanout_project, fanout_target = _many_instance_project(work_dir / "fanout")
    fanout_env = _isolated_env(work_dir / "env-fanout", resolved_source)
    fanout_command = _cli_command(
        "analyze",
        "--project",
        str(fanout_project.project_file),
        "--target",
        fanout_target,
        "--analyzer",
        "variables",
        "--analyzer",
        "datatype-fields",
        "--analyzer",
        "same-cycle",
        "--analyzer",
        "sfc",
        "--analyzer",
        "dataflow",
        "--no-cache",
        "--no-save",
        "--fail-on",
        "none",
        "--format",
        "json",
        "--quiet",
    )
    many = _measure_single(
        "many-instance-fan-out",
        fanout_command,
        cwd=fanout_project.root,
        env=fanout_env,
        timeout=timeout,
    )

    simple, review_project_file = _prepare_simple_projects(work_dir / "projects")
    inspect_commands = (
        _cli_command(
            "inspect",
            "modules",
            "--project",
            str(simple.project_file),
            "--target",
            "BenchUnit000",
            "--module",
            "BenchUnit000.Worker1",
            "--limit",
            "5",
            "--format",
            "json",
        ),
        _cli_command(
            "inspect",
            "mappings",
            "--project",
            str(simple.project_file),
            "--target",
            "BenchUnit000",
            "--module",
            "BenchUnit000.Worker1",
            "--limit",
            "5",
            "--format",
            "json",
        ),
        _cli_command(
            "inspect",
            "symbol",
            "--project",
            str(simple.project_file),
            "--target",
            "BenchUnit000",
            "--name",
            "Acc",
            "--limit",
            "2",
            "--format",
            "json",
        ),
        _cli_command(
            "inspect",
            "references",
            "--project",
            str(simple.project_file),
            "--target",
            "BenchUnit000",
            "--name",
            "Acc",
            "--limit",
            "5",
            "--format",
            "json",
        ),
    )
    filtered_total_ms = 0.0
    filtered_peak: int | None = None
    filtered_text: list[str] = []
    for index, command in enumerate(inspect_commands):
        env = _isolated_env(work_dir / f"env-inspect-{index}", resolved_source)
        measurement = _measure_single(
            f"inspect-filtered-{index}",
            command,
            cwd=simple.root,
            env=env,
            timeout=timeout,
        )
        filtered_total_ms += measurement.elapsed_ms
        if measurement.peak_kb is not None:
            filtered_peak = max(filtered_peak or 0, measurement.peak_kb)
        filtered_text.append(measurement.command)
    filtered = CommandMeasurement(
        name="inspect-filtered",
        command=" ; ".join(filtered_text),
        elapsed_ms=filtered_total_ms,
        peak_kb=filtered_peak,
    )

    semantic_env = _isolated_env(work_dir / "env-semantic", resolved_source)
    semantic_command = _cli_command(
        "inspect",
        "calls",
        "--project",
        str(simple.project_file),
        "--target",
        "BenchUnit000",
        "--format",
        "json",
    )
    semantic = _measure_single(
        "semantic-query-references-off",
        semantic_command,
        cwd=simple.root,
        env=semantic_env,
        timeout=timeout,
    )

    review_env = _isolated_env(work_dir / "env-review", resolved_source)
    review_output = work_dir / "review-output"
    review_command = _cli_command(
        "review",
        "--project",
        str(review_project_file),
        "--target",
        "BenchUnit000",
        "--output-dir",
        str(review_output),
        "--format",
        "json",
    )
    review = _measure_single(
        "change-review",
        review_command,
        cwd=review_project_file.parent,
        env=review_env,
        timeout=timeout,
    )

    cache_env = _isolated_env(work_dir / "env-parser-cache", resolved_source)
    cache_command = _cli_command(
        "inspect",
        "modules",
        "--project",
        str(simple.project_file),
        "--target",
        "BenchUnit000",
        "--limit",
        "1",
        "--format",
        "json",
    )
    cold = _measure_single(
        "parser-cache-cold",
        cache_command,
        cwd=simple.root,
        env=cache_env,
        timeout=timeout,
        profile=True,
    )
    warm = _measure_single(
        "parser-cache-warm",
        cache_command,
        cwd=simple.root,
        env=cache_env,
        timeout=timeout,
        profile=True,
    )
    profile_path = Path(cache_env["XDG_CACHE_HOME"]) / "sattlint" / "profile" / "profile.jsonl"
    counters = _inspect_profile_counters(profile_path)
    if len(counters) < 2:
        raise RuntimeError("parser cache scenario did not record two inspect profile events")
    cold_counters, warm_counters = counters[-2], counters[-1]
    cache_stats = benchmark._cache_stats(cache_env)
    parser_cache = ParserCacheMeasurement(
        cold=cold,
        warm=warm,
        ast_entries=cache_stats.ast_entries,
        ast_bytes=cache_stats.ast_bytes,
        cold_ast_hits=_counter_int(cold_counters, "ast_cache_hits"),
        cold_ast_misses=_counter_int(cold_counters, "ast_cache_misses"),
        warm_ast_hits=_counter_int(warm_counters, "ast_cache_hits"),
        warm_ast_misses=_counter_int(warm_counters, "ast_cache_misses"),
        parser_cache_enabled=_counter_optional_bool(warm_counters, "parser_cache_enabled"),
    )

    return PostAdoptionResult(
        many_instance_fanout=many,
        inspect_filtered=filtered,
        semantic_query_references_off=semantic,
        change_review=review,
        parser_cache=parser_cache,
    )


def print_result(result: PostAdoptionResult) -> None:
    print("Post-adoption benchmark scenarios:")
    for measurement in (
        result.many_instance_fanout,
        result.inspect_filtered,
        result.semantic_query_references_off,
        result.change_review,
        result.parser_cache.cold,
        result.parser_cache.warm,
    ):
        peak = "unavailable" if measurement.peak_mb is None else f"{measurement.peak_mb:.1f} MB"
        print(f"  {measurement.name:<32} {measurement.elapsed_ms:9.1f} ms  peak {peak}")
    cache = result.parser_cache
    print(
        "  parser cache: "
        f"entries={cache.ast_entries} bytes={cache.ast_bytes} "
        f"cold hits/misses={cache.cold_ast_hits}/{cache.cold_ast_misses} "
        f"warm hits/misses={cache.warm_ast_hits}/{cache.warm_ast_misses} "
        f"enabled={cache.parser_cache_enabled}"
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Measure post-adoption parser-system scenarios.")
    parser.add_argument("--timeout", type=float, default=180.0, help="Per-command timeout in seconds.")
    parser.add_argument("--json-out", type=Path, help="Write the result document to this path.")
    parser.add_argument("--keep-work-dir", action="store_true", help="Keep generated projects and caches.")
    parser.add_argument("--self-check", action="store_true", help="Validate scenario command shapes without running.")
    return parser


def _self_check() -> int:
    commands = (
        _cli_command(
            "inspect",
            "modules",
            "--project",
            "bench.slproj",
            "--target",
            "BenchUnit000",
            "--module",
            "BenchUnit000.Worker1",
            "--limit",
            "5",
            "--format",
            "json",
        ),
        _cli_command(
            "inspect",
            "calls",
            "--project",
            "bench.slproj",
            "--target",
            "BenchUnit000",
            "--format",
            "json",
        ),
        _cli_command(
            "review",
            "--project",
            "bench.slproj",
            "--target",
            "BenchUnit000",
            "--output-dir",
            "out",
            "--format",
            "json",
        ),
    )
    for command in commands:
        if list(command[:3]) != [sys.executable, "-m", "sattlint"]:
            raise RuntimeError("scenario command must invoke sattlint as a module")
    if "--module" not in commands[0] or "--limit" not in commands[0]:
        raise RuntimeError("filtered inspect scenario must pass module and limit filters")
    if "review" not in commands[2] or "--output-dir" not in commands[2]:
        raise RuntimeError("change review scenario must target a review output directory")
    with tempfile.TemporaryDirectory(prefix="sattlint-post-adoption-selfcheck-") as temp:
        shape = ParametricShape(layers=1, units_per_layer=1, instances_per_unit=2, nested_instances=1, types_per_unit=1)
        first = generate_parametric_project(Path(temp) / "first", shape=shape)
        second = generate_parametric_project(Path(temp) / "second", shape=shape)
        first_files = sorted(path.relative_to(first.root) for path in first.root.rglob("*") if path.is_file())
        second_files = sorted(path.relative_to(second.root) for path in second.root.rglob("*") if path.is_file())
        if first_files != second_files:
            raise RuntimeError("post-adoption generator produced different file sets")
        for relative in first_files:
            if (first.root / relative).read_bytes() != (second.root / relative).read_bytes():
                raise RuntimeError(f"post-adoption generator is not deterministic: {relative}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.self_check:
        try:
            return _self_check()
        except RuntimeError as error:
            print(f"post-adoption self-check failed: {error}", file=sys.stderr)
            return 1
    work_dir = Path(tempfile.mkdtemp(prefix="sattlint-post-adoption-"))
    completed = False
    try:
        result = run_post_adoption_benchmark(work_dir, timeout=args.timeout)
        document = result.as_dict()
        if args.json_out is not None:
            benchmark._write_json(args.json_out, {"schema_version": 1, "scenarios": document})
        print_result(result)
        completed = True
        return 0
    except (RuntimeError, OSError) as error:
        print(f"post-adoption benchmark failed: {error}", file=sys.stderr)
        return 1
    finally:
        if completed and not args.keep_work_dir:
            shutil.rmtree(work_dir, ignore_errors=True)
        elif not completed:
            print(f"post-adoption work directory kept for inspection: {work_dir}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())

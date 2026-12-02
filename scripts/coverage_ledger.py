"""Render a coverage ledger from a coverage.py JSON report.

The full coverage run produces ``coverage.json``; this script turns it into the
per-file work list agents use, with missed lines and the exact branches that
were never taken.

Usage::

    python scripts/coverage_ledger.py coverage.json
    python scripts/coverage_ledger.py coverage.json --package analyzers
    python scripts/coverage_ledger.py coverage.json --file src/sattlint/core/syntax.py
    python scripts/coverage_ledger.py coverage.json --details --limit 20

Paths are normalised so the same command works for report keys written as
absolute paths, ``src/...`` paths, or Windows-style separators.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class FileCoverage:
    """Coverage counters for one measured file."""

    path: str
    statements: int
    missing_lines: tuple[int, ...]
    branches: int
    missing_branches: tuple[tuple[int, int | str], ...]

    @property
    def miss_points(self) -> int:
        return len(self.missing_lines) + len(self.missing_branches)

    @property
    def covered_points(self) -> int:
        return self.statements + self.branches - self.miss_points

    @property
    def percent(self) -> float:
        total = self.statements + self.branches
        return 100.0 if total == 0 else self.covered_points / total * 100.0


@dataclass(frozen=True)
class Ledger:
    """The measured files plus the report totals."""

    files: tuple[FileCoverage, ...]
    statements: int
    branches: int
    miss_points: int

    @property
    def percent(self) -> float:
        total = self.statements + self.branches
        return 100.0 if total == 0 else (total - self.miss_points) / total * 100.0


def normalize_path(raw: str) -> str:
    """Return a report path in POSIX form relative to the working tree."""

    path = raw.replace("\\", "/")
    if path.startswith("./"):
        path = path[2:]
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            path = candidate.resolve().relative_to(Path.cwd().resolve()).as_posix()
        except ValueError:
            path = candidate.as_posix()
    return path


def _branch_pair(raw: object) -> tuple[int, int | str]:
    if not isinstance(raw, list) or len(raw) != 2:  # pragma: no cover - report shape guard
        raise ValueError(f"unexpected branch entry: {raw!r}")
    source, target = raw
    if not isinstance(source, int) or not isinstance(target, (int, str)):  # pragma: no cover - report shape guard
        raise ValueError(f"unexpected branch entry: {raw!r}")
    return source, target


def _line_list(raw: object) -> tuple[int, ...]:
    if not isinstance(raw, list):
        return ()
    return tuple(value for value in raw if isinstance(value, int))


def load_ledger(report: dict[str, object]) -> Ledger:
    """Parse a coverage.py JSON payload into typed file records."""

    raw_files = report.get("files")
    if not isinstance(raw_files, dict):
        raise ValueError("coverage report has no 'files' object")
    files: list[FileCoverage] = []
    for raw_path, raw_entry in raw_files.items():
        if not isinstance(raw_path, str) or not isinstance(raw_entry, dict):
            continue
        summary = raw_entry.get("summary")
        if not isinstance(summary, dict):
            continue
        statements = summary.get("num_statements")
        branches = summary.get("num_branches")
        missing_branches = raw_entry.get("missing_branches")
        files.append(
            FileCoverage(
                path=normalize_path(raw_path),
                statements=statements if isinstance(statements, int) else 0,
                missing_lines=_line_list(raw_entry.get("missing_lines")),
                branches=branches if isinstance(branches, int) else 0,
                missing_branches=tuple(_branch_pair(pair) for pair in missing_branches)
                if isinstance(missing_branches, list)
                else (),
            )
        )
    files.sort(key=lambda item: (-item.miss_points, item.path))
    return _ledger(tuple(files))


def _ledger(files: tuple[FileCoverage, ...]) -> Ledger:
    return Ledger(
        files=files,
        statements=sum(item.statements for item in files),
        branches=sum(item.branches for item in files),
        miss_points=sum(item.miss_points for item in files),
    )


def filter_files(
    ledger: Ledger,
    *,
    file_filter: str | None = None,
    package: str | None = None,
    limit: int | None = None,
) -> Ledger:
    """Keep files matching an exact/prefix path or a package directory."""

    files = ledger.files
    if file_filter is not None:
        wanted = normalize_path(file_filter)
        files = tuple(item for item in files if item.path == wanted or item.path.startswith(wanted.rstrip("/") + "/"))
    if package is not None:
        prefix = f"src/sattlint/{package.strip('/')}/"
        files = tuple(
            item for item in files if item.path.startswith(prefix) or item.path == f"src/sattlint/{package}.py"
        )
    if limit is not None:
        files = files[:limit]
    return _ledger(files)


def _format_ranges(lines: tuple[int, ...]) -> str:
    if not lines:
        return "-"
    ranges: list[str] = []
    start = previous = lines[0]
    for line in lines[1:]:
        if line == previous + 1:
            previous = line
            continue
        ranges.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = line
    ranges.append(str(start) if start == previous else f"{start}-{previous}")
    return ", ".join(ranges)


def _format_branches(branches: tuple[tuple[int, int | str], ...]) -> str:
    return ", ".join(f"{source}->{target}" for source, target in branches) or "-"


def render(ledger: Ledger, *, details: bool) -> str:
    """Render a Markdown table, optionally with per-file miss details."""

    lines = [
        f"Files: {len(ledger.files)}  Statements: {ledger.statements}  Branches: {ledger.branches}  "
        f"Miss points: {ledger.miss_points}  Combined: {ledger.percent:.2f}%",
        "",
        "| Miss | Lines | Branches | Stmts | Br | Cov % | File |",
        "| ---: | ----: | -------: | ----: | -: | ----: | --- |",
    ]
    for item in ledger.files:
        lines.append(
            f"| {item.miss_points} | {len(item.missing_lines)} | {len(item.missing_branches)} | "
            f"{item.statements} | {item.branches} | {item.percent:.2f} | `{item.path}` |"
        )
        if details and item.miss_points:
            lines.append(
                f"| | `{_format_ranges(item.missing_lines)}` | `{_format_branches(item.missing_branches)}` | | | | |"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="coverage.py JSON report")
    parser.add_argument("--file", dest="file_filter", help="exact file or directory prefix")
    parser.add_argument("--package", help="package under src/sattlint, e.g. analyzers or core")
    parser.add_argument("--limit", type=int, help="show only the N files with the most misses")
    parser.add_argument("--details", action="store_true", help="print missed lines and branch pairs")
    args = parser.parse_args(argv)

    report = json.loads(args.report.read_text(encoding="utf-8"))
    if not isinstance(report, dict):
        raise SystemExit(f"{args.report}: expected a JSON object")
    ledger = filter_files(
        load_ledger(report),
        file_filter=args.file_filter,
        package=args.package,
        limit=args.limit,
    )
    print(render(ledger, details=args.details))
    return 0


if __name__ == "__main__":  # pragma: no cover - script entry point
    sys.exit(main())

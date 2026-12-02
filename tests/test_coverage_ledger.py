from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Protocol, cast

import pytest

ROOT = Path(__file__).resolve().parent.parent


class FileCoverage(Protocol):
    path: str
    statements: int
    branches: int
    miss_points: int
    percent: float


class Ledger(Protocol):
    files: tuple[FileCoverage, ...]
    statements: int
    branches: int
    miss_points: int
    percent: float


class LedgerModule(Protocol):
    def normalize_path(self, raw: str) -> str: ...

    def load_ledger(self, report: dict[str, object]) -> Ledger: ...

    def filter_files(
        self,
        ledger: Ledger,
        *,
        file_filter: str | None = None,
        package: str | None = None,
        limit: int | None = None,
    ) -> Ledger: ...

    def render(self, ledger: Ledger, *, details: bool) -> str: ...

    def main(self, argv: list[str] | None = None) -> int: ...


def _load_module() -> LedgerModule:
    spec = importlib.util.spec_from_file_location("sattlint_coverage_ledger", ROOT / "scripts" / "coverage_ledger.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load scripts/coverage_ledger.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return cast(LedgerModule, module)


LEDGER = _load_module()


def _report() -> dict[str, object]:
    return {
        "files": {
            "src/sattlint/core/syntax.py": {
                "summary": {"num_statements": 10, "num_branches": 4},
                "missing_lines": [3, 4, 9],
                "missing_branches": [[3, 4], [9, -1]],
            },
            "src\\sattlint\\utils\\text.py": {
                "summary": {"num_statements": 5, "num_branches": 2},
                "missing_lines": [],
                "missing_branches": [[5, 6]],
            },
            "tests/helper.py": {
                "summary": {"num_statements": 2, "num_branches": 0},
                "missing_lines": [],
                "missing_branches": [],
            },
        }
    }


def test_normalize_path_converts_separators_and_prefixes() -> None:
    assert LEDGER.normalize_path("./src\\sattlint\\core\\syntax.py") == "src/sattlint/core/syntax.py"
    assert LEDGER.normalize_path("src/sattlint/core/syntax.py") == "src/sattlint/core/syntax.py"


def test_load_ledger_aggregates_and_sorts_by_misses() -> None:
    ledger = LEDGER.load_ledger(_report())

    assert ledger.statements == 17
    assert ledger.branches == 6
    assert ledger.miss_points == 6
    assert [item.path for item in ledger.files] == [
        "src/sattlint/core/syntax.py",
        "src/sattlint/utils/text.py",
        "tests/helper.py",
    ]


def test_filter_files_by_package_and_file() -> None:
    ledger = LEDGER.load_ledger(_report())

    core = LEDGER.filter_files(ledger, package="core")
    utils = LEDGER.filter_files(ledger, file_filter="src/sattlint/utils")
    limited = LEDGER.filter_files(ledger, limit=1)

    assert [item.path for item in core.files] == ["src/sattlint/core/syntax.py"]
    assert [item.path for item in utils.files] == ["src/sattlint/utils/text.py"]
    assert [item.path for item in limited.files] == ["src/sattlint/core/syntax.py"]


def test_render_details_lists_missed_lines_and_branch_targets() -> None:
    ledger = LEDGER.filter_files(LEDGER.load_ledger(_report()), package="core")

    text = LEDGER.render(ledger, details=True)

    assert "| 5 | 3 | 2 | 10 | 4 |" in text
    assert "3-4, 9" in text
    assert "3->4, 9->-1" in text
    assert "Combined: 64.29%" in text


def test_main_writes_filtered_table(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps(_report()), encoding="utf-8")

    assert LEDGER.main([str(report), "--package", "core"]) == 0

    captured = capsys.readouterr()
    assert "src/sattlint/core/syntax.py" in captured.out
    assert "tests/helper.py" not in captured.out

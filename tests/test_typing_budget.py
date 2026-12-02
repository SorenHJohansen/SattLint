"""The typing-budget harness must hold the line in both directions.

``typing-budget.json`` is the repository's record of every deliberate ``Any``,
``cast``, ``object`` type position, ``# type: ignore``, and ``# pyright:``
suppression. The gate is useful
only if it fails on a new escape hatch and also fails when a cleanup leaves the
ledger stale, so the negative controls here are as important as the passing
check.

The script itself is exercised through a subprocess because ``scripts/`` is not
an importable package.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / "scripts" / "typing_budget.py"


def _run(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def _module(root: Path, source: str) -> Path:
    package = root / "src" / "pkg"
    package.mkdir(parents=True, exist_ok=True)
    module = package / "mod.py"
    module.write_text(source, encoding="utf-8")
    return module


def test_the_repository_matches_its_typing_budget() -> None:
    result = _run("--check")
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_new_any_fails_the_check(tmp_path: Path) -> None:
    module = _module(tmp_path, "value: int = 1\n")
    assert _run("--update", "--root", str(tmp_path)).returncode == 0

    module.write_text("from typing import Any\n\nvalue: Any = 1\n", encoding="utf-8")

    result = _run("--check", "--root", str(tmp_path))

    assert result.returncode == 1
    assert "not in the ledger" in result.stdout
    assert "any 1" in result.stdout


def test_update_records_a_removal_and_the_check_passes_again(tmp_path: Path) -> None:
    module = _module(tmp_path, "from typing import cast\n\nvalue = cast(int, 1)\n")
    assert _run("--update", "--root", str(tmp_path)).returncode == 0

    module.write_text("value = 1\n", encoding="utf-8")
    stale = _run("--check", "--root", str(tmp_path))
    assert stale.returncode == 1
    assert "stale ledger" in stale.stdout

    assert _run("--update", "--root", str(tmp_path)).returncode == 0
    assert _run("--check", "--root", str(tmp_path)).returncode == 0


def test_runtime_object_uses_do_not_count(tmp_path: Path) -> None:
    _module(
        tmp_path,
        "SENTINEL = object()\n\n\nclass Thing:\n"
        "    def __init__(self) -> None:\n"
        "        object.__setattr__(self, 'value', 1)\n",
    )

    assert _run("--update", "--root", str(tmp_path)).returncode == 0

    ledger = (tmp_path / "typing-budget.json").read_text(encoding="utf-8")
    assert ledger.strip() == "{}"


def test_a_type_ignore_comment_is_counted(tmp_path: Path) -> None:
    _module(tmp_path, "import os  # type: ignore[import-untyped]\n")

    assert _run("--update", "--root", str(tmp_path)).returncode == 0

    ledger = (tmp_path / "typing-budget.json").read_text(encoding="utf-8")
    assert '"type_ignore": 1' in ledger


def test_a_pyright_suppression_is_counted(tmp_path: Path) -> None:
    _module(
        tmp_path,
        "# pyright: reportPrivateUsage=false\n\nimport os  # pyright: ignore[reportUnusedImport]\n",
    )

    assert _run("--update", "--root", str(tmp_path)).returncode == 0

    ledger = (tmp_path / "typing-budget.json").read_text(encoding="utf-8")
    assert '"pyright": 2' in ledger

"""The marker policy is path-derived and must hold for the collected suite.

`tests/helpers/marker_policy.py` defines the rules, `tests/conftest.py` applies
them during collection, and `tests/helpers/marker_report.py` records the result.
These tests compare the recorded markers for every collected test against the
rules, then verify the two supported negative selections.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers.marker_policy import POLICY_MARKERS, SLOW_NODE_IDS, markers_for

ROOT = Path(__file__).resolve().parents[1]


def _collect_node_ids(selection: str) -> list[str]:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            "-m",
            selection,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if "::" in line and line.startswith("tests/")]


def _file_of(nodeid: str) -> Path:
    return Path(nodeid.split("::", 1)[0])


def _relative_path(nodeid: str) -> Path:
    return _file_of(nodeid).relative_to("tests")


@pytest.fixture(scope="module")
def applied_markers(tmp_path_factory: pytest.TempPathFactory) -> dict[str, set[str]]:
    target = tmp_path_factory.mktemp("markers") / "applied.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "tests.helpers.marker_report",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "SATTLINT_MARKER_REPORT": str(target)},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(target.read_text(encoding="utf-8"))
    return {nodeid: set(markers) for nodeid, markers in report.items()}


@pytest.mark.parametrize(
    ("path", "nodeid", "expected"),
    [
        ("app/test_app_textual_shell.py", "tests/app/test_app_textual_shell.py::test_view", {"ui"}),
        ("app/test_app_textual_shell.py", "unrelated::test", {"ui"}),
        ("app/test_cli_review.py", "tests/app/test_cli_review.py::test_cli", {"unit"}),
        (
            "app/test_subprocess_analysis.py",
            "tests/app/test_subprocess_analysis.py::test_child",
            {"integration", "unit"},
        ),
        ("analyzers/test_sfc.py", "tests/analyzers/test_sfc.py::test_sfc", {"analyzer", "unit"}),
        (
            "analyzers/variables/test_magic.py",
            "tests/analyzers/variables/test_magic.py::test_magic",
            {"analyzer", "unit"},
        ),
        (
            "core/test_parser_import_boundary.py",
            "tests/core/test_parser_import_boundary.py::test_import",
            {"parser", "unit"},
        ),
        ("core/test_syntax_validation.py", "tests/core/test_syntax_validation.py::test_syntax", {"parser", "unit"}),
        ("core/test_semantic_index.py", "tests/core/test_semantic_index.py::test_index", {"unit"}),
        (
            "app/test_app_textual_shell.py",
            "tests/app/test_app_textual_shell.py::test_textual_shell_does_not_crash_within_window",
            {"integration", "slow", "ui"},
        ),
    ],
)
def test_marker_policy_rules(path: str, nodeid: str, expected: set[str]) -> None:
    assert markers_for(Path(path), nodeid) == frozenset(expected)


def test_every_collected_test_receives_the_policy_markers(applied_markers: dict[str, set[str]]) -> None:
    assert applied_markers
    for nodeid, markers in applied_markers.items():
        policy_markers = markers & POLICY_MARKERS
        assert policy_markers == set(markers_for(_relative_path(nodeid), nodeid)), nodeid
        assert len(policy_markers & {"unit", "ui"}) == 1, nodeid


def test_ui_and_slow_markers_cover_the_expected_files(applied_markers: dict[str, set[str]]) -> None:
    ui_nodes = {nodeid for nodeid, markers in applied_markers.items() if "ui" in markers}
    slow_nodes = {nodeid for nodeid, markers in applied_markers.items() if "slow" in markers}
    textual_nodes = {nodeid for nodeid in applied_markers if _file_of(nodeid).name.startswith("test_app_textual_")}

    assert ui_nodes == textual_nodes
    assert all(_file_of(nodeid).parent == Path("tests/app") for nodeid in ui_nodes)
    assert slow_nodes == set(SLOW_NODE_IDS)
    assert all("integration" in applied_markers[nodeid] for nodeid in slow_nodes)


def test_not_ui_selects_every_non_textual_test(applied_markers: dict[str, set[str]]) -> None:
    expected = {nodeid for nodeid, markers in applied_markers.items() if "ui" not in markers}

    assert set(_collect_node_ids("not ui")) == expected


def test_not_slow_selects_every_test_but_the_pty_smoke_test(applied_markers: dict[str, set[str]]) -> None:
    expected = {nodeid for nodeid, markers in applied_markers.items() if "slow" not in markers}

    assert set(_collect_node_ids("not slow")) == expected

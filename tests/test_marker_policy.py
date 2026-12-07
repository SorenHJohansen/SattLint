"""The marker policy is path-derived and must hold for the collected suite.

`tests/helpers/marker_policy.py` defines the rules, `tests/conftest.py` applies
them during collection, and `tests/helpers/marker_report.py` records the result.
One collection with a combined selection proves the applied markers, the
negative selection, and the `ui`/`slow` coverage together.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers.marker_policy import POLICY_MARKERS, SLOW_NODE_IDS, markers_for
from tests.helpers.marker_report import MarkerReport, load_report

ROOT = Path(__file__).resolve().parents[1]

# Keep the `slow` operand. The only slow test is also a ui test, so
# `not (ui or slow)` would collapse to `not ui` and stop exercising `slow`.
# If either marker stops reaching pytest's matcher, this expression changes
# result and the selection assertion below fails.
SELECTION = "not ui or slow"


def _file_of(nodeid: str) -> Path:
    return Path(nodeid.split("::", 1)[0])


def _relative_path(nodeid: str) -> Path:
    return _file_of(nodeid).relative_to("tests")


@pytest.fixture(scope="module")
def applied_markers(tmp_path_factory: pytest.TempPathFactory) -> MarkerReport:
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
            "-m",
            SELECTION,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, "SATTLINT_MARKER_REPORT": str(target)},
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return load_report(target)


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


def test_the_collected_suite_matches_the_marker_policy(applied_markers: MarkerReport) -> None:
    markers = applied_markers.markers
    selected = applied_markers.selected

    assert markers
    assert selected < frozenset(markers), "the selection must reject at least one item"

    for nodeid, applied in markers.items():
        policy_markers = applied & POLICY_MARKERS
        assert policy_markers == markers_for(_relative_path(nodeid), nodeid), nodeid
        assert len(policy_markers & {"unit", "ui"}) == 1, nodeid

    ui_nodes = {nodeid for nodeid, applied in markers.items() if "ui" in applied}
    slow_nodes = {nodeid for nodeid, applied in markers.items() if "slow" in applied}
    textual_nodes = {nodeid for nodeid in markers if _file_of(nodeid).name.startswith("test_app_textual_")}
    assert ui_nodes == textual_nodes
    assert all(_file_of(nodeid).parent == Path("tests/app") for nodeid in ui_nodes)
    assert slow_nodes == set(SLOW_NODE_IDS)
    assert all("integration" in markers[nodeid] for nodeid in slow_nodes)

    expected = frozenset(nodeid for nodeid, applied in markers.items() if "ui" not in applied or "slow" in applied)
    assert selected == expected
    assert selected >= SLOW_NODE_IDS

"""Path-derived pytest marker policy for the test suite.

`tests/conftest.py` applies this policy during collection. The policy lives in
its own module so the rules can be asserted without importing test
configuration.

    ui           tests/app/test_app_textual_*  (Textual shell, most of the runtime)
    unit         every test that is not ui (the default fast set)
    integration  tests/app/test_subprocess_analysis.py and the PTY smoke test
    slow         the five-second PTY shell smoke test
    analyzer     tests/analyzers/**
    parser       the parser boundary, surface, and syntax-validation tests

`unit` and `ui` partition the suite. `integration`, `slow`, `analyzer`, and
`parser` are orthogonal tags layered on top.
"""

from __future__ import annotations

from pathlib import Path

ANALYZER_DIR = Path("analyzers")
UI_DIR = Path("app")
UI_FILE_PREFIX = "test_app_textual_"
INTEGRATION_PATHS = frozenset({Path("app") / "test_subprocess_analysis.py"})
PARSER_PATHS = frozenset(
    {
        Path("core") / "test_parser_import_boundary.py",
        Path("core") / "test_parser_surface_contract.py",
        Path("core") / "test_syntax_validation.py",
    }
)
# The smoke test launches the real CLI in a pseudo-terminal for five seconds; it
# is the only test that is slow by construction rather than by path.
SLOW_NODE_IDS = frozenset({"tests/app/test_app_textual_shell.py::test_textual_shell_does_not_crash_within_window"})
CATEGORY_MARKERS = frozenset({"unit", "ui", "integration", "slow"})
POLICY_MARKERS = CATEGORY_MARKERS | {"analyzer", "parser"}


def markers_for(relative_path: Path, nodeid: str) -> frozenset[str]:
    """Return the markers the path policy assigns to one collected test."""
    markers: set[str] = set()
    if ANALYZER_DIR in relative_path.parents:
        markers.add("analyzer")
    if relative_path in PARSER_PATHS:
        markers.add("parser")
    if nodeid in SLOW_NODE_IDS:
        markers.add("slow")
        markers.add("integration")
    if relative_path in INTEGRATION_PATHS:
        markers.add("integration")
    if relative_path.parent == UI_DIR and relative_path.name.startswith(UI_FILE_PREFIX):
        markers.add("ui")
    if "ui" not in markers:
        markers.add("unit")
    return frozenset(markers)

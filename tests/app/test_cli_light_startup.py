"""Guard the light startup path against optional imports.

``sattlint --version`` and ``sattlint --help`` end inside argument parsing, so
they must not pay for the command tree, Change Review, the analyzer workers,
or the Textual UI. The check runs in a fresh interpreter because the test
session has already imported most of the package.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sattlint.config._narrow import is_str_keyed_dict

#: Modules that belong to a command, an analysis, a review, or the UI. None of
#: them can be needed to print a version string or the top-level usage text.
_FORBIDDEN_PREFIXES = (
    "sattlint.analyzers",
    "sattlint.application",
    "sattlint.change_review",
    "sattlint.cli.commands",
    "sattlint.cli._output",
    "sattlint.cli._project",
    "sattlint.ui",
    "textual",
)

_SCRIPT = """
import json
import sys

from sattlint.cli import startup

status = startup.cli({argv!r})
loaded = sorted(
    name
    for name in sys.modules
    if name.startswith({prefixes!r}) or name == "textual" or name.startswith("textual.")
)
print(json.dumps({{"status": status, "loaded": loaded, "entry_loaded": "sattlint.cli.entry" in sys.modules}}))
"""


_UI_FORBIDDEN_PREFIXES = (
    "sattlint.change_review",
    "sattlint.application.analyzer_workers",
    "sattlint.ui",
    "textual",
)


def _json_payload(text: str) -> dict[str, object]:
    payload: object = json.loads(text)
    assert is_str_keyed_dict(payload)
    return payload


def _run_in_fresh_interpreter(argv: list[str], *, prefixes: tuple[str, ...] = _FORBIDDEN_PREFIXES) -> dict[str, object]:
    script = _SCRIPT.format(argv=argv, prefixes=prefixes)
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return _json_payload(result.stdout.strip().splitlines()[-1])


_HEAVY_CONFIG_IMPORT_PREFIXES = (
    "sattlint.analyzers",
    "sattlint.application",
    "sattlint.change_review",
    "sattlint.cli",
    "sattlint.project",
    "sattlint.ui",
    "textual",
)

_CONFIG_IMPORT_SCRIPT = """
import json
import sys

from sattlint.config import review_paths

loaded = sorted(
    name
    for name in sys.modules
    if name.startswith({prefixes!r}) or name == "textual" or name.startswith("textual.")
)
print(json.dumps({{"loaded": loaded, "resolved": str(review_paths.review_output_dir_location({{}}))}}))
"""


def test_review_paths_module_imports_no_heavy_package() -> None:
    script = _CONFIG_IMPORT_SCRIPT.format(prefixes=_HEAVY_CONFIG_IMPORT_PREFIXES)
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    payload = _json_payload(result.stdout.strip().splitlines()[-1])
    assert payload["loaded"] == []
    assert isinstance(payload["resolved"], str)


@pytest.mark.parametrize("flag", ["--version", "--help"])
def test_light_flags_do_not_import_the_command_or_ui_tree(flag: str) -> None:
    outcome = _run_in_fresh_interpreter([flag])

    assert outcome["status"] == 0
    assert outcome["entry_loaded"] is True
    assert outcome["loaded"] == []


def test_analyzers_list_does_not_load_change_review_or_the_ui() -> None:
    outcome = _run_in_fresh_interpreter(["analyzers", "list"], prefixes=_UI_FORBIDDEN_PREFIXES)

    assert outcome["status"] == 0
    assert outcome["loaded"] == []


def test_project_show_does_not_load_change_review_or_the_ui(tmp_path: Path) -> None:
    project = tmp_path / "app.slproj"
    project.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                'analyzed_programs_and_libraries = ["Demo"]',
                'analyzers = ["variables"]',
                'mode = "official"',
                f"program_dir = {json.dumps(tmp_path.as_posix())}",
                'ABB_lib_dir = ""',
                'icf_dir = ""',
                "other_lib_dirs = []",
                "",
                "[string_capacities]",
                "identstring = 15",
                "tagstring = 30",
                "string = 40",
                "linestring = 80",
                "maxstring = 140",
                "",
            ]
        ),
        encoding="utf-8",
    )

    outcome = _run_in_fresh_interpreter(
        ["project", "show", "--project", str(project), "--format", "json"],
        prefixes=_UI_FORBIDDEN_PREFIXES,
    )

    assert outcome["status"] == 0
    assert outcome["loaded"] == []


def test_python_m_sattlint_without_a_terminal_prints_usage_and_exits_2() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "sattlint"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 2
    assert "usage" in (result.stdout + result.stderr).lower()

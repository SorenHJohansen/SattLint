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
from typing import cast

import pytest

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


def _run_in_fresh_interpreter(argv: list[str]) -> dict[str, object]:
    script = _SCRIPT.format(argv=argv, prefixes=_FORBIDDEN_PREFIXES)
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return cast(dict[str, object], json.loads(result.stdout.strip().splitlines()[-1]))


@pytest.mark.parametrize("flag", ["--version", "--help"])
def test_light_flags_do_not_import_the_command_or_ui_tree(flag: str) -> None:
    outcome = _run_in_fresh_interpreter([flag])

    assert outcome["status"] == 0
    assert outcome["entry_loaded"] is True
    assert outcome["loaded"] == []

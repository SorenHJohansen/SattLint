"""Self-check diagnostics refuse malformed directory shapes instead of hiding them.

Validation normally reports a wrong-typed directory value first. The self-check
still has to fail when such a shape reaches it directly, because stringifying it
would print a plausible path or skip the key entirely.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from sattlint import config as config_module
from sattlint.config import DEFAULT_CONFIG


def test_a_malformed_program_dir_fails_with_a_clear_message(capsys: pytest.CaptureFixture[str]) -> None:
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["program_dir"] = 123

    ok = config_module.self_check(cfg)

    out = capsys.readouterr().out
    assert ok is False
    assert "program_dir must be a path string, not int" in out
    assert "WARNING program_dir not set" not in out


def test_a_malformed_other_lib_dirs_value_fails_with_a_clear_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["other_lib_dirs"] = "not-a-list"

    ok = config_module.self_check(cfg)

    out = capsys.readouterr().out
    assert ok is False
    assert "other_lib_dirs must be a list of path strings, not str" in out


def test_a_non_string_other_lib_dirs_entry_fails_with_a_clear_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["other_lib_dirs"] = [123]

    ok = config_module.self_check(cfg)

    out = capsys.readouterr().out
    assert ok is False
    assert "other_lib_dirs[0] must be a path string, not int" in out


class _FspathValue:
    def __init__(self, value: object) -> None:
        self._value = value

    def __fspath__(self) -> str:
        return str(self._value)


def test_a_pathlike_directory_is_accepted(tmp_path: Path) -> None:
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg["program_dir"] = _FspathValue(tmp_path)

    ok = config_module.self_check(cfg)

    assert ok is True

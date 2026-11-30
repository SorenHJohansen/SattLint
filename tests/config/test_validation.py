"""A malformed ``mode`` is a validation error, never an exception.

``mode`` is checked against the two documented values. A list or table value is
unhashable, so the membership test used to raise before the type error collected
by the same pass could be reported.
"""

from __future__ import annotations

import pytest

from sattlint import config as config_module


@pytest.mark.parametrize("mode", [["draft"], {"name": "draft"}])
def test_validate_config_reports_a_non_string_mode_without_raising(mode: list[str] | dict[str, str]) -> None:
    result = config_module.validate_config({"mode": mode})

    assert result.passed is False
    assert [(error.key_path, error.message) for error in result.errors] == [("mode", "mode must be a string")]

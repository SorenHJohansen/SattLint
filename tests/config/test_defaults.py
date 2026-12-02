# pyright: reportPrivateUsage=false
"""The import-time schema assertions refuse a drifted configuration contract.

The top-level key tables are the single source of truth for the typed config
views, so a mismatch must fail loudly instead of silently accepting a key set
that the rest of the project does not understand.
"""

from __future__ import annotations

import pytest

from sattlint.config import defaults


def test_a_drifted_required_key_set_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(defaults, "REQUIRED_TOP_LEVEL_CONFIG_KEYS", ("mode",))

    with pytest.raises(RuntimeError, match="ConfigDict keys must stay in sync with TOP_LEVEL_CONFIG_FIELDS"):
        defaults._assert_top_level_config_contract()


def test_a_drifted_validation_key_set_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(defaults, "VALID_TOP_LEVEL_CONFIG_KEYS", frozenset({"mode"}))

    with pytest.raises(
        RuntimeError,
        match="ConfigOverrideDict keys must stay in sync with top-level config validation",
    ):
        defaults._assert_top_level_config_contract()

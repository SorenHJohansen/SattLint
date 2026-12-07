"""Typed accessors for the magic-number exemption settings."""

from __future__ import annotations

from sattlint.config.analysis import (
    DEFAULT_MAGIC_NUMBER_IGNORE_BELOW,
    effective_analysis_settings,
    magic_number_allowed_values,
    magic_number_ignore_below,
)


def test_magic_number_settings_use_the_defaults() -> None:
    assert magic_number_ignore_below(None) == DEFAULT_MAGIC_NUMBER_IGNORE_BELOW
    assert magic_number_allowed_values(None) == frozenset()
    assert magic_number_ignore_below({"analysis": {}}) == DEFAULT_MAGIC_NUMBER_IGNORE_BELOW


def test_magic_number_settings_read_the_configured_values() -> None:
    config = {"analysis": {"magic_number_ignore_below": 0, "magic_number_allowed_values": [100, 60]}}

    assert magic_number_ignore_below(config) == 0
    assert magic_number_allowed_values(config) == frozenset({100, 60})


def test_invalid_magic_number_settings_fall_back_to_the_defaults() -> None:
    config = {"analysis": {"magic_number_ignore_below": -5, "magic_number_allowed_values": "100"}}

    assert magic_number_ignore_below(config) == DEFAULT_MAGIC_NUMBER_IGNORE_BELOW
    assert magic_number_allowed_values(config) == frozenset()


def test_magic_number_allowed_values_drops_non_integer_entries() -> None:
    config = {"analysis": {"magic_number_allowed_values": [100, True, 1.5, "60"]}}

    assert magic_number_allowed_values(config) == frozenset({100})


def test_magic_number_settings_appear_in_the_effective_settings() -> None:
    settings = effective_analysis_settings({"analysis": {"magic_number_allowed_values": [100]}})

    assert settings["magic_number_ignore_below"] == DEFAULT_MAGIC_NUMBER_IGNORE_BELOW
    assert settings["magic_number_allowed_values"] == [100]

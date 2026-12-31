# pyright: reportPrivateUsage=false
"""Validation behavior: type contracts, section shapes, and directory checks.

The error messages are part of the CLI contract, so each failure asserts the
exact key path and message rather than only that something was reported.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from sattlint import config as config_module
from sattlint import parser_api
from sattlint.config import validation as validation_module
from sattlint.config.validation import ConfigValidationError, ConfigValidationResult

type _AccessPath = str | bytes | os.PathLike[str] | os.PathLike[bytes]


@pytest.mark.parametrize("mode", [["draft"], {"name": "draft"}])
def test_validate_config_reports_a_non_string_mode_without_raising(mode: list[str] | dict[str, str]) -> None:
    result = config_module.validate_config({"mode": mode})

    assert result.passed is False
    assert [(error.key_path, error.message) for error in result.errors] == [("mode", "mode must be a string")]


def test_configured_targets_ignores_a_selection_that_is_not_a_sequence() -> None:
    targets = config_module.configured_targets({"analyzed_programs_and_libraries": "Demo"})

    assert targets == ()


def test_identical_errors_from_two_passes_are_reported_once() -> None:
    shared = ConfigValidationError(key_path="program_dir", message="program_dir does not exist: missing")
    other = ConfigValidationError(key_path="mode", message="Invalid mode 'other'. Expected 'official' or 'draft'.")

    merged = validation_module._merge_validation_results(
        ConfigValidationResult(passed=False, errors=(shared,)),
        ConfigValidationResult(passed=False, errors=(shared, other)),
    )

    assert merged.passed is False
    assert merged.errors == (shared, other)


@pytest.mark.parametrize("key", ["analyzed_programs_and_libraries", "other_lib_dirs"])
@pytest.mark.parametrize("value", ["Demo", {"name": "Demo"}])
def test_a_string_list_key_rejects_a_non_list_value(key: str, value: object) -> None:
    result = config_module.validate_config({key: value})

    assert result.passed is False
    assert [(error.key_path, error.message) for error in result.errors] == [(key, f"{key} must be a list of strings")]


def test_a_non_table_output_section_is_rejected() -> None:
    result = config_module.validate_config({"output": ["retention_lines"]})

    assert result.passed is False
    assert [(error.key_path, error.message) for error in result.errors] == [
        ("output", "output must be a table/object.")
    ]


def test_a_non_table_review_section_is_rejected() -> None:
    result = config_module.validate_config({"review": "reviews"})

    assert result.passed is False
    assert [(error.key_path, error.message) for error in result.errors] == [
        ("review", "review must be a table/object.")
    ]


@pytest.mark.parametrize("value", [5, ["reviews"], {"path": "reviews"}])
def test_review_output_dir_must_be_a_path(value: object) -> None:
    result = config_module.validate_config({"review": {"output_dir": value}})

    assert result.passed is False
    assert [(error.key_path, error.message) for error in result.errors] == [
        ("review.output_dir", "review.output_dir must be a directory path string.")
    ]


@pytest.mark.parametrize("value", ["TOKEN", {"token": "TOKEN"}])
def test_unsafe_default_tokens_must_be_a_list_of_strings(value: object) -> None:
    result = config_module.validate_config({"analysis": {"unsafe_default_tokens": value}})

    assert result.passed is False
    assert [(error.key_path, error.message) for error in result.errors] == [
        ("analysis.unsafe_default_tokens", "analysis.unsafe_default_tokens must be a list of tokens")
    ]


@pytest.mark.parametrize("value", [-1, True, 1.5, "21"])
def test_magic_number_ignore_below_must_be_a_non_negative_integer(value: object) -> None:
    result = config_module.validate_config({"analysis": {"magic_number_ignore_below": value}})

    assert result.passed is False
    assert [(error.key_path, error.message) for error in result.errors] == [
        (
            "analysis.magic_number_ignore_below",
            "analysis.magic_number_ignore_below must be a non-negative integer",
        )
    ]


@pytest.mark.parametrize("value", ["100", {"value": 100}, 100])
def test_magic_number_allowed_values_must_be_a_list_of_integers(value: object) -> None:
    result = config_module.validate_config({"analysis": {"magic_number_allowed_values": value}})

    assert result.passed is False
    assert [(error.key_path, error.message) for error in result.errors] == [
        (
            "analysis.magic_number_allowed_values",
            "analysis.magic_number_allowed_values must be a list of integers",
        )
    ]


@pytest.mark.parametrize("value", [[True], [1.5], ["100"]])
def test_magic_number_allowed_values_entries_must_be_integers(value: object) -> None:
    result = config_module.validate_config({"analysis": {"magic_number_allowed_values": value}})

    assert result.passed is False
    assert [(error.key_path, error.message) for error in result.errors] == [
        (
            "analysis.magic_number_allowed_values[0]",
            "analysis.magic_number_allowed_values entries must be integers",
        )
    ]


def test_magic_number_settings_accept_valid_values() -> None:
    result = config_module.validate_config(
        {"analysis": {"magic_number_ignore_below": 0, "magic_number_allowed_values": [100, 60]}}
    )

    assert result.passed is True


def _deny_read_access(monkeypatch: pytest.MonkeyPatch, *denied: Path) -> None:
    """Make ``os.access`` refuse read access only for the named paths."""
    real_access = os.access
    denied_names = {str(path) for path in denied}

    def access(path: _AccessPath, mode: int) -> bool:
        if str(path) in denied_names:
            return False
        return real_access(path, mode)

    monkeypatch.setattr(validation_module.os, "access", access)


def test_an_unlistable_directory_raises_instead_of_silently_degrading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parser load failures propagate instead of being converted to 'not found'."""
    program_dir = tmp_path / "programs"
    program_dir.mkdir()

    def unlistable(_self: Path) -> Iterator[Path]:
        raise OSError("cannot list directory")

    monkeypatch.setattr(Path, "iterdir", unlistable)

    with pytest.raises(parser_api.ProjectLoadError, match="cannot list directory"):
        config_module.target_exists("Demo", {"program_dir": str(program_dir)})


def test_a_non_text_fspath_value_falls_back_to_its_text() -> None:
    class BytesPath:
        def __fspath__(self) -> bytes:
            return b"programs"

    value = BytesPath()

    assert validation_module._path_text(value) == str(value)


def test_an_existing_but_unreadable_program_dir_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    _deny_read_access(monkeypatch, program_dir)

    result = config_module.validate_loaded_config({"program_dir": str(program_dir)})

    assert [(error.key_path, error.message) for error in result.errors] == [
        ("program_dir", f"program_dir not readable: {program_dir}")
    ]


def test_an_existing_readable_icf_directory_satisfies_a_selected_icf_analyzer(tmp_path: Path) -> None:
    icf_dir = tmp_path / "icf"
    icf_dir.mkdir()

    result = config_module.validate_loaded_config({"analyzers": ["icf"], "icf_dir": str(icf_dir)})

    assert result.passed is True
    assert result.errors == ()


def test_an_existing_but_unreadable_icf_directory_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    icf_dir = tmp_path / "icf"
    icf_dir.mkdir()
    _deny_read_access(monkeypatch, icf_dir)

    result = config_module.validate_loaded_config({"analyzers": ["icf"], "icf_dir": str(icf_dir)})

    assert [(error.key_path, error.message) for error in result.errors] == [
        ("icf_dir", f"icf_dir not readable: {icf_dir}")
    ]


def test_a_required_missing_abb_library_directory_is_rejected(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    missing_abb = tmp_path / "abb"

    result = config_module.validate_loaded_config(
        {
            "program_dir": str(programs),
            "analyzed_programs_and_libraries": ["LibOnly"],
            "ABB_lib_dir": str(missing_abb),
        }
    )

    assert [(error.key_path, error.message) for error in result.errors] == [
        ("ABB_lib_dir", f"ABB_lib_dir does not exist: {missing_abb}"),
        ("analyzed_programs_and_libraries[0]", "LibOnly (not found)"),
    ]


def test_a_required_unreadable_abb_library_directory_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    abb_dir = tmp_path / "abb"
    abb_dir.mkdir()
    _deny_read_access(monkeypatch, abb_dir)

    result = config_module.validate_loaded_config(
        {
            "program_dir": str(programs),
            "analyzed_programs_and_libraries": ["LibOnly"],
            "ABB_lib_dir": str(abb_dir),
        }
    )

    assert [(error.key_path, error.message) for error in result.errors] == [
        ("ABB_lib_dir", f"ABB_lib_dir not readable: {abb_dir}"),
        ("analyzed_programs_and_libraries[0]", "LibOnly (not found)"),
    ]


def test_selected_analyzer_keys_reads_the_runtime_only_selection() -> None:
    keys = validation_module._selected_analyzer_keys({"analyzers": [" ICF ", "unused"]})

    assert keys == frozenset({"icf", "unused"})
    assert "analyzers" not in validation_module.VALID_TOP_LEVEL_KEYS


def test_the_analyzers_selection_is_not_a_persisted_config_key() -> None:
    result = config_module.validate_config({"analyzers": ["icf"]})

    assert result.passed is False
    assert [error.key_path for error in result.errors] == ["analyzers"]


def test_updates_must_be_a_table() -> None:
    result = config_module.validate_config({"updates": "no"})

    assert [(error.key_path, error.message) for error in result.errors] == [
        ("updates", "updates must be a table/object.")
    ]


def test_updates_rejects_unknown_keys() -> None:
    result = config_module.validate_config({"updates": {"channel": "nightly"}})

    assert [(error.key_path, error.message) for error in result.errors] == [
        ("updates.channel", "Unknown updates key 'channel'. Expected one of: enabled")
    ]


def test_updates_enabled_must_be_boolean() -> None:
    result = config_module.validate_config({"updates": {"enabled": "yes"}})

    assert [(error.key_path, error.message) for error in result.errors] == [
        ("updates.enabled", "updates.enabled must be a boolean")
    ]

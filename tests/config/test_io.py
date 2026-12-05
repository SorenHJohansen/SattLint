"""Configuration file reads and writes, including recovery from bad input.

Each test observes the file that ends up on disk, so a save is verified by
parsing it again rather than by trusting the call not to raise.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import TypeIs

import pytest

from sattlint.config import io as config_io


def _mapping(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def _read_toml(path: Path) -> dict[str, object]:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def test_saving_over_an_unparseable_file_replaces_it_with_valid_toml(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("this is not = toml [[[\n", encoding="utf-8")

    config_io.save_config(path, {"mode": "draft"})

    written = _read_toml(path)
    assert written["mode"] == "draft"
    assert written["schema_version"] == config_io.CONFIG_SCHEMA_VERSION
    assert "[[[" not in path.read_text(encoding="utf-8")


def test_saving_without_a_section_carries_its_unknown_keys(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[review]\noutput_dir = "reviews"\nfuture_mode = "new"\n', encoding="utf-8")

    config_io.save_config(path, {"mode": "official"})

    written = _read_toml(path)
    assert written["schema_version"] == config_io.CONFIG_SCHEMA_VERSION
    assert written["review"] == {"future_mode": "new"}


def test_config_dir_location_delegates_to_the_path_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    expected = tmp_path / "config-home"
    monkeypatch.setattr("sattlint.config.paths.config_dir_location", lambda: expected)

    assert config_io.config_dir_location() == expected


def test_a_path_value_is_written_as_a_string(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    output_dir = tmp_path / "reviews"

    config_io.save_config(path, {"review": {"output_dir": output_dir}})

    written = _read_toml(path)
    review = written["review"]
    assert _mapping(review)
    assert review["output_dir"] == str(output_dir)

    loaded, created = config_io.load_config(path, emit_fn=lambda _message: None)
    assert created is False
    assert loaded["review"]["output_dir"] == str(output_dir)


def test_a_failed_replace_removes_the_temporary_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "config.toml"

    def fail_replace(_source: object, _target: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(config_io.os, "replace", fail_replace)

    with pytest.raises(OSError, match="replace failed"):
        config_io.save_config(path, {"mode": "official"})

    assert list(tmp_path.glob("*.tmp")) == []
    assert not path.exists()


def test_save_app_analysis_ceilings_creates_a_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"

    config_io.save_app_analysis_ceilings(path, {"source_byte_limit_ceiling": 128})

    assert _read_toml(path)["analysis"] == {"source_byte_limit_ceiling": 128}


def test_save_app_analysis_ceilings_skips_non_ceiling_keys(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[analysis]\ncyclomatic_step_threshold = 5\n", encoding="utf-8")

    config_io.save_app_analysis_ceilings(
        path,
        {"source_byte_limit_ceiling": 128, "cyclomatic_step_threshold": 9},
    )

    assert _read_toml(path)["analysis"] == {
        "cyclomatic_step_threshold": 5,
        "source_byte_limit_ceiling": 128,
    }

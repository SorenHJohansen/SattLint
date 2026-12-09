# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Focused app config, self-check, and ICF command tests."""

from __future__ import annotations

from copy import deepcopy
from math import inf, nan
from pathlib import Path
from typing import ClassVar, cast

import pytest
from sattline_parser.project import SourceIndex

from sattlint import config as config_module
from sattlint import parser_api
from sattlint.cli import startup as startup_module
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.defaults import (
    REQUIRED_TOP_LEVEL_CONFIG_KEYS,
    TOP_LEVEL_CONFIG_CONTRACT,
    VALID_TOP_LEVEL_CONFIG_KEYS,
)
from sattlint.config.types import ConfigDict, ConfigMode, ConfigOverrideDict, ConfigPathValue
from sattlint.utils import env_paths as env_paths_module


def _config(
    *,
    program_dir: ConfigPathValue | None = None,
    abb_lib_dir: ConfigPathValue | None = None,
    other_lib_dirs: list[ConfigPathValue] | None = None,
    mode: ConfigMode | None = None,
) -> ConfigDict:
    """The built-in defaults with the named path and mode knobs overridden."""
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    if program_dir is not None:
        cfg["program_dir"] = program_dir
    if abb_lib_dir is not None:
        cfg["ABB_lib_dir"] = abb_lib_dir
    if other_lib_dirs is not None:
        cfg["other_lib_dirs"] = other_lib_dirs
    if mode is not None:
        cfg["mode"] = mode
    return cfg


def test_validate_config_reports_key_mode_analysis_and_documentation_errors():
    result = config_module.validate_config(
        cast(
            ConfigDict,
            {
                "invalid_key": True,
                "ignore_ABB_lib": True,
                "mode": "bad_mode",
                "analysis": "bad",
                "run_history": "bad",
                "documentation": "bad",
            },
        )
    )

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {
        "invalid_key",
        "ignore_ABB_lib",
        "mode",
        "analysis",
        "run_history",
        "documentation",
    }


def test_validate_config_reports_unknown_run_history_keys_and_invalid_shapes():
    result = config_module.validate_config(
        cast(
            ConfigDict,
            {
                "run_history": {
                    "extra": True,
                    "enabled": "yes",
                    "limit": -1,
                }
            },
        )
    )

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {
        "run_history.extra",
        "run_history.enabled",
        "run_history.limit",
    }


def test_validate_config_reports_unknown_output_keys_and_invalid_shapes():
    result = config_module.validate_config(
        cast(
            ConfigDict,
            {
                "output": {
                    "extra": True,
                    "retention_lines": 0,
                }
            },
        )
    )

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {
        "output.extra",
        "output.retention_lines",
    }


def test_validate_config_reports_none_values_at_top_level_and_nested_paths():
    result = config_module.validate_config(
        cast(
            ConfigDict,
            {
                "mode": None,
                "run_history": {"limit": None},
                "analyzed_programs_and_libraries": ["RootProgram", None],
            },
        )
    )

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {
        "mode",
        "run_history.limit",
        "analyzed_programs_and_libraries[1]",
    }


def test_validate_config_reports_unknown_analysis_namespace_keys():
    result = config_module.validate_config(
        cast(
            ConfigDict,
            {
                "analysis": {
                    "unknown_analyzer": {},
                    "naming": {
                        "variables": {"style": "snake"},
                    },
                }
            },
        )
    )

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {
        "analysis.unknown_analyzer",
        "analysis.naming",
    }


def test_validate_config_rejects_the_retired_spec_compliance_section():
    result = config_module.validate_config(cast(ConfigDict, {"analysis": {"spec_compliance": {"step_prefix": "ST_"}}}))

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {"analysis.spec_compliance"}


def test_validate_config_reports_invalid_module_layout_values():
    result = config_module.validate_config(
        cast(
            ConfigDict,
            {
                "analysis": {
                    "module_grid": 0,
                    "module_grid_tolerance": "wide",
                    "module_grid_extra": 1,
                }
            },
        )
    )

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {
        "analysis.module_grid",
        "analysis.module_grid_tolerance",
        "analysis.module_grid_extra",
    }


def test_validate_config_rejects_non_finite_module_layout_values():
    result = config_module.validate_config(
        cast(
            ConfigDict,
            {
                "analysis": {
                    "module_grid": inf,
                    "module_grid_tolerance": nan,
                }
            },
        )
    )

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {
        "analysis.module_grid",
        "analysis.module_grid_tolerance",
    }


def test_validate_config_accepts_valid_module_layout_values():
    result = config_module.validate_config(
        cast(
            ConfigDict,
            {
                "analysis": {
                    "module_grid": 0.01,
                    "module_grid_tolerance": 0.0001,
                }
            },
        )
    )

    assert result.passed is True


def test_validate_config_reports_invalid_analysis_knob_shapes():
    result = config_module.validate_config(
        cast(
            ConfigDict,
            {
                "analysis": {
                    "unsafe_default_tokens": ["bypass", 7, ""],
                    "cyclomatic_module_threshold": -1,
                    "cyclomatic_step_threshold": "high",
                    "cyclomatic_equation_block_threshold": 0,
                    "fan_in_out_threshold": True,
                }
            },
        )
    )

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {
        "analysis.unsafe_default_tokens[1]",
        "analysis.unsafe_default_tokens[2]",
        "analysis.cyclomatic_module_threshold",
        "analysis.cyclomatic_step_threshold",
        "analysis.cyclomatic_equation_block_threshold",
        "analysis.fan_in_out_threshold",
    }


def test_validate_config_accepts_valid_analysis_knobs():
    result = config_module.validate_config(
        {
            "analysis": {
                "unsafe_default_tokens": ["bypass", "enable", "override"],
                "cyclomatic_module_threshold": 12,
                "cyclomatic_step_threshold": 8,
                "cyclomatic_equation_block_threshold": 10,
                "fan_in_out_threshold": 5,
            }
        }
    )

    assert result.passed is True
    assert result.errors == ()


def test_validate_config_accepts_a_complete_string_capacities_table():
    result = config_module.validate_config(
        {
            "string_capacities": {
                "identstring": 15,
                "tagstring": 30,
                "string": 40,
                "linestring": 80,
                "maxstring": 140,
            }
        }
    )

    assert result.passed is True
    assert result.errors == ()


def test_validate_config_reports_every_string_capacity_problem():
    result = config_module.validate_config(
        cast(
            ConfigDict,
            {
                "string_capacities": {
                    "identstring": "15",
                    "tagstring": 30,
                    "linestring": 0,
                    "bytes": 3,
                }
            },
        )
    )

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {
        "string_capacities.bytes",
        "string_capacities.identstring",
        "string_capacities.linestring",
        "string_capacities.string",
        "string_capacities.maxstring",
    }


def test_validate_config_reports_a_non_table_string_capacities_value():
    result = config_module.validate_config(cast(ConfigDict, {"string_capacities": "standard"}))

    assert result.passed is False
    assert {error.key_path for error in result.errors} == {"string_capacities"}


def test_validate_config_passes_valid_config_and_serializes_result():
    valid = config_module.validate_config(
        {
            "mode": "draft",
            "run_history": {"enabled": True, "limit": 50},
            "analysis": {},
        }
    )
    invalid = config_module.validate_config(cast(ConfigDict, {"bad_key": True}))

    assert valid.passed is True
    assert valid.errors == ()
    assert invalid.to_dict() == {
        "passed": False,
        "errors": [
            {
                "key_path": "bad_key",
                "message": invalid.errors[0].message,
            }
        ],
    }


def test_load_config_warns_on_missing_paths_from_loaded_validation(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    config_path = tmp_path / "config.toml"
    config_path.write_text('program_dir = "missing-programs"\n', encoding="utf-8")

    loaded, created = config_module.load_config(config_path)

    out = capsys.readouterr().out
    assert created is False
    assert loaded["program_dir"] == "missing-programs"
    assert "Config warning [program_dir]: program_dir does not exist: missing-programs" in out


def test_load_config_applies_default_run_history_without_rewriting_existing_file(tmp_path: Path):
    config_path = tmp_path / "config.toml"
    original_text = 'mode = "draft"\nprogram_dir = "programs"'
    config_path.write_text(original_text, encoding="utf-8")

    loaded, created = config_module.load_config(config_path)

    persisted_text = config_path.read_text(encoding="utf-8")
    assert created is False
    assert loaded["mode"] == "draft"
    assert loaded["program_dir"] == "programs"
    assert loaded["run_history"] == {"enabled": True, "limit": 50}
    assert persisted_text == original_text
    assert "[run_history]" not in persisted_text
    assert 'path = ""' not in persisted_text


def test_load_config_warns_and_strips_unknown_run_history_key_without_rewriting_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    config_path = tmp_path / "config.toml"
    config_path.write_text('[run_history]\nenabled = true\nlimit = 10\npath = "legacy.jsonl"\n', encoding="utf-8")

    loaded, created = config_module.load_config(config_path)

    out = capsys.readouterr().out
    persisted_text = config_path.read_text(encoding="utf-8")
    assert created is False
    assert loaded["run_history"] == {"enabled": True, "limit": 10}
    assert "run_history.path" in out
    assert "enabled = true" in persisted_text
    assert 'path = "legacy.jsonl"' in persisted_text


def test_config_io_helper_guards_cover_windows_path_and_non_table_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_io_module = config_module._config_io_module
    config_paths_module = config_io_module._config_paths_module

    class TrackingPath(type(tmp_path)):
        home_calls: ClassVar[int] = 0

        @classmethod
        def home(cls) -> Path:
            cls.home_calls += 1
            raise AssertionError("Path.home should not be called when APPDATA is set")

    class _NonTableConfig:
        def get(self, _key: str, _default: object | None = None) -> object | None:
            return None

    monkeypatch.setattr(config_paths_module.os, "name", "nt", raising=False)
    monkeypatch.setattr(config_paths_module, "Path", TrackingPath)
    monkeypatch.setattr(env_paths_module, "Path", TrackingPath)
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    assert config_module.get_config_path() == tmp_path / "AppData" / "sattlint" / "config.toml"
    assert TrackingPath.home_calls == 0

    monkeypatch.setattr(config_io_module, "deepcopy", lambda _value: _NonTableConfig())
    with pytest.raises(ValueError, match="Config serialization must produce a table/object"):
        config_module.save_config(tmp_path / "bad-config.toml", {"mode": "draft"})


def test_config_io_helper_branches_cover_missing_load_passthrough_and_save_guards(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = tmp_path / "config.toml"

    loaded, created = config_module.load_config(config_path)

    out = capsys.readouterr().out
    assert created is True
    assert loaded["run_history"] == {"enabled": True, "limit": 50}
    assert config_path.exists()
    assert "No config found, creating default" in out

    legacy_path = tmp_path / "legacy-config.toml"
    legacy_path.write_text(
        'mode = "draft"\n[run_history]\nenabled = true\nlimit = 10\npath = "old.jsonl"\n',
        encoding="utf-8",
    )
    loaded_legacy, created = config_module.load_config(legacy_path)
    assert created is False
    assert loaded_legacy["run_history"] == {"enabled": True, "limit": 10}
    assert "path" not in loaded_legacy["run_history"]

    # Saving settings does not require the configured directories to exist.
    missing_dir_config = tmp_path / "missing-dir-config.toml"
    config_module.save_config(missing_dir_config, {"program_dir": str(tmp_path / "missing")})
    assert missing_dir_config.exists()

    with pytest.raises(ValueError, match=r"Config validation failed: \[mode\] mode must not be null/None"):
        config_module.save_config(tmp_path / "invalid-config.toml", cast(ConfigDict, {"mode": None}))


def test_target_exists_honors_mode_and_available_directories(tmp_path: Path):
    program_dir = tmp_path / "programs"
    abb_dir = tmp_path / "abb"
    other_lib = tmp_path / "lib"
    for directory in (program_dir, abb_dir, other_lib):
        directory.mkdir()

    (program_dir / "DraftOnly.s").write_text("draft", encoding="utf-8")
    (abb_dir / "OfficialOnly.x").write_text("official", encoding="utf-8")
    (other_lib / "Shared.x").write_text("shared", encoding="utf-8")

    draft_cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    draft_cfg["program_dir"] = str(program_dir)
    draft_cfg["ABB_lib_dir"] = str(abb_dir)
    draft_cfg["other_lib_dirs"] = [str(other_lib)]
    draft_cfg["mode"] = "draft"
    official_cfg = ConfigDict(**deepcopy(draft_cfg))
    official_cfg["mode"] = "official"

    assert config_module.target_exists("DraftOnly", draft_cfg) is True
    assert config_module.target_exists("DraftOnly", official_cfg) is False
    assert config_module.target_exists("OfficialOnly", official_cfg) is True
    assert config_module.target_exists("Shared", official_cfg) is True


def test_validate_effective_config_reports_unresolved_targets_after_defaults_merge(tmp_path: Path):
    for directory_name in ("programs", "abb", "lib"):
        (tmp_path / directory_name).mkdir()

    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg["program_dir"] = str(tmp_path / "programs")
    cfg["ABB_lib_dir"] = str(tmp_path / "abb")
    cfg["other_lib_dirs"] = [str(tmp_path / "lib")]
    cfg["analyzed_programs_and_libraries"] = ["MissingTarget"]

    result = config_module.validate_effective_config(cfg)

    assert result.passed is False
    assert result.errors == (
        config_module.ConfigValidationError(
            key_path="analyzed_programs_and_libraries[0]",
            message="MissingTarget (not found)",
        ),
    )


def test_top_level_config_contract_matches_typed_config_definitions() -> None:
    assert frozenset(REQUIRED_TOP_LEVEL_CONFIG_KEYS) == frozenset(ConfigDict.__required_keys__)
    assert frozenset(ConfigOverrideDict.__optional_keys__) == VALID_TOP_LEVEL_CONFIG_KEYS
    assert frozenset(TOP_LEVEL_CONFIG_CONTRACT) == frozenset(REQUIRED_TOP_LEVEL_CONFIG_KEYS)


def test_self_check_uses_full_top_level_config_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg.pop("run_history")
    cfg.pop("analysis")

    ok = config_module.self_check(cfg)

    out = capsys.readouterr().out
    assert ok is False
    assert "Missing config key: run_history" in out
    assert "Missing config key: analysis" in out


def test_self_check_reports_nested_analysis_shape_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    cfg = deepcopy(DEFAULT_CONFIG)
    cfg.update(
        {
            "analysis": {"naming": "bad"},
        }
    )

    bad_ok = config_module.self_check(cast(ConfigDict, cfg))
    bad_out = capsys.readouterr().out

    assert bad_ok is False
    assert "Unknown analysis key 'naming'" in bad_out


def test_self_check_reports_invalid_nested_config_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(config_module, "target_exists", lambda *_args, **_kwargs: False)

    cfg = deepcopy(DEFAULT_CONFIG)
    cfg.pop("mode")
    cfg.update(
        {
            "analyzed_programs_and_libraries": ["MissingTarget"],
            "analyzers": ["icf"],
            "program_dir": str(tmp_path / "missing-programs"),
            "ABB_lib_dir": "",
            "icf_dir": str(tmp_path / "missing-icf"),
            "other_lib_dirs": [str(tmp_path / "missing-other")],
        }
    )

    ok = config_module.self_check(cast(ConfigDict, cfg))

    out = capsys.readouterr().out
    assert ok is False
    assert "Missing config key: mode" in out
    assert "program_dir does not exist" in out
    assert "ABB_lib_dir not set" in out
    assert "icf_dir does not exist" in out
    assert "other_lib_dirs entry missing" in out
    assert "MissingTarget (not found)" in out


def test_self_check_ignores_an_unused_extra_library(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    missing = tmp_path / "missing-other"
    cfg["other_lib_dirs"] = [str(missing)]

    ok = config_module.self_check(cfg)

    out = capsys.readouterr().out
    assert f"other_lib_dirs entry missing: {missing}" not in out
    assert ok is True


def test_main_pauses_when_initial_ast_check_fails(monkeypatch: pytest.MonkeyPatch):
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg["analyzed_programs_and_libraries"] = ["Broken"]
    calls: list[str] = []

    monkeypatch.delenv("SATTLINT_UI", raising=False)

    exit_code = startup_module.main(
        load_config_fn=lambda *_: (cfg, False),
        apply_debug_fn=lambda *_: None,
        pause_fn=lambda: pytest.fail("textual startup should not pause before launching"),
        is_interactive_fn=lambda: True,
        run_main_loop_fn=lambda *_args, **_kwargs: calls.append("session"),
    )

    assert exit_code == 0
    assert calls == ["session"]


def test_target_exists_is_case_insensitive(tmp_path: Path):
    (tmp_path / "demo.x").write_text("x", encoding="utf-8")
    cfg = _config(program_dir=tmp_path, mode="official")

    assert config_module.target_exists("Demo", cfg) is True


@pytest.mark.parametrize(
    ("mode", "file_name", "expected"),
    [
        ("official", "Demo.x", True),
        ("official", "Demo.s", False),
        ("draft", "Demo.s", True),
        ("draft", "Demo.x", True),
        ("draft", "demo.S", True),
        ("official", "Demo.g", False),
    ],
)
def test_target_exists_agrees_with_parser_code_discovery(
    tmp_path: Path, mode: ConfigMode, file_name: str, expected: bool
) -> None:
    (tmp_path / file_name).write_text("x", encoding="utf-8")
    cfg = _config(program_dir=tmp_path, mode=mode)

    assert config_module.target_exists("Demo", cfg) is expected

    discovered = SourceIndex([tmp_path]).find_in_index(
        base=tmp_path,
        name="Demo",
        extensions=parser_api.code_ext_candidates(parser_api.LoadMode(mode)),
    )
    assert (discovered is not None) is expected


def test_target_exists_does_not_probe_outside_the_configured_directory(tmp_path: Path) -> None:
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "Demo.x").write_text("x", encoding="utf-8")
    cfg = _config(program_dir=tmp_path, mode="official")

    assert config_module.target_exists("nested/Demo", cfg) is False


def test_load_config_rejects_wrong_value_types(tmp_path: Path):
    config_path = tmp_path / "config.toml"
    config_path.write_text('debug = "false"\n', encoding="utf-8")

    with pytest.raises(ValueError, match=r"Config validation failed.*debug"):
        config_module.load_config(config_path)

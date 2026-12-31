"""Validation helpers and defaults for SattLint configuration."""

from __future__ import annotations

import os
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import TypedDict

from .. import parser_api
from ..types import TargetName
from ..utils.root_order import ordered_roots
from ._narrow import is_object_list, is_object_sequence, is_str_keyed_dict
from .defaults import (
    VALID_TOP_LEVEL_CONFIG_KEYS,
)
from .string_capacities import (
    STRING_CAPACITY_KEYS,
    string_capacity_problems,
)
from .types import (
    ConfigObjectMap,
)

VALID_TOP_LEVEL_KEYS = VALID_TOP_LEVEL_CONFIG_KEYS

VALID_ANALYSIS_KEYS: frozenset[str] = frozenset(
    {
        "unsafe_default_tokens",
        "magic_number_ignore_below",
        "magic_number_allowed_values",
        "cyclomatic_module_threshold",
        "cyclomatic_step_threshold",
        "cyclomatic_equation_block_threshold",
        "fan_in_out_threshold",
        "module_grid",
        "module_grid_tolerance",
        "source_byte_limit",
        "icf_byte_limit",
        "project_byte_limit",
        "icf_project_byte_limit",
        "icf_file_limit",
        "source_byte_limit_ceiling",
        "project_byte_limit_ceiling",
        "icf_byte_limit_ceiling",
        "icf_project_byte_limit_ceiling",
        "icf_file_limit_ceiling",
        "plugin_settings",
        "cache_read_only",
        "unit_result_cache_max_size_bytes",
        "unit_result_cache_max_age_seconds",
    }
)
VALID_RUN_HISTORY_KEYS = frozenset({"enabled", "limit"})
VALID_OUTPUT_KEYS = frozenset({"retention_lines"})
VALID_REVIEW_KEYS = frozenset({"output_dir"})
VALID_UPDATES_KEYS = frozenset({"enabled"})
VALID_STRING_CAPACITY_KEYS = frozenset(STRING_CAPACITY_KEYS)


@dataclass(frozen=True, slots=True)
class ConfigValidationError:
    key_path: str
    message: str


class ConfigValidationErrorDict(TypedDict):
    """One validation error in the JSON shape callers serialize."""

    key_path: str
    message: str


class ConfigValidationResultDict(TypedDict):
    """A validation result in the JSON shape callers serialize."""

    passed: bool
    errors: list[ConfigValidationErrorDict]


@dataclass(frozen=True, slots=True)
class ConfigValidationResult:
    passed: bool
    errors: tuple[ConfigValidationError, ...]

    def to_dict(self) -> ConfigValidationResultDict:
        return {
            "passed": self.passed,
            "errors": [{"key_path": e.key_path, "message": e.message} for e in self.errors],
        }


def _config_dict(value: object) -> ConfigObjectMap | None:
    return value if is_str_keyed_dict(value) else None


def _object_list(value: object) -> list[object]:
    if is_object_sequence(value):
        return list(value)
    return []


def _deep_merge_dict(base: Mapping[str, object], override: Mapping[str, object]) -> ConfigObjectMap:
    merged: ConfigObjectMap = dict(deepcopy(base))
    for key, value in override.items():
        nested_override = _config_dict(value)
        nested_base = _config_dict(merged.get(key))
        if nested_override is not None and nested_base is not None:
            merged[key] = _deep_merge_dict(nested_base, nested_override)
            continue
        merged[key] = value
    return merged


def _strip_section_keys(cfg: ConfigObjectMap, valid_keys: frozenset[str]) -> None:
    for key in list(cfg):
        if key not in valid_keys:
            del cfg[key]


def _strip_analysis_keys(analysis: ConfigObjectMap) -> None:
    _strip_section_keys(analysis, VALID_ANALYSIS_KEYS)


def _strip_unknown_keys(cfg: ConfigObjectMap) -> None:
    _strip_section_keys(cfg, VALID_TOP_LEVEL_CONFIG_KEYS)

    analysis = _config_dict(cfg.get("analysis"))
    if analysis is not None:
        _strip_analysis_keys(analysis)

    run_history = _config_dict(cfg.get("run_history"))
    if run_history is not None:
        _strip_section_keys(run_history, VALID_RUN_HISTORY_KEYS)

    string_capacities = _config_dict(cfg.get("string_capacities"))
    if string_capacities is not None:
        _strip_section_keys(string_capacities, VALID_STRING_CAPACITY_KEYS)

    output = _config_dict(cfg.get("output"))
    if output is not None:
        _strip_section_keys(output, VALID_OUTPUT_KEYS)

    review = _config_dict(cfg.get("review"))
    if review is not None:
        _strip_section_keys(review, VALID_REVIEW_KEYS)

    updates = _config_dict(cfg.get("updates"))
    if updates is not None:
        _strip_section_keys(updates, VALID_UPDATES_KEYS)


def _load_time_config_warnings(cfg: Mapping[str, object]) -> tuple[ConfigValidationError, ...]:
    """Report keys that are about to be stripped, so a typo is not silently ignored."""
    warnings: list[ConfigValidationError] = []

    def report_unknown(section: Mapping[str, object], *, valid_keys: frozenset[str], prefix: str = "") -> None:
        for key in section:
            if key in valid_keys:
                continue
            key_path = f"{prefix}.{key}" if prefix else key
            warnings.append(
                ConfigValidationError(
                    key_path=key_path,
                    message=f"Unknown config key '{key_path}'. It was ignored.",
                )
            )

    report_unknown(cfg, valid_keys=VALID_TOP_LEVEL_CONFIG_KEYS)
    for section_name, valid_keys in (
        ("analysis", VALID_ANALYSIS_KEYS),
        ("string_capacities", VALID_STRING_CAPACITY_KEYS),
        ("run_history", VALID_RUN_HISTORY_KEYS),
        ("output", VALID_OUTPUT_KEYS),
        ("review", VALID_REVIEW_KEYS),
        ("updates", VALID_UPDATES_KEYS),
    ):
        section = _config_dict(cfg.get(section_name))
        if section is not None:
            report_unknown(section, valid_keys=valid_keys, prefix=section_name)

    return tuple(warnings)


def _build_validation_result(errors: list[ConfigValidationError]) -> ConfigValidationResult:
    return ConfigValidationResult(
        passed=len(errors) == 0,
        errors=tuple(errors),
    )


def _merge_validation_results(*results: ConfigValidationResult) -> ConfigValidationResult:
    merged_errors: list[ConfigValidationError] = []
    seen: set[tuple[str, str]] = set()
    for result in results:
        for error in result.errors:
            marker = (error.key_path, error.message)
            if marker in seen:
                continue
            seen.add(marker)
            merged_errors.append(error)
    return _build_validation_result(merged_errors)


def _configured_targets(cfg: Mapping[str, object]) -> tuple[TargetName, ...]:
    return tuple(
        TargetName(normalized)
        for raw_target in _object_list(cfg.get("analyzed_programs_and_libraries", []))
        if (normalized := str(raw_target).strip())
    )


def _validation_errors_by_key(validation: ConfigValidationResult) -> dict[str, tuple[str, ...]]:
    errors_by_key: dict[str, list[str]] = {}
    for error in validation.errors:
        errors_by_key.setdefault(error.key_path, []).append(error.message)
    return {key: tuple(messages) for key, messages in errors_by_key.items()}


configured_targets = _configured_targets
validation_errors_by_key = _validation_errors_by_key
deep_merge_dict = _deep_merge_dict
load_time_config_warnings = _load_time_config_warnings
strip_unknown_keys = _strip_unknown_keys


def _none_value_errors(value: object, *, key_path: str) -> list[ConfigValidationError]:
    if value is None:
        return [
            ConfigValidationError(
                key_path=key_path,
                message=f"{key_path} must not be null/None",
            )
        ]

    errors: list[ConfigValidationError] = []
    nested_dict = _config_dict(value)
    if nested_dict is not None:
        for nested_key, nested_value in nested_dict.items():
            errors.extend(_none_value_errors(nested_value, key_path=f"{key_path}.{nested_key}"))
        return errors

    if is_object_sequence(value):
        for index, item in enumerate(value):
            errors.extend(_none_value_errors(item, key_path=f"{key_path}[{index}]"))
    return errors


def _is_path_value(value: object) -> bool:
    """Whether a configured value carries a filesystem path.

    The runtime configuration holds either the text a file stores or a resolved
    ``Path`` the project loader built, so both forms are valid here.
    """
    return isinstance(value, str | os.PathLike)


def _top_level_type_errors(cfg: Mapping[str, object]) -> list[ConfigValidationError]:
    """Reject values whose type contradicts the documented config contract."""
    errors: list[ConfigValidationError] = []
    path_keys = ("program_dir", "ABB_lib_dir", "icf_dir")
    string_list_keys = ("analyzed_programs_and_libraries", "other_lib_dirs")

    debug = cfg.get("debug")
    if debug is not None and not isinstance(debug, bool):
        errors.append(
            ConfigValidationError(
                key_path="debug",
                message="debug must be a boolean (use true or false, not a quoted string)",
            )
        )

    mode = cfg.get("mode")
    if mode is not None and not isinstance(mode, str):
        errors.append(ConfigValidationError(key_path="mode", message="mode must be a string"))

    for key in path_keys:
        value = cfg.get(key)
        if value is not None and not _is_path_value(value):
            errors.append(ConfigValidationError(key_path=key, message=f"{key} must be a path string"))

    for key in string_list_keys:
        value = cfg.get(key)
        if value is None:
            continue
        if not is_object_list(value):
            errors.append(ConfigValidationError(key_path=key, message=f"{key} must be a list of strings"))
            continue
        if any(item is None for item in value):
            # The none-value pass reports the exact index.
            continue
        if key == "other_lib_dirs":
            invalid_item = any(not _is_path_value(item) for item in value)
        else:
            invalid_item = any(not isinstance(item, str) for item in value)
        if invalid_item:
            errors.append(ConfigValidationError(key_path=key, message=f"{key} must be a list of strings"))

    return errors


def _string_capacity_validation_errors(cfg: Mapping[str, object]) -> list[ConfigValidationError]:
    table = cfg.get("string_capacities")
    if table is None:
        return []
    errors: list[ConfigValidationError] = []
    for problem in string_capacity_problems(table, location="the configuration"):
        key_path = "string_capacities" if not problem.key else f"string_capacities.{problem.key}"
        errors.append(ConfigValidationError(key_path=key_path, message=problem.message))
    return errors


def validate_config(cfg: Mapping[str, object]) -> ConfigValidationResult:  # noqa: PLR0915
    errors: list[ConfigValidationError] = []

    for key, value in cfg.items():
        if key not in VALID_TOP_LEVEL_KEYS:
            errors.append(
                ConfigValidationError(
                    key_path=key,
                    message=f"Unknown config key '{key}'. Expected one of: {', '.join(sorted(VALID_TOP_LEVEL_KEYS))}",
                )
            )
        errors.extend(_none_value_errors(value, key_path=key))

    errors.extend(_top_level_type_errors(cfg))

    mode = cfg.get("mode")
    # A non-string mode is already reported by the type pass above; the
    # membership test would raise on an unhashable value such as a table.
    if isinstance(mode, str) and mode not in {"official", "draft"}:
        errors.append(
            ConfigValidationError(
                key_path="mode",
                message=f"Invalid mode '{mode}'. Expected 'official' or 'draft'.",
            )
        )

    run_history_value = cfg.get("run_history")
    run_history = _config_dict(run_history_value)
    if run_history_value is not None and run_history is None:
        errors.append(
            ConfigValidationError(
                key_path="run_history",
                message="run_history must be a table/object.",
            )
        )
    elif run_history is not None:
        for key in run_history:
            if key not in VALID_RUN_HISTORY_KEYS:
                errors.append(
                    ConfigValidationError(
                        key_path=f"run_history.{key}",
                        message=f"Unknown run_history key '{key}'. Expected one of: {', '.join(sorted(VALID_RUN_HISTORY_KEYS))}",
                    )
                )

        enabled = run_history.get("enabled", True)
        if not isinstance(enabled, bool):
            errors.append(
                ConfigValidationError(
                    key_path="run_history.enabled",
                    message="run_history.enabled must be a boolean",
                )
            )

        limit = run_history.get("limit", 50)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
            errors.append(
                ConfigValidationError(
                    key_path="run_history.limit",
                    message="run_history.limit must be a positive integer",
                )
            )

    errors.extend(_string_capacity_validation_errors(cfg))

    output_value = cfg.get("output")
    output = _config_dict(output_value)
    if output_value is not None and output is None:
        errors.append(
            ConfigValidationError(
                key_path="output",
                message="output must be a table/object.",
            )
        )
    elif output is not None:
        for key in output:
            if key not in VALID_OUTPUT_KEYS:
                errors.append(
                    ConfigValidationError(
                        key_path=f"output.{key}",
                        message=f"Unknown output key '{key}'. Expected one of: {', '.join(sorted(VALID_OUTPUT_KEYS))}",
                    )
                )

        retention_lines = output.get("retention_lines", 4000)
        if not isinstance(retention_lines, int) or isinstance(retention_lines, bool) or retention_lines <= 0:
            errors.append(
                ConfigValidationError(
                    key_path="output.retention_lines",
                    message="output.retention_lines must be a positive integer",
                )
            )

    review_value = cfg.get("review")
    review = _config_dict(review_value)
    if review_value is not None and review is None:
        errors.append(
            ConfigValidationError(
                key_path="review",
                message="review must be a table/object.",
            )
        )
    elif review is not None:
        for key in review:
            if key not in VALID_REVIEW_KEYS:
                errors.append(
                    ConfigValidationError(
                        key_path=f"review.{key}",
                        message=f"Unknown review key '{key}'. Expected one of: {', '.join(sorted(VALID_REVIEW_KEYS))}",
                    )
                )

        output_dir = review.get("output_dir", "")
        if not isinstance(output_dir, str | Path):
            errors.append(
                ConfigValidationError(
                    key_path="review.output_dir",
                    message="review.output_dir must be a directory path string.",
                )
            )

    updates_value = cfg.get("updates")
    updates = _config_dict(updates_value)
    if updates_value is not None and updates is None:
        errors.append(
            ConfigValidationError(
                key_path="updates",
                message="updates must be a table/object.",
            )
        )
    elif updates is not None:
        for key in updates:
            if key not in VALID_UPDATES_KEYS:
                errors.append(
                    ConfigValidationError(
                        key_path=f"updates.{key}",
                        message=f"Unknown updates key '{key}'. Expected one of: {', '.join(sorted(VALID_UPDATES_KEYS))}",
                    )
                )
        enabled = updates.get("enabled", True)
        if not isinstance(enabled, bool):
            errors.append(
                ConfigValidationError(
                    key_path="updates.enabled",
                    message="updates.enabled must be a boolean",
                )
            )

    analysis_value = cfg.get("analysis")
    analysis = _config_dict(analysis_value)
    if analysis_value is not None and analysis is None:
        errors.append(
            ConfigValidationError(
                key_path="analysis",
                message="analysis must be a table/object.",
            )
        )
    elif analysis is not None:
        for key in analysis:
            if key not in VALID_ANALYSIS_KEYS:
                errors.append(
                    ConfigValidationError(
                        key_path=f"analysis.{key}",
                        message=f"Unknown analysis key '{key}'. Expected one of: {', '.join(sorted(VALID_ANALYSIS_KEYS))}",
                    )
                )
        errors.extend(_analysis_validation_errors(analysis))

    return _build_validation_result(errors)


def _json_setting_errors(value: object, key_path: str) -> list[ConfigValidationError]:
    if isinstance(value, bool | int | str):
        return []
    if isinstance(value, float):
        if not isfinite(value):
            return [ConfigValidationError(key_path=key_path, message=f"{key_path} must be a finite number")]
        return []
    if is_object_list(value):
        errors: list[ConfigValidationError] = []
        for index, item in enumerate(value):
            errors.extend(_json_setting_errors(item, f"{key_path}[{index}]"))
        return errors
    if is_str_keyed_dict(value):
        errors = []
        for key, item in value.items():
            errors.extend(_json_setting_errors(item, f"{key_path}.{key}"))
        return errors
    return [
        ConfigValidationError(
            key_path=key_path,
            message=f"{key_path} must be a JSON-compatible value (string, number, boolean, list, or table)",
        )
    ]


def _plugin_settings_validation_errors(analysis: ConfigObjectMap) -> list[ConfigValidationError]:
    value = analysis.get("plugin_settings")
    if value is None:
        return []
    if not is_str_keyed_dict(value):
        return [
            ConfigValidationError(
                key_path="analysis.plugin_settings",
                message="analysis.plugin_settings must be a table/object",
            )
        ]
    errors: list[ConfigValidationError] = []
    for namespace, table in value.items():
        key_path = f"analysis.plugin_settings.{namespace}"
        if not namespace.strip():
            errors.append(
                ConfigValidationError(key_path=key_path, message="Plugin settings namespace must be non-empty")
            )
            continue
        if not is_str_keyed_dict(table):
            errors.append(ConfigValidationError(key_path=key_path, message=f"{key_path} must be a table/object"))
            continue
        for setting, setting_value in table.items():
            errors.extend(_json_setting_errors(setting_value, f"{key_path}.{setting}"))
    return errors


def _analysis_validation_errors(analysis: ConfigObjectMap) -> list[ConfigValidationError]:
    errors: list[ConfigValidationError] = list(_plugin_settings_validation_errors(analysis))

    unsafe_default_tokens = analysis.get("unsafe_default_tokens")
    if unsafe_default_tokens is not None:
        if not is_object_list(unsafe_default_tokens):
            errors.append(
                ConfigValidationError(
                    key_path="analysis.unsafe_default_tokens",
                    message="analysis.unsafe_default_tokens must be a list of tokens",
                )
            )
        else:
            for index, token in enumerate(unsafe_default_tokens):
                if not isinstance(token, str) or not token.strip():
                    errors.append(
                        ConfigValidationError(
                            key_path=f"analysis.unsafe_default_tokens[{index}]",
                            message="analysis.unsafe_default_tokens entries must be non-empty strings",
                        )
                    )

    magic_number_ignore_below = analysis.get("magic_number_ignore_below")
    if magic_number_ignore_below is not None and (
        not isinstance(magic_number_ignore_below, int)
        or isinstance(magic_number_ignore_below, bool)
        or magic_number_ignore_below < 0
    ):
        errors.append(
            ConfigValidationError(
                key_path="analysis.magic_number_ignore_below",
                message="analysis.magic_number_ignore_below must be a non-negative integer",
            )
        )

    magic_number_allowed_values = analysis.get("magic_number_allowed_values")
    if magic_number_allowed_values is not None:
        if not is_object_list(magic_number_allowed_values):
            errors.append(
                ConfigValidationError(
                    key_path="analysis.magic_number_allowed_values",
                    message="analysis.magic_number_allowed_values must be a list of integers",
                )
            )
        else:
            for index, value in enumerate(magic_number_allowed_values):
                if not isinstance(value, int) or isinstance(value, bool):
                    errors.append(
                        ConfigValidationError(
                            key_path=f"analysis.magic_number_allowed_values[{index}]",
                            message="analysis.magic_number_allowed_values entries must be integers",
                        )
                    )

    for threshold_key in (
        "cyclomatic_module_threshold",
        "cyclomatic_step_threshold",
        "cyclomatic_equation_block_threshold",
        "fan_in_out_threshold",
        "source_byte_limit",
        "icf_byte_limit",
        "project_byte_limit",
        "icf_project_byte_limit",
        "icf_file_limit",
        "source_byte_limit_ceiling",
        "project_byte_limit_ceiling",
        "icf_byte_limit_ceiling",
        "icf_project_byte_limit_ceiling",
        "icf_file_limit_ceiling",
    ):
        threshold = analysis.get(threshold_key)
        if threshold is None:
            continue
        if not isinstance(threshold, int) or isinstance(threshold, bool) or threshold <= 0:
            errors.append(
                ConfigValidationError(
                    key_path=f"analysis.{threshold_key}",
                    message=f"analysis.{threshold_key} must be a positive integer",
                )
            )

    for float_key in ("module_grid", "module_grid_tolerance"):
        float_value = analysis.get(float_key)
        if float_value is None:
            continue
        if (
            not isinstance(float_value, int | float)
            or isinstance(float_value, bool)
            or not isfinite(float_value)
            or float_value <= 0
        ):
            errors.append(
                ConfigValidationError(
                    key_path=f"analysis.{float_key}",
                    message=f"analysis.{float_key} must be a positive number",
                )
            )

    cache_read_only = analysis.get("cache_read_only")
    if cache_read_only is not None and not isinstance(cache_read_only, bool):
        errors.append(
            ConfigValidationError(
                key_path="analysis.cache_read_only",
                message="analysis.cache_read_only must be a boolean",
            )
        )

    for cache_bound_key in ("unit_result_cache_max_size_bytes", "unit_result_cache_max_age_seconds"):
        bound = analysis.get(cache_bound_key)
        if bound is None:
            continue
        if not isinstance(bound, int) or isinstance(bound, bool) or bound <= 0:
            errors.append(
                ConfigValidationError(
                    key_path=f"analysis.{cache_bound_key}",
                    message=f"analysis.{cache_bound_key} must be a positive integer",
                )
            )

    return errors


def _ordered_target_roots(dirs: list[Path]) -> list[Path]:
    """Discovery roots in loader order, dropping a shadowed or repeated root."""
    return list(ordered_roots(dirs))


def target_exists(target: str, cfg: Mapping[str, object]) -> bool:
    # A target is a bare unit name. Use the parser's own predicate so
    # validation agrees with target discovery and the resolver about which
    # stems can name a unit at all.
    if not parser_api.is_unit_name(target):
        return False

    other_lib_dirs = _object_list(cfg.get("other_lib_dirs", []))
    dirs = _ordered_target_roots(
        [
            Path(_path_text(raw_path)).expanduser()
            for raw_path in (
                cfg.get("program_dir", ""),
                *other_lib_dirs,
                cfg.get("ABB_lib_dir", ""),
            )
            if _path_text(raw_path).strip()
        ]
    )

    # The parser owns mode candidates, ordered roots, language identity, and
    # exact/case-variant resolution. Its lookup resolves the target in the same
    # pass a load uses instead of a SattLint directory scan. Parser load
    # failures (OSError, ProjectLoadError) propagate: silently converting them
    # to "target does not exist" would mask the real error.
    mode = str(cfg.get("mode", "official")).strip().casefold()
    load_mode = parser_api.LoadMode.DRAFT if mode == "draft" else parser_api.LoadMode.OFFICIAL
    lookup = parser_api.ProjectLookup(dirs, load_mode)
    return lookup.find_code(target) is not None


def _selected_analyzer_keys(cfg: Mapping[str, object]) -> frozenset[str]:
    """Analyzer keys selected for this run, normalized for registry lookup.

    ``analyzers`` is a runtime-only selection: the checks preflight injects the
    project's chosen keys into the configuration mapping it hands to the
    self-check. It is not a persisted config key, so ``ConfigDict`` and
    ``VALID_TOP_LEVEL_CONFIG_KEYS`` deliberately omit it and a saved file never
    carries it.
    """
    return frozenset(str(value).strip().casefold() for value in _object_list(cfg.get("analyzers", [])))


def _optional_library_roots_needed(cfg: Mapping[str, object]) -> bool:
    """Whether a configured target is missing when only ``program_dir`` is searched.

    ``ABB_lib_dir`` and ``other_lib_dirs`` are optional inputs. Their absence
    matters only when the target set actually depends on them, so an unused
    path does not block an unrelated run.
    """
    targets = _configured_targets(cfg)
    if not targets:
        return False
    program_only: ConfigObjectMap = {**cfg, "ABB_lib_dir": "", "other_lib_dirs": []}
    return any(not target_exists(target, program_only) for target in targets)


def _path_text(value: object) -> str:
    """The path text a configured value carries, including custom fspath objects."""
    fspath_method = getattr(value, "__fspath__", None)
    if callable(fspath_method):
        text = fspath_method()
        if isinstance(text, str):
            return text
    return str(value)


def validate_loaded_config(cfg: Mapping[str, object]) -> ConfigValidationResult:
    errors: list[ConfigValidationError] = []

    for name in ("program_dir",):
        raw = _path_text(cfg.get(name, "")).strip()
        if not raw:
            continue
        path = Path(raw)
        if not path.exists():
            errors.append(
                ConfigValidationError(
                    key_path=name,
                    message=f"{name} does not exist: {path}",
                )
            )
            continue
        if not os.access(path, os.R_OK):
            errors.append(
                ConfigValidationError(
                    key_path=name,
                    message=f"{name} not readable: {path}",
                )
            )

    # The ICF directory is required only when the ICF analyzer is selected.
    if "icf" in _selected_analyzer_keys(cfg):
        raw_icf = _path_text(cfg.get("icf_dir", "")).strip()
        if raw_icf:
            path = Path(raw_icf)
            if not path.exists():
                errors.append(
                    ConfigValidationError(
                        key_path="icf_dir",
                        message=f"icf_dir does not exist: {path}",
                    )
                )
            elif not os.access(path, os.R_OK):
                errors.append(
                    ConfigValidationError(
                        key_path="icf_dir",
                        message=f"icf_dir not readable: {path}",
                    )
                )

    if _optional_library_roots_needed(cfg):
        raw_abb = _path_text(cfg.get("ABB_lib_dir", "")).strip()
        if raw_abb:
            path = Path(raw_abb)
            if not path.exists():
                errors.append(
                    ConfigValidationError(
                        key_path="ABB_lib_dir",
                        message=f"ABB_lib_dir does not exist: {path}",
                    )
                )
            elif not os.access(path, os.R_OK):
                errors.append(
                    ConfigValidationError(
                        key_path="ABB_lib_dir",
                        message=f"ABB_lib_dir not readable: {path}",
                    )
                )

        for index, raw_path in enumerate(_object_list(cfg.get("other_lib_dirs", []))):
            path = Path(_path_text(raw_path))
            if path.exists():
                continue
            errors.append(
                ConfigValidationError(
                    key_path=f"other_lib_dirs[{index}]",
                    message=f"other_lib_dirs entry missing: {path}",
                )
            )

    for index, target in enumerate(_configured_targets(cfg)):
        if target_exists(target, cfg):
            continue
        errors.append(
            ConfigValidationError(
                key_path=f"analyzed_programs_and_libraries[{index}]",
                message=f"{target} (not found)",
            )
        )

    return _build_validation_result(errors)


def validate_effective_config(cfg: Mapping[str, object]) -> ConfigValidationResult:
    return _merge_validation_results(validate_config(cfg), validate_loaded_config(cfg))

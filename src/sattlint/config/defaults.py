from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .string_capacities import standard_string_capacities_dict
from .types import ConfigDict, ConfigOverrideDict


@dataclass(frozen=True, slots=True)
class TopLevelConfigField:
    """One top-level configuration key: its built-in value and its purpose.

    Values are heterogeneous (lists, strings, tables), so the field holds them
    as ``object``; ``DEFAULT_CONFIG`` stays ``dict[str, Any]`` because callers
    index into it and narrow each section themselves.
    """

    default: object
    description: str
    affects_project_cache: bool = False


TOP_LEVEL_CONFIG_FIELDS: dict[str, TopLevelConfigField] = {
    "analyzed_programs_and_libraries": TopLevelConfigField(
        [],
        (
            "Names of program or library units to analyze. Selecting a different list does not change "
            "a target's parsed graph: the cache key names that target explicitly, so a filtered run "
            "reuses the same entry."
        ),
        affects_project_cache=False,
    ),
    "mode": TopLevelConfigField(
        "official", "Controls whether official or draft file extensions are resolved.", affects_project_cache=True
    ),
    "debug": TopLevelConfigField(False, "Enables verbose CLI diagnostics and debugging behavior."),
    "program_dir": TopLevelConfigField("", "Primary directory for program source files.", affects_project_cache=True),
    "ABB_lib_dir": TopLevelConfigField(
        "", "Primary directory for ABB dependency libraries.", affects_project_cache=True
    ),
    "icf_dir": TopLevelConfigField(
        "", "Directory containing ICF files used by ICF tooling and validation.", affects_project_cache=True
    ),
    "other_lib_dirs": TopLevelConfigField(
        [],
        "Additional dependency library directories searched after the primary program and ABB roots.",
        affects_project_cache=True,
    ),
    "string_capacities": TopLevelConfigField(
        standard_string_capacities_dict(),
        (
            "Required capacity of each SattLine string datatype. Every project file states the table "
            "explicitly; it feeds string inference, validation, and the analysis cache key."
        ),
        affects_project_cache=True,
    ),
    "run_history": TopLevelConfigField(
        {
            "enabled": True,
            "limit": 50,
        },
        "Run history retention: whether completed analysis runs are saved and how many recent runs to keep.",
    ),
    "output": TopLevelConfigField(
        {
            "retention_lines": 4000,
        },
        "Session output retention: how many lines the live output pane keeps.",
    ),
    "review": TopLevelConfigField(
        {
            "output_dir": "",
        },
        (
            "Change Review output: directory where generated review artifacts are written. "
            "Leave empty to use the default change-review directory."
        ),
    ),
    "updates": TopLevelConfigField(
        {
            "enabled": True,
        },
        "Release update checks: whether the interactive shell checks PyPI and advises an upgrade.",
    ),
    "analysis": TopLevelConfigField(
        {},
        "Analyzer-specific configuration.",
    ),
}

REQUIRED_TOP_LEVEL_CONFIG_KEYS = tuple(TOP_LEVEL_CONFIG_FIELDS)
VALID_TOP_LEVEL_CONFIG_KEYS = frozenset(REQUIRED_TOP_LEVEL_CONFIG_KEYS)
TOP_LEVEL_CONFIG_CONTRACT = {key: field.description for key, field in TOP_LEVEL_CONFIG_FIELDS.items()}

DEFAULT_CONFIG: dict[str, Any] = {key: field.default for key, field in TOP_LEVEL_CONFIG_FIELDS.items()}

PROJECT_CACHE_CONFIG_KEYS = tuple(key for key, field in TOP_LEVEL_CONFIG_FIELDS.items() if field.affects_project_cache)


def _typed_dict_keys(typed_dict_cls: type[ConfigDict] | type[ConfigOverrideDict]) -> frozenset[str]:
    """Every key a TypedDict declares, required and optional, inherited included."""
    return typed_dict_cls.__required_keys__ | typed_dict_cls.__optional_keys__


def _assert_top_level_config_contract() -> None:
    required_keys = frozenset(REQUIRED_TOP_LEVEL_CONFIG_KEYS)
    if required_keys != _typed_dict_keys(ConfigDict):
        raise RuntimeError("ConfigDict keys must stay in sync with TOP_LEVEL_CONFIG_FIELDS")
    if _typed_dict_keys(ConfigOverrideDict) != VALID_TOP_LEVEL_CONFIG_KEYS:
        raise RuntimeError("ConfigOverrideDict keys must stay in sync with top-level config validation")


_assert_top_level_config_contract()

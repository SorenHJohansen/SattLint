"""Typed configuration schema shared across the SattLint app."""

from __future__ import annotations

from os import PathLike
from pathlib import Path
from typing import Literal, TypedDict

from .string_capacities import StringCapacitiesDict

type ConfigMode = Literal["official", "draft"]
type ConfigPathValue = str | PathLike[str] | Path
type ConfigObjectMap = dict[str, object]


class RunHistoryConfig(TypedDict):
    enabled: bool
    limit: int


class RunHistoryConfigOverride(TypedDict, total=False):
    enabled: bool
    limit: int


class OutputConfig(TypedDict):
    retention_lines: int


class OutputConfigOverride(TypedDict, total=False):
    retention_lines: int


class ReviewConfig(TypedDict):
    output_dir: ConfigPathValue


class ReviewConfigOverride(TypedDict, total=False):
    output_dir: ConfigPathValue


class UpdatesConfig(TypedDict):
    enabled: bool


class UpdatesConfigOverride(TypedDict, total=False):
    enabled: bool


class AnalysisConfig(TypedDict):
    unsafe_default_tokens: list[str]
    magic_number_ignore_below: int
    magic_number_allowed_values: list[int]
    cyclomatic_module_threshold: int
    cyclomatic_step_threshold: int
    cyclomatic_equation_block_threshold: int
    fan_in_out_threshold: int
    module_grid: float
    module_grid_tolerance: float
    source_byte_limit: int
    icf_byte_limit: int
    project_byte_limit: int
    icf_project_byte_limit: int
    icf_file_limit: int
    source_byte_limit_ceiling: int
    project_byte_limit_ceiling: int
    icf_byte_limit_ceiling: int
    icf_project_byte_limit_ceiling: int
    icf_file_limit_ceiling: int
    plugin_settings: dict[str, object]
    cache_read_only: bool
    unit_result_cache_max_size_bytes: int
    unit_result_cache_max_age_seconds: int


class AnalysisConfigOverride(TypedDict, total=False):
    unsafe_default_tokens: list[str]
    magic_number_ignore_below: int
    magic_number_allowed_values: list[int]
    cyclomatic_module_threshold: int
    cyclomatic_step_threshold: int
    cyclomatic_equation_block_threshold: int
    fan_in_out_threshold: int
    module_grid: float
    module_grid_tolerance: float
    source_byte_limit: int
    icf_byte_limit: int
    project_byte_limit: int
    icf_project_byte_limit: int
    icf_file_limit: int
    source_byte_limit_ceiling: int
    project_byte_limit_ceiling: int
    icf_byte_limit_ceiling: int
    icf_project_byte_limit_ceiling: int
    icf_file_limit_ceiling: int
    plugin_settings: dict[str, object]
    cache_read_only: bool
    unit_result_cache_max_size_bytes: int
    unit_result_cache_max_age_seconds: int


class ConfigDict(TypedDict):
    analyzed_programs_and_libraries: list[str]
    mode: ConfigMode
    debug: bool
    program_dir: ConfigPathValue
    ABB_lib_dir: ConfigPathValue
    icf_dir: ConfigPathValue
    other_lib_dirs: list[ConfigPathValue]
    string_capacities: StringCapacitiesDict
    run_history: RunHistoryConfig
    output: OutputConfig
    review: ReviewConfig
    updates: UpdatesConfig
    analysis: AnalysisConfig


class ConfigOverrideDict(TypedDict, total=False):
    analyzed_programs_and_libraries: list[str]
    mode: str
    debug: bool
    program_dir: ConfigPathValue
    ABB_lib_dir: ConfigPathValue
    icf_dir: ConfigPathValue
    other_lib_dirs: list[ConfigPathValue]
    string_capacities: StringCapacitiesDict
    run_history: RunHistoryConfigOverride
    output: OutputConfigOverride
    review: ReviewConfigOverride
    updates: UpdatesConfigOverride
    analysis: AnalysisConfigOverride


__all__ = [
    "AnalysisConfig",
    "AnalysisConfigOverride",
    "ConfigDict",
    "ConfigMode",
    "ConfigObjectMap",
    "ConfigOverrideDict",
    "ConfigPathValue",
    "OutputConfig",
    "OutputConfigOverride",
    "ReviewConfig",
    "ReviewConfigOverride",
    "RunHistoryConfig",
    "RunHistoryConfigOverride",
    "StringCapacitiesDict",
    "UpdatesConfig",
    "UpdatesConfigOverride",
]

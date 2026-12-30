"""Typed accessors for analyzer-specific configuration under ``analysis``.

Analyzers read their knobs through these helpers so the config shape stays in
one place instead of each analyzer reaching into ``cfg["analysis"][...]`` with
loose dict lookups.
"""

from __future__ import annotations

from collections.abc import Mapping
from math import isfinite

from ._narrow import is_object_list, is_str_keyed_dict

DEFAULT_UNSAFE_DEFAULT_TOKENS = ("bypass", "enable")

#: Integer literals whose magnitude is below this value are structural rather
#: than magic: loop indices, counts, and small offsets. A project can raise it.
DEFAULT_MAGIC_NUMBER_IGNORE_BELOW = 21
#: Exact integer literals a project treats as named constants worth keeping.
DEFAULT_MAGIC_NUMBER_ALLOWED_VALUES: frozenset[int] = frozenset()

DEFAULT_CYCLOMATIC_MODULE_THRESHOLD = 20
DEFAULT_CYCLOMATIC_STEP_THRESHOLD = 10
DEFAULT_CYCLOMATIC_EQUATION_BLOCK_THRESHOLD = 10

DEFAULT_FAN_IN_OUT_THRESHOLD = 3

#: Largest source file the loader parses. A hostile or accidental giant file
#: is refused before the parser reads any of its bytes. Real library bodies
#: reach the low tens of MiB, so the default leaves room above them instead of
#: refusing a project that is merely large.
DEFAULT_SOURCE_BYTE_LIMIT = 32 * 1024 * 1024
#: Largest ICF file the ICF analyzer reads.
DEFAULT_ICF_BYTE_LIMIT = 16 * 1024 * 1024
#: Largest total of source bytes over every configured root.
DEFAULT_PROJECT_BYTE_LIMIT = 512 * 1024 * 1024
#: Largest total of ICF bytes the ICF analyzer reads in one run.
DEFAULT_ICF_PROJECT_BYTE_LIMIT = 256 * 1024 * 1024
#: Most ICF files the ICF analyzer reads in one run.
DEFAULT_ICF_FILE_LIMIT = 64

#: User-level ceilings a project file cannot raise. A project controls the
#: limits above, so without a ceiling an untrusted project could set one high
#: enough to exhaust memory. The ceiling lives in the user configuration and is
#: stamped over the project's value when the effective configuration is built.
DEFAULT_SOURCE_BYTE_LIMIT_CEILING = 8 * DEFAULT_SOURCE_BYTE_LIMIT
DEFAULT_PROJECT_BYTE_LIMIT_CEILING = 8 * DEFAULT_PROJECT_BYTE_LIMIT
DEFAULT_ICF_BYTE_LIMIT_CEILING = 8 * DEFAULT_ICF_BYTE_LIMIT
DEFAULT_ICF_PROJECT_BYTE_LIMIT_CEILING = 4 * DEFAULT_ICF_PROJECT_BYTE_LIMIT
DEFAULT_ICF_FILE_LIMIT_CEILING = 8 * DEFAULT_ICF_FILE_LIMIT

#: The ceiling key that bounds each configured limit, with its default.
BYTE_LIMIT_CEILINGS: dict[str, int] = {
    "source_byte_limit_ceiling": DEFAULT_SOURCE_BYTE_LIMIT_CEILING,
    "project_byte_limit_ceiling": DEFAULT_PROJECT_BYTE_LIMIT_CEILING,
    "icf_byte_limit_ceiling": DEFAULT_ICF_BYTE_LIMIT_CEILING,
    "icf_project_byte_limit_ceiling": DEFAULT_ICF_PROJECT_BYTE_LIMIT_CEILING,
    "icf_file_limit_ceiling": DEFAULT_ICF_FILE_LIMIT_CEILING,
}

#: Default maximum size of the per-unit result cache directory, in bytes.
#: When exceeded, least-recently-used entries are pruned until under the bound.
DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES = 256 * 1024 * 1024
#: Default maximum age of a per-unit result cache entry, in seconds (30 days).
#: Entries older than this are pruned on cache open.
DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS = 30 * 24 * 60 * 60

#: The drawing grid a module uses when it writes no ``Grid`` clause.
DEFAULT_MODULE_GRID = 0.02
#: Distance below which a value counts as sitting exactly on the grid.
#: Serialized sources write coordinates with up to six decimals, so the
#: tolerance absorbs that rounding without hiding a real off-grid value.
DEFAULT_MODULE_GRID_TOLERANCE = 1e-5


def _analysis_section(config: Mapping[str, object] | None) -> dict[str, object]:
    """The ``[analysis]`` table of *config*, or an empty table when it is absent."""
    if not config:
        return {}
    analysis = config.get("analysis")
    return analysis if is_str_keyed_dict(analysis) else {}


def _positive_int(value: object, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return default


def _non_negative_int(value: object, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return default


def magic_number_ignore_below(config: Mapping[str, object] | None) -> int:
    """Return the magnitude below which an integer literal is not a magic number."""
    return _non_negative_int(
        _analysis_section(config).get("magic_number_ignore_below"),
        DEFAULT_MAGIC_NUMBER_IGNORE_BELOW,
    )


def magic_number_allowed_values(config: Mapping[str, object] | None) -> frozenset[int]:
    """Return the exact integer literals a project exempts from the check."""
    raw_values = _analysis_section(config).get("magic_number_allowed_values")
    if not is_object_list(raw_values):
        return DEFAULT_MAGIC_NUMBER_ALLOWED_VALUES
    return frozenset(value for value in raw_values if isinstance(value, int) and not isinstance(value, bool))


def unsafe_default_tokens(config: Mapping[str, object] | None) -> tuple[str, ...]:
    """Return the configured unsafe-default token set.

    When ``analysis.unsafe_default_tokens`` is configured it replaces the
    default ``bypass``/``enable`` set; otherwise the defaults apply.
    """
    raw_tokens = _analysis_section(config).get("unsafe_default_tokens")
    if not is_object_list(raw_tokens):
        return DEFAULT_UNSAFE_DEFAULT_TOKENS
    tokens = tuple(token for token in (str(item).strip() for item in raw_tokens) if token)
    return tokens or DEFAULT_UNSAFE_DEFAULT_TOKENS


def cyclomatic_module_threshold(config: Mapping[str, object] | None) -> int:
    return _positive_int(
        _analysis_section(config).get("cyclomatic_module_threshold"),
        DEFAULT_CYCLOMATIC_MODULE_THRESHOLD,
    )


def cyclomatic_step_threshold(config: Mapping[str, object] | None) -> int:
    return _positive_int(
        _analysis_section(config).get("cyclomatic_step_threshold"),
        DEFAULT_CYCLOMATIC_STEP_THRESHOLD,
    )


def cyclomatic_equation_block_threshold(config: Mapping[str, object] | None) -> int:
    return _positive_int(
        _analysis_section(config).get("cyclomatic_equation_block_threshold"),
        DEFAULT_CYCLOMATIC_EQUATION_BLOCK_THRESHOLD,
    )


def _positive_float(value: object, default: float) -> float:
    if isinstance(value, int | float) and not isinstance(value, bool) and isfinite(value) and value > 0:
        return float(value)
    return default


def fan_in_out_threshold(config: Mapping[str, object] | None) -> int:
    return _positive_int(
        _analysis_section(config).get("fan_in_out_threshold"),
        DEFAULT_FAN_IN_OUT_THRESHOLD,
    )


def module_grid(config: Mapping[str, object] | None) -> float:
    """The drawing grid used when a module writes no ``Grid`` clause."""
    return _positive_float(_analysis_section(config).get("module_grid"), DEFAULT_MODULE_GRID)


def module_grid_tolerance(config: Mapping[str, object] | None) -> float:
    """The distance below which a value counts as sitting exactly on the grid."""
    return _positive_float(
        _analysis_section(config).get("module_grid_tolerance"),
        DEFAULT_MODULE_GRID_TOLERANCE,
    )


def _requested_int(config: Mapping[str, object] | None, key: str, default: int) -> int:
    return _positive_int(_analysis_section(config).get(key), default)


def _effective_int(
    config: Mapping[str, object] | None, key: str, default: int, ceiling_key: str, ceiling_default: int
) -> int:
    requested = _requested_int(config, key, default)
    ceiling = _requested_int(config, ceiling_key, ceiling_default)
    return min(requested, ceiling)


def byte_limit_ceilings(config: Mapping[str, object] | None) -> dict[str, int]:
    """The user-level ceilings the effective configuration must not exceed."""
    section = _analysis_section(config)
    return {key: _positive_int(section.get(key), default) for key, default in BYTE_LIMIT_CEILINGS.items()}


def source_byte_limit_requested(config: Mapping[str, object] | None) -> int:
    """Largest source file the configuration asks for, before the ceiling."""
    return _requested_int(config, "source_byte_limit", DEFAULT_SOURCE_BYTE_LIMIT)


def source_byte_limit_ceiling(config: Mapping[str, object] | None) -> int:
    """Largest source-file limit the user configuration allows."""
    return _requested_int(config, "source_byte_limit_ceiling", DEFAULT_SOURCE_BYTE_LIMIT_CEILING)


def source_byte_limit(config: Mapping[str, object] | None) -> int:
    """Largest source file the loader parses, in bytes, after the ceiling."""
    return _effective_int(
        config,
        "source_byte_limit",
        DEFAULT_SOURCE_BYTE_LIMIT,
        "source_byte_limit_ceiling",
        DEFAULT_SOURCE_BYTE_LIMIT_CEILING,
    )


def icf_byte_limit_requested(config: Mapping[str, object] | None) -> int:
    """Largest ICF file the configuration asks for, before the ceiling."""
    return _requested_int(config, "icf_byte_limit", DEFAULT_ICF_BYTE_LIMIT)


def icf_byte_limit_ceiling(config: Mapping[str, object] | None) -> int:
    """Largest per-file ICF limit the user configuration allows."""
    return _requested_int(config, "icf_byte_limit_ceiling", DEFAULT_ICF_BYTE_LIMIT_CEILING)


def icf_byte_limit(config: Mapping[str, object] | None) -> int:
    """Largest ICF file the ICF analyzer reads, in bytes, after the ceiling."""
    return _effective_int(
        config,
        "icf_byte_limit",
        DEFAULT_ICF_BYTE_LIMIT,
        "icf_byte_limit_ceiling",
        DEFAULT_ICF_BYTE_LIMIT_CEILING,
    )


def icf_project_byte_limit_requested(config: Mapping[str, object] | None) -> int:
    """Largest total of ICF bytes the configuration asks for, before the ceiling."""
    return _requested_int(config, "icf_project_byte_limit", DEFAULT_ICF_PROJECT_BYTE_LIMIT)


def icf_project_byte_limit_ceiling(config: Mapping[str, object] | None) -> int:
    """Largest aggregate ICF budget the user configuration allows."""
    return _requested_int(
        config,
        "icf_project_byte_limit_ceiling",
        DEFAULT_ICF_PROJECT_BYTE_LIMIT_CEILING,
    )


def icf_project_byte_limit(config: Mapping[str, object] | None) -> int:
    """Largest total of ICF bytes the ICF analyzer reads in one run."""
    return _effective_int(
        config,
        "icf_project_byte_limit",
        DEFAULT_ICF_PROJECT_BYTE_LIMIT,
        "icf_project_byte_limit_ceiling",
        DEFAULT_ICF_PROJECT_BYTE_LIMIT_CEILING,
    )


def icf_file_limit_requested(config: Mapping[str, object] | None) -> int:
    """Most ICF files the configuration asks for, before the ceiling."""
    return _requested_int(config, "icf_file_limit", DEFAULT_ICF_FILE_LIMIT)


def icf_file_limit_ceiling(config: Mapping[str, object] | None) -> int:
    """Largest ICF file count the user configuration allows."""
    return _requested_int(config, "icf_file_limit_ceiling", DEFAULT_ICF_FILE_LIMIT_CEILING)


def icf_file_limit(config: Mapping[str, object] | None) -> int:
    """Most ICF files the ICF analyzer reads in one run."""
    return _effective_int(
        config,
        "icf_file_limit",
        DEFAULT_ICF_FILE_LIMIT,
        "icf_file_limit_ceiling",
        DEFAULT_ICF_FILE_LIMIT_CEILING,
    )


def project_byte_limit_requested(config: Mapping[str, object] | None) -> int:
    """Largest total of source bytes the configuration asks for, before the ceiling."""
    return _requested_int(config, "project_byte_limit", DEFAULT_PROJECT_BYTE_LIMIT)


def project_byte_limit_ceiling(config: Mapping[str, object] | None) -> int:
    """Largest aggregate source budget the user configuration allows."""
    return _requested_int(config, "project_byte_limit_ceiling", DEFAULT_PROJECT_BYTE_LIMIT_CEILING)


def project_byte_limit(config: Mapping[str, object] | None) -> int:
    """Largest total of source bytes over every configured root, after the ceiling."""
    return _effective_int(
        config,
        "project_byte_limit",
        DEFAULT_PROJECT_BYTE_LIMIT,
        "project_byte_limit_ceiling",
        DEFAULT_PROJECT_BYTE_LIMIT_CEILING,
    )


def limit_override_notices(config: Mapping[str, object] | None) -> tuple[str, ...]:
    """Name every limit a ceiling lowered, with both values.

    The ceiling is part of the user configuration, so a project file can lower a
    limit but not raise it past the ceiling. Reporting the pair keeps the clamp
    visible instead of silently changing the limit the project asked for.
    """
    notices: list[str] = []
    for key, requested, ceiling, unit in (
        (
            "source_byte_limit",
            source_byte_limit_requested(config),
            source_byte_limit_ceiling(config),
            "bytes",
        ),
        (
            "project_byte_limit",
            project_byte_limit_requested(config),
            project_byte_limit_ceiling(config),
            "bytes",
        ),
        ("icf_byte_limit", icf_byte_limit_requested(config), icf_byte_limit_ceiling(config), "bytes"),
        (
            "icf_project_byte_limit",
            icf_project_byte_limit_requested(config),
            icf_project_byte_limit_ceiling(config),
            "bytes",
        ),
        ("icf_file_limit", icf_file_limit_requested(config), icf_file_limit_ceiling(config), "files"),
    ):
        if requested <= ceiling:
            continue
        notices.append(
            f"[analysis].{key} is {requested} {unit}, above the user-config "
            f"[analysis].{key}_ceiling of {ceiling} {unit}; the run uses {ceiling} {unit}."
        )
    return tuple(notices)


def unit_result_cache_max_size_bytes(config: Mapping[str, object] | None) -> int:
    """Maximum size of the per-unit result cache directory, in bytes."""
    return _positive_int(
        _analysis_section(config).get("unit_result_cache_max_size_bytes"),
        DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES,
    )


def unit_result_cache_max_age_seconds(config: Mapping[str, object] | None) -> int:
    """Maximum age of a per-unit result cache entry, in seconds."""
    return _positive_int(
        _analysis_section(config).get("unit_result_cache_max_age_seconds"),
        DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS,
    )


def all_plugin_settings(config: Mapping[str, object] | None) -> dict[str, dict[str, object]]:
    """Return every configured plugin settings namespace, validated to tables."""
    raw_table = _analysis_section(config).get("plugin_settings")
    if not is_str_keyed_dict(raw_table):
        return {}
    return {namespace: dict(table) for namespace, table in raw_table.items() if is_str_keyed_dict(table)}


def plugin_settings(config: Mapping[str, object] | None, namespace: str) -> dict[str, object]:
    """Return one plugin's ``[analysis.plugin_settings.<namespace>]`` table."""
    return dict(all_plugin_settings(config).get(namespace, {}))


def effective_analysis_settings(config: Mapping[str, object] | None) -> dict[str, object]:
    """Every analysis setting the analyzers actually use, defaults included.

    Configuration stores only the keys a user set, so showing the raw table
    would hide the defaults and disagree with the run. This resolves each
    accessor once, which is also the shape ``project show`` renders.
    """
    return {
        "unsafe_default_tokens": list(unsafe_default_tokens(config)),
        "magic_number_ignore_below": magic_number_ignore_below(config),
        "magic_number_allowed_values": sorted(magic_number_allowed_values(config)),
        "cyclomatic_module_threshold": cyclomatic_module_threshold(config),
        "cyclomatic_step_threshold": cyclomatic_step_threshold(config),
        "cyclomatic_equation_block_threshold": cyclomatic_equation_block_threshold(config),
        "fan_in_out_threshold": fan_in_out_threshold(config),
        "module_grid": module_grid(config),
        "module_grid_tolerance": module_grid_tolerance(config),
        "source_byte_limit": source_byte_limit(config),
        "icf_byte_limit": icf_byte_limit(config),
        "project_byte_limit": project_byte_limit(config),
        "icf_project_byte_limit": icf_project_byte_limit(config),
        "icf_file_limit": icf_file_limit(config),
        **byte_limit_ceilings(config),
        "plugin_settings": all_plugin_settings(config),
        "unit_result_cache_max_size_bytes": unit_result_cache_max_size_bytes(config),
        "unit_result_cache_max_age_seconds": unit_result_cache_max_age_seconds(config),
    }


__all__ = [
    "BYTE_LIMIT_CEILINGS",
    "DEFAULT_CYCLOMATIC_EQUATION_BLOCK_THRESHOLD",
    "DEFAULT_CYCLOMATIC_MODULE_THRESHOLD",
    "DEFAULT_CYCLOMATIC_STEP_THRESHOLD",
    "DEFAULT_FAN_IN_OUT_THRESHOLD",
    "DEFAULT_ICF_BYTE_LIMIT",
    "DEFAULT_ICF_BYTE_LIMIT_CEILING",
    "DEFAULT_ICF_FILE_LIMIT",
    "DEFAULT_ICF_FILE_LIMIT_CEILING",
    "DEFAULT_ICF_PROJECT_BYTE_LIMIT",
    "DEFAULT_ICF_PROJECT_BYTE_LIMIT_CEILING",
    "DEFAULT_MAGIC_NUMBER_ALLOWED_VALUES",
    "DEFAULT_MAGIC_NUMBER_IGNORE_BELOW",
    "DEFAULT_MODULE_GRID",
    "DEFAULT_MODULE_GRID_TOLERANCE",
    "DEFAULT_PROJECT_BYTE_LIMIT",
    "DEFAULT_PROJECT_BYTE_LIMIT_CEILING",
    "DEFAULT_SOURCE_BYTE_LIMIT",
    "DEFAULT_SOURCE_BYTE_LIMIT_CEILING",
    "DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS",
    "DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES",
    "DEFAULT_UNSAFE_DEFAULT_TOKENS",
    "all_plugin_settings",
    "byte_limit_ceilings",
    "cyclomatic_equation_block_threshold",
    "cyclomatic_module_threshold",
    "cyclomatic_step_threshold",
    "effective_analysis_settings",
    "fan_in_out_threshold",
    "icf_byte_limit",
    "icf_byte_limit_ceiling",
    "icf_byte_limit_requested",
    "icf_file_limit",
    "icf_file_limit_ceiling",
    "icf_file_limit_requested",
    "icf_project_byte_limit",
    "icf_project_byte_limit_ceiling",
    "icf_project_byte_limit_requested",
    "limit_override_notices",
    "magic_number_allowed_values",
    "magic_number_ignore_below",
    "module_grid",
    "module_grid_tolerance",
    "plugin_settings",
    "project_byte_limit",
    "project_byte_limit_ceiling",
    "project_byte_limit_requested",
    "source_byte_limit",
    "source_byte_limit_ceiling",
    "source_byte_limit_requested",
    "unit_result_cache_max_age_seconds",
    "unit_result_cache_max_size_bytes",
    "unsafe_default_tokens",
]

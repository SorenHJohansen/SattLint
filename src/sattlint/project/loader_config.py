"""Config coercion and parser-binding construction for project loading.

Builds the ``ParserProjectBinding`` the project-loading application seams feed
into :mod:`sattlint.project.parser_adapter`, plus the timing-helper aliases and
the cfg validation the project loader runs before parsing.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Protocol, TypeGuard

from ..config.string_capacities import resolve_string_capacities
from ..core.syntax import CodeMode, normalize_code_mode
from .parser_adapter import ParserProjectBinding

LoadStageTimingSink = Callable[[str, str, float], None]
GraphicsLoadTimingSink = Callable[[str, str, float], None]
_LOADER_CONFIG_KEYS = ("program_dir", "other_lib_dirs", "ABB_lib_dir", "mode", "debug")

log = logging.getLogger("SattLint")


def _make_debug_fn(enabled: bool) -> Callable[[str], None] | None:
    if not enabled:
        return None

    def debug_fn(msg: str) -> None:
        for line in str(msg).splitlines() or [""]:
            log.debug(f"[DEBUG] {line}")

    return debug_fn


class _HasStringValue(Protocol):
    value: str


def _has_string_value(value: object) -> TypeGuard[_HasStringValue]:
    return isinstance(getattr(value, "value", None), str)


def _is_object_iterable(value: object) -> TypeGuard[Iterable[object]]:
    return isinstance(value, Iterable) and not isinstance(value, (str, bytes))


def _coerce_fspath_text(value: object) -> str | None:
    fspath_method = getattr(value, "__fspath__", None)
    if not callable(fspath_method):
        return None
    normalized_path = fspath_method()
    return normalized_path if isinstance(normalized_path, str) else None


def _coerce_optional_path_config_value(value: object, *, key: str) -> Path | None:
    """Coerce a path key where a blank value means "not configured".

    A blank root is not the current directory. The parser would otherwise
    search the process working directory before the configured libraries, and
    the project containment check never sees that path. A leading ``~`` is
    expanded, matching target discovery and cache resolution, so the binding
    and the listed targets name the same root.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return Path(value).expanduser() if value.strip() else None
    if isinstance(value, Path):
        return value.expanduser()
    normalized_path = _coerce_fspath_text(value)
    if normalized_path is not None:
        return Path(normalized_path).expanduser() if normalized_path.strip() else None
    raise ValueError(f"Loader config key {key!r} must be path-like, got {type(value).__name__}")


def _coerce_path_sequence_config_value(value: object, *, key: str) -> tuple[Path, ...]:
    if not _is_object_iterable(value):
        raise ValueError(f"Loader config key {key!r} must be an iterable of path-like values")
    coerced = (_coerce_optional_path_config_value(item, key=key) for item in value)
    return tuple(path for path in coerced if path is not None)


def _coerce_bool_config_value(value: object, *, key: str) -> bool:
    if isinstance(value, bool):
        return value
    raise ValueError(f"Loader config key {key!r} must be a bool, got {type(value).__name__}")


def _coerce_code_mode(value: object) -> CodeMode:
    if value is None or isinstance(value, (str, CodeMode)):
        normalized_mode = normalize_code_mode(value)
    elif _has_string_value(value):
        normalized_mode = normalize_code_mode(value.value)
    else:
        normalized_mode = None

    if normalized_mode is None:
        raise ValueError(f"Unsupported code mode: {value!r}")
    return normalized_mode


def validate_loader_config(cfg: Mapping[str, object]) -> None:
    missing_keys = [key for key in _LOADER_CONFIG_KEYS if key not in cfg]
    if missing_keys:
        raise ValueError(f"Missing loader config keys: {', '.join(missing_keys)}")


def build_parser_binding(
    cfg: Mapping[str, object],
    *,
    status_update_fn: Callable[[str], None] | None = None,
    stage_timing_sink: LoadStageTimingSink | None = None,
    graphics_timing_sink: GraphicsLoadTimingSink | None = None,
    parser_cache_dir: Path | None = None,
) -> ParserProjectBinding:
    validate_loader_config(cfg)

    program_dir = _coerce_optional_path_config_value(cfg["program_dir"], key="program_dir")
    other_lib_dirs = _coerce_path_sequence_config_value(cfg["other_lib_dirs"], key="other_lib_dirs")
    abb_lib_dir = _coerce_optional_path_config_value(cfg.get("ABB_lib_dir"), key="ABB_lib_dir")
    mode = _coerce_code_mode(cfg["mode"])
    debug = _coerce_bool_config_value(cfg["debug"], key="debug")

    return ParserProjectBinding(
        program_dir=program_dir,
        other_lib_dirs=other_lib_dirs,
        abb_lib_dir=abb_lib_dir,
        mode=mode,
        debug_fn=_make_debug_fn(debug),
        status_update_fn=status_update_fn,
        stage_timing_sink=stage_timing_sink,
        graphics_timing_sink=graphics_timing_sink,
        string_capacities=resolve_string_capacities(cfg),
        parser_cache_dir=parser_cache_dir,
    )

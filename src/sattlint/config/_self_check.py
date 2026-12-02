from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path

from .. import console as console_module
from ._narrow import is_object_sequence
from .defaults import REQUIRED_TOP_LEVEL_CONFIG_KEYS
from .validation import (
    configured_targets,
    validate_config,
    validate_loaded_config,
    validation_errors_by_key,
)

emit_output = console_module.print_output


def _path_text(raw: object) -> str | None:
    """The path text a config value carries, or None when it is not path-like."""
    if isinstance(raw, str):
        return raw
    fspath_method = getattr(raw, "__fspath__", None)
    if not callable(fspath_method):
        return None
    text = fspath_method()
    return text if isinstance(text, str) else None


def _self_check_directories(cfg: Mapping[str, object], *, errors_by_key: dict[str, tuple[str, ...]]) -> bool:
    ok = True

    for name in ("program_dir", "ABB_lib_dir", "icf_dir"):
        raw = cfg.get(name, "")
        text = _path_text(raw)
        if text is None:
            emit_output(f"{name} must be a path string, not {type(raw).__name__}")
            ok = False
            continue
        if not text:
            emit_output(f"WARNING {name} not set")
            continue
        path = Path(text)
        messages = errors_by_key.get(name, ())
        if messages:
            for message in messages:
                emit_output(message)
            ok = False
        else:
            emit_output(f"{name}: {path}")

    raw_dirs = cfg.get("other_lib_dirs", [])
    if not is_object_sequence(raw_dirs):
        emit_output(f"other_lib_dirs must be a list of path strings, not {type(raw_dirs).__name__}")
        ok = False
        raw_dirs = ()
    for index, raw_path in enumerate(raw_dirs):
        text = _path_text(raw_path)
        if text is None:
            emit_output(f"other_lib_dirs[{index}] must be a path string, not {type(raw_path).__name__}")
            ok = False
            continue
        path = Path(text)
        messages = errors_by_key.get(f"other_lib_dirs[{index}]", ())
        if messages:
            for message in messages:
                emit_output(message)
            ok = False
        else:
            emit_output(f"other_lib_dirs: {path}")

    return ok


def _self_check_targets(cfg: Mapping[str, object], *, errors_by_key: dict[str, tuple[str, ...]]) -> bool:
    ok = True
    targets = list(configured_targets(cfg))
    if not targets:
        emit_output("WARNING analyzed_programs_and_libraries is empty")
        emit_output("Configure targets before running analyses, documentation, or AST cache refresh.")
        return ok

    emit_output("Analyzed programs/libraries:")
    for index, target in enumerate(targets):
        messages = errors_by_key.get(f"analyzed_programs_and_libraries[{index}]", ())
        if messages:
            for message in messages:
                emit_output(message)
            ok = False
        else:
            emit_output(f"\u2714 {target}")
    return ok


def _report_validation_namespace(cfg: Mapping[str, object], namespace: str) -> bool:
    validation = validate_config(cfg)
    ok = True
    for error in validation.errors:
        if not error.key_path.startswith(namespace):
            continue
        emit_output(error.message)
        ok = False
    return ok


def self_check(cfg: Mapping[str, object]) -> bool:
    emit_output("\n--- Self-check diagnostics ---")
    ok = True

    emit_output(f"\u2714 Python {sys.version.split()[0]}")

    for key in REQUIRED_TOP_LEVEL_CONFIG_KEYS:
        if key not in cfg:
            emit_output(f"\u2718 Missing config key: {key}")
            ok = False

    validation = validate_loaded_config(cfg)
    errors_by_key = validation_errors_by_key(validation)

    ok = _self_check_directories(cfg, errors_by_key=errors_by_key) and ok
    ok = _self_check_targets(cfg, errors_by_key=errors_by_key) and ok
    ok = _report_validation_namespace(cfg, "analysis") and ok

    emit_output("------------------------------\n")
    return ok

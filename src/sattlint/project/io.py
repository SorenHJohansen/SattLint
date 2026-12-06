"""Load, save, discover, and scaffold .slproj project files."""

from __future__ import annotations

import os
import tomllib
import uuid
from collections.abc import Mapping
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TypeIs

import tomli_w

from ..cache.decoding import as_object_dict, as_sequence
from ..config.string_capacities import (
    STANDARD_STRING_CAPACITIES,
    StringCapacities,
    validate_string_capacities,
)
from ..config.types import ConfigMode
from ..types import JsonObject, JsonValue
from ..utils.casefolding import identifier_key
from .models import SattLintProjectFile
from .types import DEFAULT_PROJECT_DICT, SLPROJ_VERSION, ProjectDict

SLPROJ_SUFFIX = ".slproj"
SLPROJ_FILENAME = SLPROJ_SUFFIX
# The only text compared literally here is the ASCII ``.slproj`` suffix, where
# the language identity fold and plain case folding agree. Keeping one fold in
# the module makes the case-insensitive suffix match explicit.
_SLPROJ_FILENAME_KEY = identifier_key(SLPROJ_FILENAME)


class ProjectAmbiguousError(ValueError):
    """Two or more project files exist in the first ancestor that has any.

    Discovery never guesses between named project files. The message lists
    every candidate so the caller can pass ``--project`` with one of them.
    """

    def __init__(self, directory: Path, candidates: tuple[Path, ...]) -> None:
        self.directory = directory
        self.candidates = candidates
        listing = ", ".join(str(candidate) for candidate in candidates)
        super().__init__(
            f"Multiple {SLPROJ_SUFFIX} files found in {directory}: {listing}. Pass --project PATH to choose one."
        )


@dataclass(frozen=True, slots=True)
class ProjectDiscovery:
    """The outcome of walking upward from a directory for a project file.

    ``directory`` is the first ancestor that holds any project file, or
    ``None`` when no ancestor holds one. ``candidates`` lists every project
    file in that directory, and ``selected`` is the file discovery chose there.
    A selection is ``None`` only when there is no candidate, or when several
    named files are ambiguous.
    """

    searched_from: Path
    directory: Path | None = None
    candidates: tuple[Path, ...] = ()
    selected: Path | None = None

    @property
    def is_ambiguous(self) -> bool:
        return self.selected is None and len(self.candidates) > 1

    def selected_path(self) -> Path | None:
        """Return the selected project file, raising when the choice is ambiguous."""
        if self.is_ambiguous:
            directory = self.directory if self.directory is not None else self.searched_from
            raise ProjectAmbiguousError(directory, self.candidates)
        return self.selected


def _project_path_hint(path: Path) -> str:
    """Return a short human-readable project location for messages."""
    if path.name == SLPROJ_FILENAME:
        return f"{path.parent.name}/" if path.parent.name else str(path)
    return str(path)


def _project_candidates(directory: Path) -> tuple[Path, ...]:
    """Return the regular files in *directory* whose name ends in .slproj.

    The suffix match is case-insensitive, directories are ignored, and the
    result is sorted so an error message is stable.
    """
    try:
        entries = tuple(directory.iterdir())
    except OSError:
        return ()
    return tuple(
        sorted(
            (
                entry
                for entry in entries
                if entry.is_file() and identifier_key(entry.name).endswith(_SLPROJ_FILENAME_KEY)
            ),
            key=lambda entry: identifier_key(entry.name),
        )
    )


def _choose_candidate(candidates: tuple[Path, ...]) -> Path | None:
    """Pick the literal .slproj, else a unique named file, else nothing."""
    for candidate in candidates:
        if identifier_key(candidate.name) == _SLPROJ_FILENAME_KEY:
            return candidate
    if len(candidates) == 1:
        return candidates[0]
    return None


def discover_project_result(start: Path | None = None) -> ProjectDiscovery:
    """Walk up from *start* (default CWD) and report the first project directory.

    At each ancestor the literal ``.slproj`` wins over named files; otherwise a
    unique ``*.slproj`` file is used. The walk stops at the first ancestor that
    holds any candidate, so candidates are never merged across directories.
    """
    origin = (Path.cwd() if start is None else start).resolve()
    for ancestor in (origin, *origin.parents):
        candidates = _project_candidates(ancestor)
        if not candidates:
            continue
        return ProjectDiscovery(
            searched_from=origin,
            directory=ancestor,
            candidates=candidates,
            selected=_choose_candidate(candidates),
        )
    return ProjectDiscovery(searched_from=origin)


def discover_project(start: Path | None = None) -> Path | None:
    """Walk up from *start* (default CWD) looking for a project file.

    Returns the first matching path, or *None* if none is found. Raises
    ``ProjectAmbiguousError`` when an ancestor holds two or more project files
    and none of them is the literal ``.slproj``.
    """
    return discover_project_result(start).selected_path()


def select_project_in_directory(directory: Path) -> Path | None:
    """Apply the same candidate rule to one directory an explicit path names.

    Returns the chosen file, ``None`` when the directory holds none, and raises
    ``ProjectAmbiguousError`` when several named files compete. Discovery and
    an explicit directory therefore agree on the same directory.
    """
    candidates = _project_candidates(directory)
    return ProjectDiscovery(
        searched_from=directory,
        directory=directory,
        candidates=candidates,
        selected=_choose_candidate(candidates),
    ).selected_path()


def load_project(path: Path) -> SattLintProjectFile:
    """Load a .slproj file and return an ``SattLintProjectFile``.

    Raises ``FileNotFoundError`` if the path does not exist.
    Raises ``ValueError`` if the path is a directory or the file is malformed,
    has an unsupported version, or carries a value of the wrong type.
    """
    path = path.resolve()
    if not path.exists():
        raise FileNotFoundError(f"Project file not found: {path}")
    if path.is_dir():
        raise ValueError(f"Project path is a directory, not a .slproj file: {path}")

    with path.open("rb") as fh:
        raw = tomllib.load(fh)

    data, warnings = _validate_project_data(raw, path)
    return SattLintProjectFile(path=path, data=data, warnings=warnings)


def _type_error(key: str, expected: str, path: Path) -> ValueError:
    return ValueError(f"Invalid .slproj value for {key!r} in {_project_path_hint(path)}: expected {expected}.")


def _version_error(version: int, path: Path) -> ValueError:
    hint = _project_path_hint(path)
    return ValueError(
        f"Unsupported .slproj version {version} in {hint}; this tool reads version 1 with a warning and "
        f"writes version {SLPROJ_VERSION}."
    )


def _missing_capacities_error(path: Path) -> ValueError:
    return ValueError(
        f"Missing required [string_capacities] table in {_project_path_hint(path)}. "
        "Declare identstring, tagstring, string, linestring, and maxstring as positive integers "
        "(standard values: 15, 30, 40, 80, 140)."
    )


def _is_str_list(value: object) -> TypeIs[list[str]]:
    return as_sequence(value) and isinstance(value, list) and all(isinstance(item, str) for item in value)


def _string_list(key: str, value: object, path: Path) -> list[str]:
    if not _is_str_list(value):
        raise _type_error(key, "a list of strings", path)
    return list(value)


def _version_value(value: object, path: Path) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _type_error("slproj_version", "an integer", path)
    if value not in (1, SLPROJ_VERSION):
        raise _version_error(value, path)
    return value


def _is_config_mode(value: object) -> TypeIs[ConfigMode]:
    return value == "official" or value == "draft"


def _mode_value(value: object, path: Path) -> ConfigMode:
    if not _is_config_mode(value):
        raise ValueError(
            f"Invalid .slproj value for 'mode' in {_project_path_hint(path)}: expected 'official' or 'draft'."
        )
    return value


def _string_value(key: str, value: object, path: Path) -> str:
    if not isinstance(value, str):
        raise _type_error(key, "a string", path)
    return value


def _json_value(key: str, value: object, path: Path) -> JsonValue:
    """Decode a TOML value, rejecting what a project document cannot hold."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if as_sequence(value):
        return [_json_value(key, item, path) for item in value]
    if as_object_dict(value):
        return {str(item_key): _json_value(str(item_key), item, path) for item_key, item in value.items()}
    raise _type_error(key, "a JSON value", path)


def _json_object(value: object, path: Path) -> JsonObject:
    if not as_object_dict(value):
        raise _type_error("analysis", "a table", path)
    return {str(key): _json_value(str(key), item, path) for key, item in value.items()}


def _project_capacities(
    raw: Mapping[str, object],
    *,
    version: int,
    path: Path,
    warnings: list[str],
) -> StringCapacities:
    """The project's capacity table, with standard values filled for version 1.

    A version 2 file states the table; a version 1 file predates it and is read
    with a warning so an existing project keeps working. An explicit table in
    either version is validated strictly, so a value that conflicts with the
    required shape still refuses the file.
    """
    hint = _project_path_hint(path)
    if "string_capacities" in raw:
        capacities = validate_string_capacities(raw["string_capacities"], location=hint)
        if version == 1:
            warnings.append(
                f"Project file {hint} uses .slproj version 1. Its [string_capacities] table is used as written. "
                f"Run 'sattlint project migrate' to upgrade the file to version {SLPROJ_VERSION}."
            )
        return capacities
    if version == SLPROJ_VERSION:
        raise _missing_capacities_error(path)
    warnings.append(
        f"Project file {hint} uses .slproj version 1 and has no [string_capacities] table. "
        "Using the standard values: identstring = 15, tagstring = 30, string = 40, linestring = 80, "
        "maxstring = 140. Run 'sattlint project migrate' to write them into the file."
    )
    return STANDARD_STRING_CAPACITIES


def _relative_path_warnings(data: ProjectDict, path: Path) -> list[str]:
    """Warn when an older file still stores a path relative to the file."""
    hint = _project_path_hint(path)
    warnings: list[str] = []
    for key in ("program_dir", "ABB_lib_dir", "icf_dir"):
        value = data[key].strip()
        if value and not _is_absolute_path_text(value):
            warnings.append(
                f"{key} is relative in {hint}; it is resolved from the file directory and will be written "
                "as an absolute path on the next save."
            )
    if any(value.strip() and not _is_absolute_path_text(value) for value in data["other_lib_dirs"]):
        warnings.append(
            f"other_lib_dirs contains a relative path in {hint}; each value is resolved from the file directory "
            "and will be written as an absolute path on the next save."
        )
    return warnings


def _validate_project_data(raw: Mapping[str, object], path: Path) -> tuple[ProjectDict, tuple[str, ...]]:
    """Validate a parsed .slproj table against the project defaults.

    Missing scalar keys take their defaults, so a sparse project file stays
    valid. The ``[string_capacities]`` table is the exception: it is required,
    so it is validated from the raw file rather than seeded from the defaults.
    Unknown keys are ignored with a warning instead of being read by accident.
    """
    defaults: dict[str, object] = dict(DEFAULT_PROJECT_DICT)
    data: dict[str, object] = deepcopy(defaults)
    warnings: list[str] = []
    for key, value in raw.items():
        if key not in defaults:
            warnings.append(f"Ignoring unknown .slproj key {key!r} in {_project_path_hint(path)}.")
            continue
        data[key] = value

    version = _version_value(data["slproj_version"], path)
    capacities = _project_capacities(raw, version=version, path=path, warnings=warnings)

    project = ProjectDict(
        slproj_version=version,
        analyzed_programs_and_libraries=_string_list(
            "analyzed_programs_and_libraries", data["analyzed_programs_and_libraries"], path
        ),
        analyzers=_string_list("analyzers", data["analyzers"], path),
        string_capacities=capacities.as_dict(),
        mode=_mode_value(data["mode"], path),
        program_dir=_string_value("program_dir", data["program_dir"], path),
        ABB_lib_dir=_string_value("ABB_lib_dir", data["ABB_lib_dir"], path),
        icf_dir=_string_value("icf_dir", data["icf_dir"], path),
        other_lib_dirs=_string_list("other_lib_dirs", data["other_lib_dirs"], path),
        analysis=_json_object(data["analysis"], path),
    )
    warnings.extend(_relative_path_warnings(project, path))
    return project, tuple(warnings)


def _write_atomic(path: Path, payload: bytes) -> None:
    """Replace *path* with *payload* without ever exposing a partial file."""
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with temp_path.open("wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_path, path)
    except OSError:
        with suppress(OSError):
            temp_path.unlink()
        raise


def _is_absolute_path_text(value: str) -> bool:
    """Whether *value* is absolute under either platform's path rules."""
    text = value.strip()
    return bool(text) and (PurePosixPath(text).is_absolute() or PureWindowsPath(text).is_absolute())


def _absolute_project_path(value: str, root: Path) -> str:
    """Return *value* as an absolute path, resolving relative input from *root*."""
    text = value.strip()
    if not text:
        return ""
    if _is_absolute_path_text(text):
        return text
    return (root / Path(text)).resolve().as_posix()


def _absolutize_project_paths(data: ProjectDict, root: Path) -> ProjectDict:
    """Rewrite every project path field in absolute form before it is stored."""
    result = deepcopy(data)
    result["program_dir"] = _absolute_project_path(result["program_dir"], root)
    result["ABB_lib_dir"] = _absolute_project_path(result["ABB_lib_dir"], root)
    result["icf_dir"] = _absolute_project_path(result["icf_dir"], root)
    result["other_lib_dirs"] = [
        absolute for value in result["other_lib_dirs"] if (absolute := _absolute_project_path(value, root))
    ]
    return result


def save_project(path: Path, data: ProjectDict) -> None:
    """Write a ProjectDict to a .slproj TOML file with absolute path values."""
    path = path.resolve()
    data = _absolutize_project_paths(data, path.parent)

    serializable: dict[str, object] = {}
    for key, value in dict(data).items():
        serializable[key] = _normalize(value)

    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, tomli_w.dumps(serializable).encode("utf-8"))


@dataclass(frozen=True, slots=True)
class ProjectMigration:
    """The outcome of upgrading one project file to the current version."""

    path: Path
    changed: bool
    from_version: int
    to_version: int
    backup_path: Path | None = None


def migrate_project(path: Path, *, backup: bool = True) -> ProjectMigration:
    """Upgrade a version 1 .slproj file to the current version in place.

    The file is validated before anything is written, so a version 1 file whose
    explicit capacities conflict with the required shape is refused instead of
    upgraded, and its settings stay untouched. Unknown top-level keys are
    preserved. A current-version file is never rewritten, which makes the
    command idempotent. The upgrade copies the original bytes to ``.v1.bak``
    and replaces the file atomically.
    """
    path = path.resolve()
    if not path.exists():
        raise FileNotFoundError(f"Project file not found: {path}")
    if path.is_dir():
        raise ValueError(f"Project path is a directory, not a .slproj file: {path}")

    original = path.read_bytes()
    raw = tomllib.loads(original.decode("utf-8"))
    data, _warnings = _validate_project_data(raw, path)
    version = data["slproj_version"]
    if version == SLPROJ_VERSION:
        return ProjectMigration(path=path, changed=False, from_version=version, to_version=version)

    document: dict[str, object] = dict(raw)
    document["slproj_version"] = SLPROJ_VERSION
    document["string_capacities"] = dict(data["string_capacities"])
    document["program_dir"] = _absolute_project_path(data["program_dir"], path.parent)
    document["ABB_lib_dir"] = _absolute_project_path(data["ABB_lib_dir"], path.parent)
    document["icf_dir"] = _absolute_project_path(data["icf_dir"], path.parent)
    document["other_lib_dirs"] = [
        absolute for value in data["other_lib_dirs"] if (absolute := _absolute_project_path(value, path.parent))
    ]
    backup_path: Path | None = None
    if backup:
        backup_path = path.with_name(f"{path.name}.v1.bak")
        _write_atomic(backup_path, original)
    _write_atomic(path, tomli_w.dumps(document).encode("utf-8"))
    return ProjectMigration(
        path=path,
        changed=True,
        from_version=version,
        to_version=SLPROJ_VERSION,
        backup_path=backup_path,
    )


def _normalize(value: object) -> object:
    """Convert Path objects to strings and recursive containers."""
    if isinstance(value, Path):
        return str(value)
    if as_sequence(value):
        return [_normalize(item) for item in value]
    if as_object_dict(value):
        return {str(key): _normalize(item) for key, item in value.items()}
    return value


def init_project(
    path: Path,
    *,
    program_dir: str = "",
    ABB_lib_dir: str = "",  # noqa: N803
    icf_dir: str = "",
    other_lib_dirs: list[str] | None = None,
    mode: ConfigMode | None = None,
) -> SattLintProjectFile:
    """Scaffold a new .slproj file with defaults.

    ``mode`` overrides the documented ``official`` default; ``project init``
    passes the mode that reads the files already in the target directory.
    """
    path = path.resolve()
    if path.exists():
        raise FileExistsError(f"Project file already exists: {path}")

    data = deepcopy(DEFAULT_PROJECT_DICT)
    if mode is not None:
        data["mode"] = mode

    if program_dir:
        data["program_dir"] = program_dir
    if ABB_lib_dir:
        data["ABB_lib_dir"] = ABB_lib_dir
    if icf_dir:
        data["icf_dir"] = icf_dir
    if other_lib_dirs:
        data["other_lib_dirs"] = list(other_lib_dirs)

    data["analysis"] = deepcopy(DEFAULT_PROJECT_DICT["analysis"])

    save_project(path, data)
    return load_project(path)


__all__ = [
    "SLPROJ_FILENAME",
    "SLPROJ_SUFFIX",
    "SLPROJ_VERSION",
    "ProjectAmbiguousError",
    "ProjectDiscovery",
    "ProjectMigration",
    "discover_project",
    "discover_project_result",
    "init_project",
    "load_project",
    "migrate_project",
    "save_project",
    "select_project_in_directory",
]

"""Discover configured project targets and validate their identity.

A target is a bare unit name, not a file name. The association of a target with
a program or library is inferred from the configured root it was found under,
because the project file does not declare it. The scan is used by
``project targets`` and ``project check``; it never parses a source file.

Two files for one unit with different extensions are the two versions of that
unit, not a duplicate: ``Mixer.s`` is the draft version and ``Mixer.x`` the
official one. Only two files with the same extension shadow each other. Files
whose extension the active mode does not read are reported as ignored, so a
mode that hides every source file cannot look like an empty directory.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from ..config.types import ConfigDict, ConfigMode
from ..parser_api import (
    InventoryFile,
    LoadMode,
    ProjectLoadError,
    ProjectLookup,
    UnitIdentity,
    code_ext_candidates,
)
from ..utils.casefolding import dedupe_unit_names, unit_key
from ..utils.root_order import ordered_root_entries
from .inventory import collect_inventory_files


@dataclass(frozen=True, slots=True)
class ProjectTarget:
    """One target the configured roots can provide."""

    name: str
    kind: str
    path: Path


@dataclass(frozen=True, slots=True)
class ProjectTargetCandidate:
    """One discoverable unit, configured or not.

    ``files`` keeps every version of the unit in root order, including the
    dependency companions that are not units themselves. ``available`` says
    whether the active mode can read at least one of the unit files.
    """

    name: str
    kind: str
    path: Path
    files: tuple[Path, ...]
    available: bool


@dataclass(frozen=True, slots=True)
class ModeInference:
    """The mode ``project init`` chooses for a directory, and why."""

    mode: ConfigMode
    reason: str


@dataclass(slots=True)
class TargetScan:
    """Discovered targets plus identity problems the user must resolve.

    ``mode`` is the active load mode and ``ignored_files`` holds every regular
    source file the mode does not read, so a caller can explain an empty
    target list instead of blaming the configured names.
    """

    targets: list[ProjectTarget] = field(default_factory=list[ProjectTarget])
    warnings: list[str] = field(default_factory=list[str])
    errors: list[str] = field(default_factory=list[str])
    mode: ConfigMode = "official"
    ignored_files: list[Path] = field(default_factory=list[Path])


@dataclass(frozen=True, slots=True)
class _RootCodeFiles:
    """The source files one root holds, split by identity and active mode."""

    active: Mapping[str, list[Path]]
    ignored: tuple[Path, ...]
    invalid_names: tuple[Path, ...]


def _mode_name(cfg: ConfigDict) -> ConfigMode:
    mode = str(cfg.get("mode", "official")).strip().casefold()
    return "draft" if mode == "draft" else "official"


def _load_mode(cfg: ConfigDict) -> LoadMode:
    return LoadMode.DRAFT if _mode_name(cfg) == "draft" else LoadMode.OFFICIAL


def _candidate_code_suffixes() -> tuple[str, ...]:
    """Every extension either load mode reads, in official-then-draft order."""
    suffixes: list[str] = []
    for mode in (LoadMode.OFFICIAL, LoadMode.DRAFT):
        for extension in code_ext_candidates(mode):
            lowered = extension.lower()
            if lowered not in suffixes:
                suffixes.append(lowered)
    return tuple(suffixes)


#: Every extension a project source file can carry, whichever mode is active.
CANDIDATE_CODE_SUFFIXES = _candidate_code_suffixes()


def _ordered_roots(roots: list[tuple[Path, str]]) -> tuple[tuple[Path, str], ...]:
    """Configured roots in the parser's lookup order, with shadowed roots dropped.

    The parser keeps one library per directory name, so a later root with the
    same name contributes nothing. Discovery must not list a target the loader
    can never resolve.
    """
    return ordered_root_entries(roots)


def configured_root_entries(cfg: Mapping[str, object]) -> tuple[tuple[Path, str], ...]:
    """Every configured root in loader order, with its discovery kind.

    Discovery, validation, the preflight, and the reverse-consumer scan must
    describe the same root set. This one function owns the expansion and the
    search order so a library-only project searches ``other_lib_dirs`` and
    ``ABB_lib_dir`` exactly as a project with a ``program_dir`` would.
    """
    roots: list[tuple[Path, str]] = []
    raw_program = str(cfg.get("program_dir", "") or "").strip()
    if raw_program:
        roots.append((Path(raw_program).expanduser(), "program"))
    raw_other_dirs = cfg.get("other_lib_dirs")
    if isinstance(raw_other_dirs, (list, tuple)):
        for raw in cast(Sequence[object], raw_other_dirs):
            text = str(raw).strip()
            if text:
                roots.append((Path(text).expanduser(), "library"))
    raw_abb = str(cfg.get("ABB_lib_dir", "") or "").strip()
    if raw_abb:
        roots.append((Path(raw_abb).expanduser(), "library"))
    return _ordered_roots(roots)


def _root_inventory(cfg: ConfigDict) -> tuple[tuple[Path, str, tuple[InventoryFile, ...]], ...]:
    """Configured roots in loader order with the parser inventory files each holds."""
    entries = configured_root_entries(cfg)
    files, roots = collect_inventory_files(cfg)
    kind_by_root: dict[Path, str] = {}
    for root, kind in entries:
        try:
            kind_by_root[root.resolve()] = kind
        except (OSError, RuntimeError):
            kind_by_root[root] = kind
    grouped: dict[Path, list[InventoryFile]] = {}
    for file in files:
        grouped.setdefault(file.root, []).append(file)
    ordered: list[tuple[Path, str, tuple[InventoryFile, ...]]] = []
    resolved_entries: dict[Path, tuple[Path, str]] = {}
    for root, kind in entries:
        try:
            key = root.resolve()
        except (OSError, RuntimeError):
            key = root
        resolved_entries.setdefault(key, (root, kind))
    for root in roots:
        original = resolved_entries.get(root)
        if original is None:
            original = (root, kind_by_root.get(root, "library"))
        original_root, kind = original
        ordered.append((original_root, kind, tuple(grouped.get(root, ()))))
    return tuple(ordered)


def _scan_root_files(
    files: tuple[InventoryFile, ...],
    *,
    active_suffixes: frozenset[str],
    candidate_suffixes: frozenset[str],
) -> _RootCodeFiles:
    """Split one root's inventory files into active targets and skipped files."""
    active: dict[str, list[Path]] = {}
    ignored: list[Path] = []
    invalid_names: list[Path] = []
    for file in files:
        path = file.path
        suffix = path.suffix.lower()
        if suffix not in candidate_suffixes:
            continue
        if suffix not in active_suffixes:
            ignored.append(path)
            continue
        # The parser resolves a unit through its own name rule. A file whose
        # stem cannot be a unit name is not a target even though its extension
        # matches the active mode, so discovery must not offer it.
        if not file.unit_name_valid:
            invalid_names.append(path)
            continue
        active.setdefault(file.unit_identity.key, []).append(path)
    return _RootCodeFiles(active=active, ignored=tuple(ignored), invalid_names=tuple(invalid_names))


def _mode_switch(mode: ConfigMode) -> str:
    return "draft" if mode == "official" else "official"


def ignored_candidates_message(files: Sequence[Path], mode: ConfigMode) -> str:
    """Why the active mode skipped these files, and which mode would read them."""
    counts: dict[str, int] = {}
    for path in files:
        suffix = path.suffix.lower()
        counts[suffix] = counts.get(suffix, 0) + 1
    parts = ", ".join(f"{count} {suffix} file(s)" for suffix, count in sorted(counts.items()))
    return f"{parts} ignored because mode is {mode}; use mode = {_mode_switch(mode)}."


def ignored_invalid_name_message(files: Sequence[Path]) -> str:
    """Why matching source files were skipped: their stems are not unit names."""
    shown = ", ".join(path.name for path in files)
    return (
        f"{len(files)} source file(s) ignored because the file name is not a valid unit name: "
        f"{shown}. Rename each file to its bare unit name."
    )


def _same_suffix_warnings(stem: str, paths: Sequence[Path], root: Path) -> list[str]:
    """Warn only about files that shadow each other through the same extension."""
    by_suffix: dict[str, list[Path]] = {}
    for path in paths:
        by_suffix.setdefault(path.suffix.lower(), []).append(path)
    warnings: list[str] = []
    for suffix, same in by_suffix.items():
        if len(same) < 2:
            continue
        shown = ", ".join(path.name for path in same)
        warnings.append(
            f"Duplicate target {stem!r} in {root}: {shown}. Both files use the {suffix} extension, "
            "so one shadows the other; remove or rename one."
        )
    return warnings


def _root_description(root: Path, kind: str) -> str:
    """The root's kind, directory name, and path, for an explicit warning."""
    return f"{kind} root {root.name!r} ({root})"


def _duplicate_root_warning(
    name: str,
    winner_root: Path,
    winner_kind: str,
    winner_path: Path,
    shadowed_root: Path,
    shadowed_kind: str,
) -> str:
    """Name the root the loader uses and the root it ignores for one unit."""
    return (
        f"Target {name!r} is provided by both the {_root_description(winner_root, winner_kind)} "
        f"and the {_root_description(shadowed_root, shadowed_kind)}. "
        f"The loader uses {winner_root.name!r} ({winner_path}); roots are searched program_dir, "
        "then other_lib_dirs, then ABB_lib_dir. Remove one file or correct program_dir, "
        "ABB_lib_dir, or other_lib_dirs."
    )


def duplicate_target_warnings(names: Sequence[str]) -> list[str]:
    """Warn about each configured target that repeats an earlier name.

    Identity follows the language name rule, so a case-only repeat is a
    duplicate too. The first spelling is the one the loader keeps, so every
    warning names that spelling alongside the repeat it replaces.
    """
    non_blank = [name.strip() for name in names if name.strip()]
    kept = dedupe_unit_names(non_blank)
    if len(kept) == len(non_blank):
        return []
    kept_by_key = {unit_key(name): name for name in kept}
    seen: dict[str, int] = {}
    warnings: list[str] = []
    for name in non_blank:
        key = unit_key(name)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] == 1:
            continue
        first = kept_by_key[key]
        warnings.append(
            "Duplicate target in analyzed_programs_and_libraries: "
            f"{first!r} and {name!r} name one unit; the spelling {first!r} is kept."
        )
    return warnings


def scan_project_targets(cfg: ConfigDict) -> TargetScan:
    """List targets under the configured roots and report identity problems.

    A unit's ``.s`` and ``.x`` files are one target; a mode that cannot read
    every file reports the ignored ones instead of returning an empty list
    without explanation.
    """
    mode = _mode_name(cfg)
    active_suffixes = frozenset(extension.lower() for extension in code_ext_candidates(_load_mode(cfg)))
    candidate_suffixes = frozenset(CANDIDATE_CODE_SUFFIXES)
    scan = TargetScan(mode=mode)
    seen: dict[str, ProjectTarget] = {}
    seen_roots: dict[str, tuple[Path, str]] = {}
    ignored_by_mode: list[Path] = []
    invalid_names: list[Path] = []
    configured_targets = _configured_targets(cfg)
    scan.warnings.extend(duplicate_target_warnings(configured_targets))

    for root, kind, files in _root_inventory(cfg):
        root_files = _scan_root_files(
            files,
            active_suffixes=active_suffixes,
            candidate_suffixes=candidate_suffixes,
        )
        ignored_by_mode.extend(root_files.ignored)
        invalid_names.extend(root_files.invalid_names)
        for stem_key, paths in root_files.active.items():
            scan.warnings.extend(_same_suffix_warnings(paths[0].stem, paths, root))
            path = paths[0]
            existing = seen.get(stem_key)
            if existing is not None:
                if existing.path != path:  # pragma: no branch - ordered roots drop duplicate real paths
                    winner_root, winner_kind = seen_roots[stem_key]
                    scan.warnings.append(
                        _duplicate_root_warning(
                            path.stem,
                            winner_root,
                            winner_kind,
                            existing.path,
                            root,
                            kind,
                        )
                    )
                continue
            seen[stem_key] = ProjectTarget(name=path.stem, kind=kind, path=path)
            seen_roots[stem_key] = (root, kind)

    scan.ignored_files.extend(ignored_by_mode)
    scan.ignored_files.extend(invalid_names)
    if ignored_by_mode:
        scan.warnings.append(ignored_candidates_message(ignored_by_mode, mode))
    if invalid_names:
        scan.warnings.append(ignored_invalid_name_message(invalid_names))

    for index, raw_target in enumerate(configured_targets):
        name = str(raw_target)
        identity = UnitIdentity.of(name)
        suffix = Path(name).suffix.lower()
        if suffix in candidate_suffixes:
            scan.errors.append(
                f"analyzed_programs_and_libraries[{index}] {name!r} includes the file suffix {suffix}. "
                f"Use {Path(name).stem!r} instead."
            )
            continue
        if identity.key not in seen:
            scan.errors.append(
                f"analyzed_programs_and_libraries[{index}] {name!r} was not found under program_dir, "
                "ABB_lib_dir, or other_lib_dirs. Correct the directory or the unit name."
            )

    scan.targets = sorted(seen.values(), key=lambda target: (unit_key(target.name), str(target.path)))
    return scan


#: Dependency companions that travel with a unit but do not define one.
_PREVIEW_COMPANION_SUFFIXES: frozenset[str] = frozenset({".l", ".z"})


def scan_project_target_candidates(cfg: ConfigDict) -> tuple[ProjectTargetCandidate, ...]:
    """List every discoverable unit under the configured roots.

    Unlike :func:`scan_project_targets`, this includes units that are not in
    ``analyzed_programs_and_libraries``, so the Setup view can offer them. The
    active mode still decides availability, and a unit whose only files the
    mode ignores is returned with ``available=False`` instead of disappearing.
    """
    active_suffixes = frozenset(extension.lower() for extension in code_ext_candidates(_load_mode(cfg)))
    candidate_suffixes = frozenset(CANDIDATE_CODE_SUFFIXES)
    preview_suffixes = candidate_suffixes | _PREVIEW_COMPANION_SUFFIXES
    grouped: dict[str, tuple[str, str, list[Path], bool, str | None, str | None]] = {}
    order: list[str] = []
    for _root, kind, files in _root_inventory(cfg):
        for file in files:
            path = file.path
            suffix = path.suffix.lower()
            if suffix not in preview_suffixes:
                continue
            if not file.unit_name_valid:
                continue
            key = file.unit_identity.key
            if key not in grouped:
                grouped[key] = (path.stem, kind, [], False, None, None)
                order.append(key)
            name, first_kind, grouped_files, has_candidate, active_kind, fallback_kind = grouped[key]
            try:
                resolved = path.resolve()
            except (OSError, RuntimeError):
                resolved = path
            if resolved not in grouped_files:  # pragma: no branch - same file reached through two roots
                grouped_files.append(resolved)
            if suffix in candidate_suffixes:
                has_candidate = True
                if suffix in active_suffixes:
                    if active_kind is None:
                        active_kind = kind
                elif fallback_kind is None:
                    fallback_kind = kind
            grouped[key] = (name, first_kind, grouped_files, has_candidate, active_kind, fallback_kind)

    candidates: list[ProjectTargetCandidate] = []
    for key in order:
        name, first_kind, files, has_candidate, active_kind, fallback_kind = grouped[key]
        if not has_candidate or not files:
            continue
        file_tuple = tuple(files)
        active_files = tuple(path for path in file_tuple if path.suffix.lower() in active_suffixes)
        candidates.append(
            ProjectTargetCandidate(
                name=name,
                kind=active_kind or fallback_kind or first_kind,
                path=active_files[0] if active_files else file_tuple[0],
                files=file_tuple,
                available=bool(active_files),
            )
        )
    candidates.sort(key=lambda candidate: (unit_key(candidate.name), str(candidate.path)))
    return tuple(candidates)


def infer_project_mode(directory: Path) -> ModeInference:
    """Choose the mode that does not hide the directory's source files.

    A directory with only ``.s`` files needs draft mode, because official mode
    reads only ``.x``. A mixed directory also needs draft mode so no file is
    hidden. An empty directory keeps the documented official default.
    """
    official = frozenset(extension.lower() for extension in code_ext_candidates(LoadMode.OFFICIAL))
    draft_only = frozenset(extension.lower() for extension in code_ext_candidates(LoadMode.DRAFT)) - official
    official_text = ", ".join(sorted(official))
    draft_text = ", ".join(sorted(draft_only))
    official_count = 0
    draft_count = 0
    try:
        inventory = ProjectLookup((directory,), LoadMode.OFFICIAL, strict=False).inventory()
    except (OSError, ProjectLoadError, ValueError):
        files: tuple[InventoryFile, ...] = ()
    else:
        files = inventory.files
    for file in files:
        suffix = file.path.suffix.lower()
        if suffix in official:
            official_count += 1
        elif suffix in draft_only:
            draft_count += 1
    if official_count and not draft_count:
        return ModeInference(
            mode="official",
            reason=f"Only {official_text} source files were found, and official mode reads them.",
        )
    if draft_count and not official_count:
        return ModeInference(
            mode="draft",
            reason=f"Only {draft_text} source files were found, and official mode reads only {official_text}.",
        )
    if draft_count and official_count:
        return ModeInference(
            mode="draft",
            reason=(
                f"{draft_text} and {official_text} source files were found, and draft mode reads both "
                f"while official mode ignores the {draft_text} files."
            ),
        )
    return ModeInference(
        mode="official",
        reason=f"No {draft_text} or {official_text} source files were found, so the default official mode was kept.",
    )


def _configured_targets(cfg: Mapping[str, object]) -> tuple[str, ...]:
    raw = cfg.get("analyzed_programs_and_libraries")
    if not isinstance(raw, (list, tuple)):
        return ()
    items = cast(Sequence[object], raw)
    return tuple(str(value).strip() for value in items if str(value).strip())


__all__ = [
    "CANDIDATE_CODE_SUFFIXES",
    "ModeInference",
    "ProjectTarget",
    "ProjectTargetCandidate",
    "TargetScan",
    "configured_root_entries",
    "duplicate_target_warnings",
    "ignored_candidates_message",
    "ignored_invalid_name_message",
    "infer_project_mode",
    "scan_project_target_candidates",
    "scan_project_targets",
]

"""Shared graphics path and source-context helpers for engine syntax flows."""

from __future__ import annotations

import stat
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from lark.exceptions import UnexpectedInput

from sattlint.parser_api import BasePicture, LoadMode, UnitIdentity, source_text_for_parse
from sattlint.parser_api import parse_source_text as parser_core_parse_source_text

from ..config.string_capacities import StringCapacities
from ..models.project_graph import ProjectGraph
from ..validation.policy import validate_basepicture_strict
from ..validation.shared import ValidationNotice
from .picture_display_paths import (
    PictureDisplayOccurrence,
    PictureDisplayPathDiagnostic,
    diagnose_picture_display_paths,
    format_picture_display_path_diagnostic,
)

if TYPE_CHECKING:
    from ..core.syntax import CodeMode


def _parser_load_mode(mode: object | None) -> LoadMode:
    """Map a SattLint code mode value onto the parser's load mode.

    The code mode arrives as ``CodeMode``, its raw text, or nothing at all. An
    unknown value keeps the draft family, which is the permissive default the
    shell always used before the parser owned companion pairing.
    """
    if isinstance(mode, str):
        normalized = mode.strip().casefold()
    else:
        normalized = str(getattr(mode, "value", "") or "").strip().casefold()
    if normalized == "official":
        return LoadMode.OFFICIAL
    return LoadMode.DRAFT


#: Companion extensions one lookup index tracks, across both artifact families.
_INDEXED_COMPANION_EXTENSIONS = frozenset({".g", ".y", ".p", ".q", ".l", ".z"})
_GRAPHICS_COMPANION_EXTENSIONS = frozenset({".g", ".y"})
_DISTRIBUTION_COMPANION_EXTENSIONS = frozenset({".p", ".q"})


def _companion_is_file(path: Path, base: Path) -> bool:
    """Whether *path* is a regular file that resolves inside *base*."""
    try:
        status = path.stat()
    except OSError:
        return False
    if not stat.S_ISREG(status.st_mode):
        return False
    try:
        return path.resolve().is_relative_to(base.resolve())
    except (OSError, RuntimeError):
        return False


def _body_mode(code_suffix: str, mode: LoadMode) -> LoadMode:
    """The artifact family a body suffix selects, falling back to the requested mode."""
    lowered = code_suffix.lower()
    if lowered == ".x":
        return LoadMode.OFFICIAL
    if lowered == ".s":
        return LoadMode.DRAFT
    return mode


class CompanionLookup:
    """Per-load companion resolution that scans each directory at most once.

    Exact-spelling companions resolve with one stat. A case-variant companion
    falls back to one cached, language-name-folded directory scan shared by the
    graphics and distribution roles, matching the parser's selection rules and
    collision winner without rescanning the directory for every source path.
    """

    def __init__(self) -> None:
        self._entries: dict[Path, dict[tuple[str, str], tuple[Path, ...]]] = {}

    def _scan(self, base: Path) -> dict[tuple[str, str], tuple[Path, ...]]:
        cached = self._entries.get(base)
        if cached is not None:
            return cached
        entries: dict[tuple[str, str], tuple[Path, ...]] = {}
        try:
            candidates = sorted(base.iterdir(), key=lambda entry: entry.name)
        except OSError:
            candidates = []
        for entry in candidates:
            extension = entry.suffix.lower()
            if extension not in _INDEXED_COMPANION_EXTENSIONS:
                continue
            if not _companion_is_file(entry, base):
                continue
            key = (UnitIdentity.of(entry.stem).key, extension)
            entries[key] = (*entries.get(key, ()), entry)
        self._entries[base] = entries
        return entries

    def find(self, code_path: Path, extensions: Sequence[str]) -> Path | None:
        """The first companion beside ``code_path`` whose extension is requested."""
        wanted = tuple(extension.lower() for extension in extensions)
        base = code_path.parent
        folded = UnitIdentity.of(code_path.stem).key
        for extension in wanted:
            exact = code_path.with_suffix(extension)
            if _companion_is_file(exact, base):
                return exact
        entries = self._entries.get(base)
        if entries is None:
            entries = self._scan(base)
        for extension in wanted:
            paths = entries.get((folded, extension))
            if paths:
                return paths[0]
        return None

    def resolve_graphics(self, source_path: Path, *, mode: LoadMode) -> Path | None:
        """Resolve the graphics companion for one code body."""
        if source_path.suffix.lower() in _GRAPHICS_COMPANION_EXTENSIONS:
            return source_path
        body_mode = _body_mode(source_path.suffix, mode)
        extension = ".y" if body_mode is LoadMode.OFFICIAL else ".g"
        return self.find(source_path, (extension,))

    def resolve_distribution(self, source_path: Path, *, mode: LoadMode) -> Path | None:
        """Resolve the distribution companion for one code body."""
        if source_path.suffix.lower() in _DISTRIBUTION_COMPANION_EXTENSIONS:
            return source_path
        body_mode = _body_mode(source_path.suffix, mode)
        extension = ".q" if body_mode is LoadMode.OFFICIAL else ".p"
        return self.find(source_path, (extension,))


def resolve_graphics_companion_path(
    source_path: Path,
    *,
    mode: CodeMode | LoadMode | str | None = None,
    lookup: CompanionLookup | None = None,
) -> Path | None:
    """Resolve the graphics companion belonging beside ``source_path``.

    The parser owns companion pairing: an official ``.x`` body pairs only with
    ``.y`` and a draft ``.s`` body only with ``.g``, a companion never crosses
    families, stems match ignoring case, and the companion always sits in the
    source file's own directory. A ``.g`` or ``.y`` input resolves to itself.
    """
    return (lookup if lookup is not None else CompanionLookup()).resolve_graphics(
        Path(source_path), mode=_parser_load_mode(mode)
    )


def resolve_distribution_companion_path(
    source_path: Path,
    *,
    mode: CodeMode | LoadMode | str | None = None,
    lookup: CompanionLookup | None = None,
) -> Path | None:
    """Resolve the distribution companion belonging beside ``source_path``."""
    return (lookup if lookup is not None else CompanionLookup()).resolve_distribution(
        Path(source_path), mode=_parser_load_mode(mode)
    )


def picture_display_path_diagnostics(
    base_picture: BasePicture,
    occurrences: tuple[PictureDisplayOccurrence, ...],
    *,
    capacities: StringCapacities,
    graph: ProjectGraph | None = None,
    status_callback: Callable[[str], None] | None = None,
) -> tuple[PictureDisplayPathDiagnostic, ...]:
    """Diagnose PictureDisplay paths once for both the notices and the analyzer."""
    return diagnose_picture_display_paths(
        base_picture,
        occurrences,
        capacities=capacities,
        graph=graph,
        progress_callback=status_callback,
    )


def picture_display_path_notices(
    diagnostics: tuple[PictureDisplayPathDiagnostic, ...],
) -> tuple[ValidationNotice, ...]:
    return tuple(
        ValidationNotice(
            message=format_picture_display_path_diagnostic(diagnostic),
            line=diagnostic.path_row.span.line,
            column=diagnostic.path_row.span.column,
            length=len(diagnostic.path_row.raw_text),
        )
        for diagnostic in diagnostics
    )


def picture_display_path_warnings(
    base_picture: BasePicture,
    occurrences: tuple[PictureDisplayOccurrence, ...],
    *,
    capacities: StringCapacities,
    graph: ProjectGraph | None = None,
    status_callback: Callable[[str], None] | None = None,
) -> tuple[ValidationNotice, ...]:
    return picture_display_path_notices(
        picture_display_path_diagnostics(
            base_picture,
            occurrences,
            capacities=capacities,
            graph=graph,
            status_callback=status_callback,
        )
    )


_SOURCE_SUFFIX_BY_GRAPHICS_SUFFIX = {".g": ".s", ".y": ".x"}


def graphics_source_context_path(graphics_path: Path) -> Path | None:
    """The code body that pairs with a graphics artifact.

    A ``.g`` picture pairs only with a draft ``.s`` body and a ``.y`` picture
    only with an official ``.x`` body; a body from the other family describes a
    different artifact and must not be read in its place.
    """
    source_suffix = _SOURCE_SUFFIX_BY_GRAPHICS_SUFFIX.get(graphics_path.suffix.lower())
    if source_suffix is None:
        return None
    candidate = graphics_path.with_suffix(source_suffix)
    if candidate.is_file():
        return candidate
    return None


def load_picture_display_source_context(source_path: Path) -> BasePicture | None:
    try:
        source_text = source_text_for_parse(source_path)
        basepic = parser_core_parse_source_text(source_text)
        validate_basepicture_strict(basepic)
        return basepic
    except (OSError, SyntaxError, UnexpectedInput, ValueError, RuntimeError):
        return None

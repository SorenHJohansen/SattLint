"""Declaration revision facts attached to Change Review definitions and snapshots.

The parser derives datecode-bearing declaration revisions from proven source
text. This module keeps those facts in one lookup index so the review diff can
match declarations by their parser identity and skip only comparisons the
parser reports as unchanged. Missing or unproven facts are left out, which
keeps the semantic path authoritative for them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..parser_api import (
    DeclarationRevision,
    SattLineProject,
    SourceSpan,
    StaleProjectError,
    project_declaration_revisions,
)
from ..utils.casefolding import identifier_key

type _SourceBucketKey = tuple[str, str | None]
type _RangedRevision = tuple[DeclarationRevision, SourceSpan]


def _source_bucket_key(file_name: str | None, library: str | None) -> _SourceBucketKey:
    return (
        identifier_key(Path(file_name).name) if file_name else "",
        identifier_key(library) if library is not None else None,
    )


@dataclass(frozen=True, slots=True)
class DeclarationRevisionIndex:
    """Source-indexed parser declaration revisions for one loaded version."""

    revisions: tuple[DeclarationRevision, ...] = ()
    _by_source: Mapping[_SourceBucketKey, tuple[_RangedRevision, ...]] = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        grouped: dict[_SourceBucketKey, list[_RangedRevision]] = {}
        for revision in self.revisions:
            full_range = revision.full_range
            if full_range is None:
                continue
            grouped.setdefault(_source_bucket_key(revision.file_name, revision.library_spelling), []).append(
                (revision, full_range)
            )
        object.__setattr__(
            self,
            "_by_source",
            {key: tuple(items) for key, items in grouped.items()},
        )

    @classmethod
    def from_project(cls, project: SattLineProject) -> DeclarationRevisionIndex:
        revisions: list[DeclarationRevision] = []
        for program in project.programs().values():
            try:
                inventory = project_declaration_revisions(project, program)
            except StaleProjectError:
                continue
            revisions.extend(inventory.revisions)
        return cls(revisions=tuple(revisions))

    def owning_revision(
        self,
        *,
        source_file: str | None,
        source_library: str | None,
        span: SourceSpan | None,
    ) -> DeclarationRevision | None:
        """Return the innermost declaration revision containing *span*."""
        if span is None:
            return None
        bucket = self._by_source.get(_source_bucket_key(source_file, source_library))
        if not bucket:
            return None
        best: DeclarationRevision | None = None
        best_size: int | None = None
        for revision, full_range in bucket:
            if full_range.start <= span.start and span.end <= full_range.end:
                size = full_range.end - full_range.start
                if best_size is None or size < best_size:
                    best = revision
                    best_size = size
        return best


__all__ = ["DeclarationRevisionIndex"]

"""SattLint's analysis state for one loaded parser project.

The parser's ``SattLineProject`` and its ``ProjectIndex`` are the loaded model:
programs, ASTs, definitions, dependencies, source provenance, and queries all
come from the parser. This module keeps only the state SattLint owns beside
that project: graphics correlations, validation policy outcomes, load
measurements, cache provenance, and report-cache metadata. Derived views such
as source files or dependency maps are computed by
:class:`~sattlint.models.project_view.ProjectView` rather than stored here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..parser_api import BasePicture, SattLineProject
from .cache_provenance import CacheProvenance
from .load_diagnostics import LoadDiagnostics
from .load_timings import LoadTimings
from .measurements import CounterSnapshot, StageTimings
from .project_view import ProjectView

if TYPE_CHECKING:
    from ..graphics.picture_display_paths import PictureDisplayOccurrence, PictureDisplayPathDiagnostic
    from ..graphics.picture_display_runtime import CompositeRecordOccurrence
    from ..graphics.validation import GraphicsCompositeRecord, PictureDisplayRecord
    from ..parser_api import GraphicsBinding, GraphicsMessage


@dataclass(frozen=True)
class GraphicsAttachments:
    """SattLint's graphics view of one program, kept off the parser's AST.

    The parser owns the companion scan; this value carries the correlated
    record shapes the analyzers read. It is keyed by program name on
    :attr:`ProjectGraph.graphics_attachments`.
    """

    file_name: str | None = None
    bindings: tuple[GraphicsBinding, ...] = ()
    messages: tuple[GraphicsMessage, ...] = ()
    composite_records: tuple[GraphicsCompositeRecord, ...] = ()
    composite_occurrences: tuple[CompositeRecordOccurrence, ...] = ()
    picture_display_records: tuple[PictureDisplayRecord, ...] = ()
    picture_display_occurrences: tuple[PictureDisplayOccurrence, ...] = ()
    #: Path diagnostics computed while the companion was attached. Reading them
    #: back keeps the analyzer from diagnosing the same occurrences twice.
    picture_display_diagnostics: tuple[PictureDisplayPathDiagnostic, ...] = ()
    picture_display_diagnostics_computed: bool = False


EMPTY_GRAPHICS_ATTACHMENTS = GraphicsAttachments()


def _graphics_attachments_factory() -> dict[str, GraphicsAttachments]:
    return {}


def _excluded_units_factory() -> frozenset[str]:
    return frozenset()


@dataclass(frozen=True)
class ProjectFailure:
    name: str
    message: str
    detail: str | None = None
    line: int | None = None
    column: int | None = None
    length: int | None = None


@dataclass
class ProjectGraph:
    """The parser project plus the analysis state SattLint owns for one load."""

    #: The loaded parser project. It is the primary model; every parser-owned
    #: fact is read from it or its index.
    project: SattLineProject = field(default_factory=SattLineProject)
    #: What the load could not fully process, and what it accepted anyway.
    diagnostics: LoadDiagnostics = field(default_factory=LoadDiagnostics)
    #: How long this load took, per stage and per program.
    timings: LoadTimings = field(default_factory=LoadTimings)
    #: Files, scans, and parser cache work measured during this load.
    counters: CounterSnapshot = field(default_factory=CounterSnapshot)
    #: Pipeline stages timed during this load.
    stage_timings: StageTimings = field(default_factory=StageTimings)
    #: Which cache produced this load, and the files that key it.
    cache_provenance: CacheProvenance = field(default_factory=CacheProvenance)
    #: Program name -> SattLint's graphics view of that program.
    graphics_attachments: dict[str, GraphicsAttachments] = field(default_factory=_graphics_attachments_factory)
    #: Units the loader is still processing, hidden from the load-time view
    #: until accepted or recorded as failed.
    _view_excluded_units: frozenset[str] = field(default_factory=_excluded_units_factory, repr=False, compare=False)

    @property
    def view(self) -> ProjectView:
        """Derived views over the parser project, excluding rejected units."""
        return ProjectView(
            self.project,
            excluded_units=frozenset(self.diagnostics.failures) | self._view_excluded_units,
        )

    def program_for(self, name: str) -> BasePicture | None:
        """The accepted program picture addressed by ``name``, or ``None``."""
        return self.view.program_for(name)

    def program_name_for(self, bp: BasePicture) -> str:
        """The loader unit name that owns ``bp``."""
        return self.view.program_name_for(bp)

    def graphics_attachments_for(self, bp: BasePicture) -> GraphicsAttachments:
        """The graphics view attached to ``bp``, or an empty value when none was attached."""
        return self.graphics_attachments.get(self.program_name_for(bp), EMPTY_GRAPHICS_ATTACHMENTS)


__all__ = [
    "EMPTY_GRAPHICS_ATTACHMENTS",
    "GraphicsAttachments",
    "ProjectFailure",
    "ProjectGraph",
]

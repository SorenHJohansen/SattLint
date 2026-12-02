"""Per-target shared analysis artifacts for one analyzer batch."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from sattlint.parser_api import ModuleTypeDef, Variable

from ...resolution import TypeGraph

if TYPE_CHECKING:
    from ..variables._variables_contracts import TypedefUsageKey


@dataclass(slots=True)
class AnalysisPerformanceCounters:
    shared_artifact_holders_created: int = 0
    variable_foundation_builds: int = 0
    variable_root_traversals: int = 0
    local_env_builds: int = 0


@dataclass(frozen=True, slots=True)
class VariableAnalysisArtifacts:
    type_graph: TypeGraph
    typedef_index: dict[str, tuple[ModuleTypeDef, ...]]
    dependency_library_display_names: dict[str, str]
    root_env: dict[str, Variable]
    any_var_index: dict[str, tuple[Variable, ...]]


@runtime_checkable
class PublishedVariableAnalyzer(Protocol):
    """The usage facts a fully-run variable analyzer publishes to its peers.

    Analyzers that run after the ``variables`` analyzer read these tables
    instead of re-walking the instance tree. The protocol lives here so the
    framework never has to import ``variables`` at runtime; consumers narrow the
    holder's ``object``-typed slot through :func:`published_variable_analyzer`.
    """

    param_reads_by_typedef: dict[TypedefUsageKey, set[str]]
    param_writes_by_typedef: dict[TypedefUsageKey, set[str]]


def published_variable_analyzer(value: object) -> PublishedVariableAnalyzer | None:
    """The published variable analyzer, or ``None`` when nothing usable was published."""
    if isinstance(value, PublishedVariableAnalyzer):
        return value
    return None


@runtime_checkable
class FieldUsageOnlyAnalyzer(Protocol):
    """A published variable analyzer that ran in reduced field-usage mode.

    That mode skips the access graph, per-access locations, and effect-flow
    bookkeeping, so a later analyzer may only reuse its field evidence and must
    run the full walk itself. An analyzer without this flag is a full run.
    """

    field_usage_only: bool


@dataclass(slots=True)
class AnalysisSharedArtifacts:
    variable_analysis: VariableAnalysisArtifacts | None = None
    local_variable_envs: dict[int, dict[str, Variable]] = field(default_factory=lambda: {})
    counters: AnalysisPerformanceCounters = field(default_factory=AnalysisPerformanceCounters)
    # The canonical, fully-run VariablesAnalyzer for the current target (populated by the
    # `variables` analyzer). Consumers such as sfc read its collected state
    # (`usage_tracker`, `_alias_links`, `access_graph`, ...) instead of re-running the instance
    # traversal. Held as ``object`` because the framework must not depend on ``variables``;
    # consumers narrow it with `published_variable_analyzer`.
    variable_analyzer: object = None

    def ensure_foundation(self, build_fn: Callable[[], VariableAnalysisArtifacts]) -> VariableAnalysisArtifacts:
        """Lazily materialize the analysis foundation (type graph + indices + symbol skeleton).

        Mirrors `AnalysisContext.ensure_*`: only computes when an analyzer actually asks, then
        memoizes on this holder. The foundation is scoped to one run and one parse: it holds
        ``Variable`` and ``ModuleTypeDef`` instances, so it is never restored from or persisted to
        disk. A consumer must treat it as read-only shared state (never mutate it).
        """
        if self.variable_analysis is None:
            self.variable_analysis = build_fn()
            self.counters.variable_foundation_builds += 1
        return self.variable_analysis


__all__ = [
    "AnalysisPerformanceCounters",
    "AnalysisSharedArtifacts",
    "FieldUsageOnlyAnalyzer",
    "PublishedVariableAnalyzer",
    "VariableAnalysisArtifacts",
    "published_variable_analyzer",
]

"""Per-target shared analysis artifacts for one analyzer batch."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, cast, runtime_checkable

from sattlint.parser_api import BasePicture, ModuleCode, RecordGraph, Variable

from ..shared.module_code_walk import (
    ModuleCodeEntry,
    build_modulecode_index,
    iter_modulecode_entries,
    iter_modulecodes,
)
from ..shared.target_origin import TargetOriginFilter

if TYPE_CHECKING:
    from ..variables._variables_contracts import TypedefUsageKey


@dataclass(slots=True)
class AnalysisPerformanceCounters:
    shared_artifact_holders_created: int = 0
    variable_foundation_builds: int = 0
    variable_root_traversals: int = 0
    local_env_builds: int = 0
    modulecode_index_builds: int = 0


def iter_modulecodes_shared(
    base_picture: BasePicture,
    *,
    shared_artifacts: AnalysisSharedArtifacts | None,
    moduletype_filter: TargetOriginFilter | None = None,
) -> Iterator[tuple[list[str], ModuleCode | None]]:
    """Yield module code pairs, reusing the per-target index when artifacts are available.

    Without shared artifacts this is the uncached ``iter_modulecodes`` walk.
    """

    if shared_artifacts is None:
        yield from iter_modulecodes(base_picture, moduletype_filter=moduletype_filter)
        return

    for entry in iter_modulecode_entries(
        shared_artifacts.ensure_modulecode_index(base_picture),
        moduletype_filter=moduletype_filter,
    ):
        yield list(entry.module_path), entry.modulecode


@dataclass(frozen=True, slots=True)
class VariableAnalysisArtifacts:
    record_graph: RecordGraph
    dependency_library_display_names: dict[str, str]
    root_env: dict[str, Variable]
    any_var_index: dict[str, tuple[Variable, ...]]

    @property
    def type_graph(self) -> RecordGraph:
        """Compatibility name for the parser record graph."""
        return self.record_graph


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


class SharedArtifactKey[T_co]:
    """A named slot for one target's shared analysis artifact.

    Create one module-level key per artifact and pass the same key from every
    analyzer that consumes it. The value lives on the target's
    :class:`AnalysisSharedArtifacts` holder, so it is built once per target,
    shared by built-in and plugin analyzers alike, and never persisted. Keys
    are compared by identity, not by name, so two analyzers that happen to pick
    the same display name never share or overwrite each other's artifact.
    """

    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        normalized = name.strip()
        if not normalized:
            raise ValueError("Shared artifact key name must be non-empty.")
        self.name = normalized


@dataclass(slots=True)
class AnalysisSharedArtifacts:
    variable_analysis: VariableAnalysisArtifacts | None = None
    modulecode_index: tuple[ModuleCodeEntry, ...] | None = None
    local_variable_envs: dict[int, dict[str, Variable]] = field(default_factory=lambda: {})
    counters: AnalysisPerformanceCounters = field(default_factory=AnalysisPerformanceCounters)
    # The canonical, fully-run VariablesAnalyzer for the current target (populated by the
    # `variables` analyzer). Consumers such as sfc read its collected state
    # (`usage_tracker`, `_alias_links`, `access_graph`, ...) instead of re-running the instance
    # traversal. Held as ``object`` because the framework must not depend on ``variables``;
    # consumers narrow it with `published_variable_analyzer`.
    variable_analyzer: object = None
    # Named artifacts contributed by analyzers, keyed by SharedArtifactKey
    # identity. One holder exists per target, so this is the shared memo store
    # for analyzer-specific derived data.
    artifacts: dict[SharedArtifactKey[object], object] = field(default_factory=lambda: {})

    def ensure_artifact[T](self, key: SharedArtifactKey[T], build_fn: Callable[[], T]) -> T:
        """Return the memoized artifact for *key*, building it once per target.

        The value is treated as read-only shared state. Build errors propagate
        to the caller and nothing is stored for the key.
        """
        if key in self.artifacts:
            return cast(T, self.artifacts[key])
        value = build_fn()
        self.artifacts[key] = value
        return value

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

    def ensure_modulecode_index(self, base_picture: BasePicture) -> tuple[ModuleCodeEntry, ...]:
        """Lazily materialize the module-code index for this target and memoize it.

        The index is a tuple of immutable entries, so it is shared read-only by
        every pass that walks module code. It holds parser ``ModuleCode`` and
        ``ModuleTypeDef`` instances, so it is scoped to one parse and never
        persisted.
        """
        if self.modulecode_index is None:
            self.modulecode_index = build_modulecode_index(base_picture)
            self.counters.modulecode_index_builds += 1
        return self.modulecode_index


__all__ = [
    "AnalysisPerformanceCounters",
    "AnalysisSharedArtifacts",
    "FieldUsageOnlyAnalyzer",
    "ModuleCodeEntry",
    "PublishedVariableAnalyzer",
    "SharedArtifactKey",
    "VariableAnalysisArtifacts",
    "iter_modulecodes_shared",
    "published_variable_analyzer",
]

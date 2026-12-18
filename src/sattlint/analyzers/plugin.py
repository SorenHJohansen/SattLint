"""Public analyzer plugin API and registry.

Analyzer plugins are ordinary installed Python distributions that expose a
``sattlint.analyzers`` entry point. The entry point names a callable that
registers one or more analyzers with :func:`register_analyzer`. SattLint
discovers installed entry points through the analyzer registry, so plugin
analyzers take part in the same catalogue, selection, execution loop, report
cache, finding model, and shared analysis artifacts as built-in analyzers.

In-process registration with :func:`register_analyzer` remains available for
tests and embedding. That path must run before the analyzer catalogue is first
built; entry-point plugins are discovered automatically when the catalogue is
needed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from importlib.metadata import EntryPoint, entry_points

from ..config.analysis import plugin_settings as _config_plugin_settings
from ..findings.kinds import (
    FindingKindMetadata,
    clear_registered_finding_kinds,
    register_finding_kinds,
)
from ..models.severity import SEVERITIES, Severity
from ..parser_api import ModuleCode
from ._registry_spec_templates import default_spec_templates
from .framework import (
    AnalysisContext,
    AnalysisSharedArtifacts,
    Analyzer,
    AnalyzerCategory,
    AnalyzerScope,
    AnalyzerSpec,
    Issue,
    PublishedVariableAnalyzer,
    Report,
    ReportIssue,
    SharedArtifactKey,
    SimpleReport,
    VariableAnalysisArtifacts,
    iter_modulecodes_shared,
    published_variable_analyzer,
)
from .shared.target_origin import TargetOriginFilter

ANALYZER_ENTRY_POINT_GROUP = "sattlint.analyzers"

_PLUGIN_ANALYZER_CATEGORIES: frozenset[str] = frozenset({"correctness", "heuristic", "style"})
_PLUGIN_ANALYZER_SCOPES: frozenset[str] = frozenset({"per-target", "per-run"})


class AnalyzerPluginError(RuntimeError):
    """An installed analyzer plugin entry point failed to load or register."""


_plugin_analyzers: dict[str, AnalyzerSpec] = {}
_plugin_generation = 0
_entry_points_loaded = False
_entry_point_load_error: AnalyzerPluginError | None = None
_BUILTIN_ANALYZER_KEYS = frozenset(template.key.casefold() for template in default_spec_templates())


def get_plugin_registry_generation() -> int:
    """Return a counter that changes on every plugin registration change.

    The analyzer catalogue is expensive to build, so it is cached. Keying the
    cache by this counter keeps the catalogue in step with the plugin registry
    regardless of whether a plugin registers before or after the first build.
    """
    return _plugin_generation


def _bump_plugin_registry_generation() -> None:
    global _plugin_generation
    _plugin_generation += 1


def register_analyzer(
    *,
    key: str,
    version: str,
    contributes: str | None = None,
    name: str | None = None,
    description: str = "",
    enabled: bool = True,
    default_severity: Severity = "warning",
    kinds: tuple[str, ...] = (),
    kind_metadata: Mapping[str, FindingKindMetadata] | None = None,
    category: AnalyzerCategory = "correctness",
    scope: AnalyzerScope = "per-target",
) -> Callable[[Analyzer], Analyzer]:
    """Register a ``run(context) -> Report`` function as a new analyzer.

    Args:
        key: Unique analyzer key (matched case-insensitively).
        version: Required report-cache version marker. Bump it whenever the
            analyzer's findings change so stored reports are not replayed.
        contributes: Optional human/discoverability label for the shared artifact this analyzer
            writes (e.g. ``"my-analyzer-artifacts"``).
        name: Display name (defaults to ``key``).
        description: One-line description for registry/tooling output.
        enabled: Whether the analyzer is active by default.
        default_severity: Severity a finding falls back to when its kind has no metadata.
        kinds: The finding kind keys this analyzer can emit.
        kind_metadata: Optional curated severity and label per emitted kind. Every key must be
            listed in *kinds*, and a kind or label cannot collide with a built-in kind or another
            plugin kind.
        category: Analyzer category metadata.
        scope: Whether the analyzer runs per target or once per run.

    Returns:
        The decorator that registers the given runnable and returns it unchanged.
    """
    canonical_key = key.casefold()
    if canonical_key in _BUILTIN_ANALYZER_KEYS:
        raise ValueError(f"Analyzer key {key!r} is reserved by a built-in analyzer.")
    normalized_version = version.strip()
    if not normalized_version:
        raise ValueError(f"Analyzer {key!r} must declare a non-empty version.")
    if category not in _PLUGIN_ANALYZER_CATEGORIES:
        raise ValueError(
            f"Analyzer {key!r} has unsupported category {category!r}. "
            f"Expected one of: {', '.join(sorted(_PLUGIN_ANALYZER_CATEGORIES))}."
        )
    if scope not in _PLUGIN_ANALYZER_SCOPES:
        raise ValueError(
            f"Analyzer {key!r} has unsupported scope {scope!r}. "
            f"Expected one of: {', '.join(sorted(_PLUGIN_ANALYZER_SCOPES))}."
        )
    if default_severity not in SEVERITIES:
        raise ValueError(f"Analyzer {key!r} has invalid default severity {default_severity!r}.")
    declared_kinds = tuple(kinds)
    if any(not kind.strip() for kind in declared_kinds):
        raise ValueError(f"Analyzer {key!r} declares an empty finding kind.")
    metadata = {} if kind_metadata is None else dict(kind_metadata)
    undeclared = sorted(set(metadata) - set(declared_kinds))
    if undeclared:
        raise ValueError(f"Analyzer {key!r} declares metadata for undeclared kind(s): {', '.join(undeclared)}.")

    def decorator(run: Analyzer) -> Analyzer:
        existing = _plugin_analyzers.get(canonical_key)
        if existing is not None:
            raise ValueError(f"Analyzer key {key!r} is already registered by {existing.name!r}.")
        register_finding_kinds(metadata)
        spec = AnalyzerSpec(
            key=key,
            name=name or key,
            description=description,
            run=run,
            version=normalized_version,
            category=category,
            enabled=enabled,
            contributes=contributes,
            default_severity=default_severity,
            kinds=declared_kinds,
            scope=scope,
        )
        _plugin_analyzers[canonical_key] = spec
        _bump_plugin_registry_generation()
        return run

    return decorator


def _analyzer_entry_points() -> tuple[EntryPoint, ...]:
    try:
        discovered = entry_points(group=ANALYZER_ENTRY_POINT_GROUP)
    except Exception as exc:
        raise AnalyzerPluginError(f"Could not read analyzer plugin entry points: {type(exc).__name__}: {exc}") from exc
    return tuple(sorted(discovered, key=lambda item: (item.name, item.value)))


def _load_entry_point_plugin(entry_point: EntryPoint) -> None:
    try:
        target = entry_point.load()
    except Exception as exc:
        raise AnalyzerPluginError(
            f"Analyzer plugin entry point {entry_point.name!r} ({entry_point.value}) could not be loaded: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    if not callable(target):
        raise AnalyzerPluginError(
            f"Analyzer plugin entry point {entry_point.name!r} ({entry_point.value}) must point to a callable "
            "that registers analyzers."
        )
    try:
        target()
    except Exception as exc:
        raise AnalyzerPluginError(
            f"Analyzer plugin entry point {entry_point.name!r} ({entry_point.value}) failed to register analyzers: "
            f"{type(exc).__name__}: {exc}"
        ) from exc


def _ensure_entry_point_plugins_loaded() -> None:
    global _entry_points_loaded, _entry_point_load_error
    if _entry_points_loaded:
        if _entry_point_load_error is not None:
            raise _entry_point_load_error
        return
    _entry_points_loaded = True
    try:
        for entry_point in _analyzer_entry_points():
            _load_entry_point_plugin(entry_point)
    except AnalyzerPluginError as exc:
        _entry_point_load_error = exc
        raise


def get_registered_plugin_analyzers() -> tuple[AnalyzerSpec, ...]:
    """Return the plugin analyzers registered in this process.

    Installed ``sattlint.analyzers`` entry points are loaded once, in entry
    point name order, before the registered plugins are returned. Registration
    is merged into the default analyzer set by the registry. Entries are sorted
    by canonical key so analyzer order never depends on import or discovery
    order.
    """
    _ensure_entry_point_plugins_loaded()
    return tuple(_plugin_analyzers[key] for key in sorted(_plugin_analyzers))


def clear_registered_plugin_analyzers() -> None:
    """Reset the plugin registry and discovery state (used by tests)."""
    global _entry_points_loaded, _entry_point_load_error
    _plugin_analyzers.clear()
    _entry_points_loaded = False
    _entry_point_load_error = None
    clear_registered_finding_kinds()
    _bump_plugin_registry_generation()


def shared_artifact[T](
    context: AnalysisContext,
    key: SharedArtifactKey[T],
    build_fn: Callable[[], T],
) -> T:
    """Return a named artifact shared across a target's analyzers.

    The value is memoized on the target's ``AnalysisSharedArtifacts`` holder, so
    built-in and plugin analyzers asking for the same key build it once. When a
    caller provides no shared holder, the value is built without memoization.
    """
    shared = context.shared_artifacts
    if shared is None:
        return build_fn()
    return shared.ensure_artifact(key, build_fn)


def shared_variable_analysis(context: AnalysisContext) -> VariableAnalysisArtifacts:
    """Return the shared variable-analysis foundation for this target.

    This is the same memoized foundation the built-in ``variables`` analyzer
    uses: prebuilt type graph, datatype index, root environment, and
    any-variable index. It is built once per target and reused by every
    analyzer, built-in or plugin, that asks for it.
    """
    from .variables import build_variable_analysis_artifacts  # noqa: PLC0415 - keep plugin import light

    shared = context.shared_artifacts
    if shared is None:
        return build_variable_analysis_artifacts(context.base_picture)
    return shared.ensure_foundation(lambda: build_variable_analysis_artifacts(context.base_picture))


def shared_published_variable_analyzer(context: AnalysisContext) -> PublishedVariableAnalyzer | None:
    """Return the fully-run variable analyzer a target has published, if any.

    A plugin can read the same parameter-usage facts that derived built-in
    analyzers reuse instead of walking the instance tree again.
    """
    shared = context.shared_artifacts
    return published_variable_analyzer(None if shared is None else shared.variable_analyzer)


def iter_shared_modulecodes(
    context: AnalysisContext,
    *,
    moduletype_filter: TargetOriginFilter | None = None,
) -> Iterator[tuple[list[str], ModuleCode | None]]:
    """Yield module code pairs through the target's shared module-code index."""
    yield from iter_modulecodes_shared(
        context.base_picture,
        shared_artifacts=context.shared_artifacts,
        moduletype_filter=moduletype_filter,
    )


def plugin_settings(context: AnalysisContext, namespace: str) -> dict[str, object]:
    """Return the ``[analysis.plugin_settings.<namespace>]`` table for a plugin."""
    return _config_plugin_settings(context.config, namespace)


__all__ = [
    "ANALYZER_ENTRY_POINT_GROUP",
    "AnalysisContext",
    "AnalysisSharedArtifacts",
    "Analyzer",
    "AnalyzerCategory",
    "AnalyzerPluginError",
    "AnalyzerScope",
    "AnalyzerSpec",
    "FindingKindMetadata",
    "Issue",
    "PublishedVariableAnalyzer",
    "Report",
    "ReportIssue",
    "SharedArtifactKey",
    "SimpleReport",
    "VariableAnalysisArtifacts",
    "clear_registered_plugin_analyzers",
    "get_plugin_registry_generation",
    "get_registered_plugin_analyzers",
    "iter_modulecodes_shared",
    "iter_shared_modulecodes",
    "plugin_settings",
    "published_variable_analyzer",
    "register_analyzer",
    "shared_artifact",
    "shared_published_variable_analyzer",
    "shared_variable_analysis",
]

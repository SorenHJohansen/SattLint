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

import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points

from ..config.analysis import plugin_settings as _config_plugin_settings
from ..findings.kinds import (
    FindingKindMetadata,
    clear_registered_finding_kinds,
    finding_kinds,
    register_finding_kinds,
    unregister_finding_kinds,
)
from ..models.severity import SEVERITIES, Severity
from ..parser_api import ModuleCode
from ._registry_spec_templates import default_spec_templates
from .framework import (
    AnalysisContext,
    AnalysisSharedArtifacts,
    Analyzer,
    AnalyzerCategory,
    AnalyzerInputArtifact,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
    AnalyzerScope,
    AnalyzerSpec,
    Issue,
    PluginOwnership,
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
_DISTRIBUTION_NAME_SEPARATORS = re.compile(r"[-_.]+")


class AnalyzerPluginError(RuntimeError):
    """An installed analyzer plugin entry point failed to load or register."""


@dataclass(frozen=True, slots=True)
class PluginLoadFailure:
    """One entry point that could not be loaded or registered."""

    distribution: str
    distribution_key: str
    version: str
    entry_point_name: str
    entry_point_value: str
    message: str


@dataclass(frozen=True, slots=True)
class PluginRuntimeSnapshot:
    """The registry's current plugin state without triggering discovery."""

    discovery_loaded: bool
    loaded_distribution_keys: frozenset[str]
    disabled_distribution_keys: frozenset[str]
    failures: tuple[PluginLoadFailure, ...]
    plugin_analyzers: tuple[AnalyzerSpec, ...]


_plugin_analyzers: dict[str, AnalyzerSpec] = {}
_plugin_generation = 0
_entry_points_loaded = False
_plugin_load_failures: list[PluginLoadFailure] = []
_loaded_plugin_distributions: set[str] = set()
_disabled_plugin_distributions: frozenset[str] = frozenset()
_active_plugin_ownership: PluginOwnership | None = None
_BUILTIN_ANALYZER_KEYS = frozenset(template.key.casefold() for template in default_spec_templates())


def normalize_distribution_name(value: str) -> str:
    """Canonical Python distribution identity for matching and state keys."""
    normalized = value.strip()
    if not normalized:
        return ""
    return _DISTRIBUTION_NAME_SEPARATORS.sub("-", normalized).casefold()


def set_disabled_plugin_distributions(names: Iterable[str]) -> None:
    """Set the distribution keys whose entry points must not be loaded.

    Call this before the analyzer catalogue is first built. Changing the set
    after discovery requires a fresh process (or a test reset) because already
    imported plugin modules stay in the interpreter.
    """
    global _disabled_plugin_distributions
    _disabled_plugin_distributions = frozenset(key for item in names if (key := normalize_distribution_name(item)))


def get_disabled_plugin_distributions() -> frozenset[str]:
    return _disabled_plugin_distributions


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
    slow: bool = False,
    settings_namespaces: tuple[str, ...] = (),
    input_scope: AnalyzerInputScope = AnalyzerInputScope.PROJECT,
    output_granularity: AnalyzerOutputGranularity = AnalyzerOutputGranularity.PER_TARGET,
    input_artifacts: tuple[AnalyzerInputArtifact, ...] = (),
    result_cache_version: str = "",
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
        slow: Whether the analyzer is expected to take noticeably longer than a plain check.
        settings_namespaces: ``[analysis.plugin_settings.<namespace>]`` namespaces this
            analyzer reads. Declared namespaces are reported by plugin verification and the UI.
        input_scope: How much of the project this analyzer reads. Defaults to
            PROJECT (conservative) for plugins that do not declare narrower inputs.
        output_granularity: Whether findings are attributable to one unit or
            aggregated across the target.
        input_artifacts: External artifacts this analyzer reads beyond the
            unit's own AST. Only declared artifacts participate in cache key
            derivation.
        result_cache_version: Per-unit result cache version marker, separate
            from ``version``. Bump when the per-unit finding shape changes.

    Returns:
        The decorator that registers the given runnable and returns it unchanged.
    """
    if not key.strip():
        raise ValueError(f"Analyzer key {key!r} must be non-empty.")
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
    registration_metadata = {kind: metadata.get(kind, FindingKindMetadata(default_severity)) for kind in declared_kinds}
    normalized_namespaces = tuple(namespace.strip() for namespace in settings_namespaces)
    if any(not namespace for namespace in normalized_namespaces):
        raise ValueError(f"Analyzer {key!r} declares an empty settings namespace.")
    if len(set(normalized_namespaces)) != len(normalized_namespaces):
        raise ValueError(f"Analyzer {key!r} declares a duplicate settings namespace.")
    owner = _active_plugin_ownership

    def decorator(run: Analyzer) -> Analyzer:
        existing = _plugin_analyzers.get(canonical_key)
        if existing is not None:
            raise ValueError(f"Analyzer key {key!r} is already registered by {existing.name!r}.")
        register_finding_kinds(registration_metadata)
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
            slow=slow,
            plugin=owner,
            settings_namespaces=normalized_namespaces,
            input_scope=input_scope,
            output_granularity=output_granularity,
            input_artifacts=input_artifacts,
            result_cache_version=result_cache_version,
        )
        _plugin_analyzers[canonical_key] = spec
        _bump_plugin_registry_generation()
        return run

    return decorator


def _entry_point_ownership(entry_point: EntryPoint) -> PluginOwnership | None:
    distribution = entry_point.dist
    if distribution is None:
        return None
    metadata = distribution.metadata
    raw_name = metadata.get("Name", "")
    display_name = str(raw_name or getattr(distribution, "name", "") or "").strip() or "<unknown>"
    distribution_key = (
        "unknown" if display_name == "<unknown>" else normalize_distribution_name(display_name) or "unknown"
    )
    version = str(getattr(distribution, "version", "") or "").strip()
    location = ""
    try:
        location = str(distribution.locate_file(""))
    except (OSError, TypeError, ValueError):
        location = ""
    return PluginOwnership(
        distribution=display_name,
        distribution_key=distribution_key,
        version=version,
        entry_point_name=entry_point.name,
        entry_point_value=entry_point.value,
        location=location,
    )


def entry_point_distribution_key(entry_point: EntryPoint) -> str:
    """The canonical distribution key owning *entry_point*, or an empty string."""
    owner = _entry_point_ownership(entry_point)
    return "" if owner is None else owner.distribution_key


def _entry_point_sort_key(entry_point: EntryPoint) -> tuple[str, str, str]:
    owner = _entry_point_ownership(entry_point)
    distribution_key = "" if owner is None else owner.distribution_key
    return (distribution_key, entry_point.name, entry_point.value)


def _analyzer_entry_points() -> tuple[EntryPoint, ...]:
    try:
        discovered = entry_points(group=ANALYZER_ENTRY_POINT_GROUP)
    except Exception as exc:
        raise AnalyzerPluginError(f"Could not read analyzer plugin entry points: {type(exc).__name__}: {exc}") from exc
    return tuple(sorted(discovered, key=_entry_point_sort_key))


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
    global _active_plugin_ownership
    previous_owner = _active_plugin_ownership
    _active_plugin_ownership = _entry_point_ownership(entry_point)
    try:
        target()
    except Exception as exc:
        raise AnalyzerPluginError(
            f"Analyzer plugin entry point {entry_point.name!r} ({entry_point.value}) failed to register analyzers: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    finally:
        _active_plugin_ownership = previous_owner


def _roll_back_failed_entry_point(before_keys: set[str], before_kinds: set[str]) -> None:
    for key in set(_plugin_analyzers) - before_keys:
        del _plugin_analyzers[key]
    used_kinds = {kind for spec in _plugin_analyzers.values() for kind in spec.kinds}
    new_kinds = set(finding_kinds()) - before_kinds
    unregister_finding_kinds(kind for kind in new_kinds if kind not in used_kinds)


def _load_entry_points(entries: tuple[EntryPoint, ...]) -> None:
    for entry_point in entries:
        owner = _entry_point_ownership(entry_point)
        if owner is not None and owner.distribution_key in _disabled_plugin_distributions:
            continue
        before_keys = set(_plugin_analyzers)
        before_kinds = set(finding_kinds())
        try:
            _load_entry_point_plugin(entry_point)
        except AnalyzerPluginError as exc:
            _roll_back_failed_entry_point(before_keys, before_kinds)
            _plugin_load_failures.append(
                PluginLoadFailure(
                    distribution="" if owner is None else owner.distribution,
                    distribution_key="" if owner is None else owner.distribution_key,
                    version="" if owner is None else owner.version,
                    entry_point_name=entry_point.name,
                    entry_point_value=entry_point.value,
                    message=str(exc),
                )
            )
            _bump_plugin_registry_generation()
            continue
        if owner is not None:
            _loaded_plugin_distributions.add(owner.distribution_key)
            if set(_plugin_analyzers) == before_keys:
                _bump_plugin_registry_generation()


def _ensure_entry_point_plugins_loaded() -> None:
    global _entry_points_loaded
    if _entry_points_loaded:
        return
    _entry_points_loaded = True
    try:
        entries = _analyzer_entry_points()
    except AnalyzerPluginError as exc:
        _plugin_load_failures.append(PluginLoadFailure("", "", "", "", "", str(exc)))
        _bump_plugin_registry_generation()
        return
    _load_entry_points(entries)


def load_plugin_entry_points(entries: Iterable[EntryPoint]) -> tuple[AnalyzerSpec, ...]:
    """Reset the registry and load exactly the supplied entry points.

    Used by the verification subprocess to inspect one distribution without
    touching the installed plugin state for the rest of the environment.
    """
    global _entry_points_loaded
    clear_registered_plugin_analyzers()
    _entry_points_loaded = True
    _load_entry_points(tuple(sorted(entries, key=_entry_point_sort_key)))
    return tuple(_plugin_analyzers[key] for key in sorted(_plugin_analyzers))


def get_registered_plugin_analyzers() -> tuple[AnalyzerSpec, ...]:
    """Return the plugin analyzers registered in this process.

    Installed ``sattlint.analyzers`` entry points are loaded once, in stable
    distribution and entry point order. A broken entry point is recorded as a
    failure and its partial registrations are rolled back so unrelated
    analyzers remain available. Analyzer entries are sorted by canonical key.
    """
    _ensure_entry_point_plugins_loaded()
    return tuple(_plugin_analyzers[key] for key in sorted(_plugin_analyzers))


def peek_plugin_runtime_snapshot() -> PluginRuntimeSnapshot:
    """Return the current plugin state without loading entry points."""
    return PluginRuntimeSnapshot(
        discovery_loaded=_entry_points_loaded,
        loaded_distribution_keys=frozenset(_loaded_plugin_distributions),
        disabled_distribution_keys=_disabled_plugin_distributions,
        failures=tuple(_plugin_load_failures),
        plugin_analyzers=tuple(_plugin_analyzers[key] for key in sorted(_plugin_analyzers)),
    )


def clear_registered_plugin_analyzers() -> None:
    """Reset the plugin registry and discovery state (used by tests)."""
    global _entry_points_loaded, _active_plugin_ownership, _disabled_plugin_distributions
    _plugin_analyzers.clear()
    _entry_points_loaded = False
    _plugin_load_failures.clear()
    _loaded_plugin_distributions.clear()
    _disabled_plugin_distributions = frozenset()
    _active_plugin_ownership = None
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
    from .shared.foundation import build_variable_analysis_artifacts  # noqa: PLC0415 - keep plugin import light

    shared = context.shared_artifacts
    if shared is None:
        return build_variable_analysis_artifacts(context.base_picture, graph=context.graph)
    return shared.ensure_foundation(
        lambda: build_variable_analysis_artifacts(context.base_picture, graph=context.graph)
    )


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
    "AnalyzerInputArtifact",
    "AnalyzerInputScope",
    "AnalyzerOutputGranularity",
    "AnalyzerPluginError",
    "AnalyzerScope",
    "AnalyzerSpec",
    "FindingKindMetadata",
    "Issue",
    "PluginLoadFailure",
    "PluginOwnership",
    "PluginRuntimeSnapshot",
    "PublishedVariableAnalyzer",
    "Report",
    "ReportIssue",
    "SharedArtifactKey",
    "SimpleReport",
    "VariableAnalysisArtifacts",
    "clear_registered_plugin_analyzers",
    "entry_point_distribution_key",
    "get_disabled_plugin_distributions",
    "get_plugin_registry_generation",
    "get_registered_plugin_analyzers",
    "iter_modulecodes_shared",
    "iter_shared_modulecodes",
    "load_plugin_entry_points",
    "normalize_distribution_name",
    "peek_plugin_runtime_snapshot",
    "plugin_settings",
    "published_variable_analyzer",
    "register_analyzer",
    "set_disabled_plugin_distributions",
    "shared_artifact",
    "shared_published_variable_analyzer",
    "shared_variable_analysis",
]

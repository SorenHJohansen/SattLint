"""Analyzer registry for CLI entrypoints."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from importlib import import_module
from typing import TypedDict

from ...models.severity import Severity
from .._registry_dispatch import (
    get_cli_dispatch_analyzers,
    get_registry_analyzer_spec,
    resolve_selected_analyzers,
    run_registry_analyzer,
    run_variables_registry_report,
)
from .._registry_specs import build_default_analyzers
from ..framework import AnalyzerSpec
from ..plugin import (
    get_plugin_registry_generation,
    get_registered_plugin_analyzers,
    register_analyzer,
)
from ._registry_delivery import AnalyzerDeliveryMetadata, build_delivery_metadata

# Policy: there is no default analyzer set. Every run names the analyzers it
# wants, either through repeated ``--analyzer`` options or through the
# ``analyzers`` list in the project file, so a run is always reproducible.


#: Analyzer entry points resolved on first attribute access. Building the
#: catalogue needs every one of them, but merely importing the registry must
#: not import every analyzer (and, through them, the project loader).
_LAZY_ANALYZER_EXPORTS: dict[str, tuple[str, str]] = {
    "analyze_alarm_integrity": ("sattlint.analyzers.alarm_integrity", "analyze_alarm_integrity"),
    "analyze_comment_code": ("sattlint.analyzers.comment_code", "analyze_comment_code"),
    "analyze_cyclomatic_complexity": (
        "sattlint.analyzers.cyclomatic_complexity",
        "analyze_cyclomatic_complexity",
    ),
    "analyze_dataflow": ("sattlint.analyzers.dataflow", "analyze_dataflow"),
    "analyze_datatype_fields": ("sattlint.analyzers.datatype_fields", "analyze_datatype_fields"),
    "analyze_icf_configuration": ("sattlint.analyzers.icf.analyzer", "analyze_icf_configuration"),
    "analyze_library_contracts": ("sattlint.analyzers.library_contracts", "analyze_library_contracts"),
    "analyze_module_layout": ("sattlint.analyzers.module_layout", "analyze_module_layout"),
    "analyze_moduletype_usage": ("sattlint.analyzers.moduletype_usage", "analyze_moduletype_usage"),
    "analyze_picture_display_paths": ("sattlint.analyzers.picture_display_paths", "analyze_picture_display_paths"),
    "analyze_same_cycle": ("sattlint.analyzers.same_cycle", "analyze_same_cycle"),
    "analyze_sfc": ("sattlint.analyzers.sfc", "analyze_sfc"),
    "analyze_string_capacity": ("sattlint.analyzers.string_usage", "analyze_string_capacity"),
    "analyze_string_style": ("sattlint.analyzers.string_usage", "analyze_string_style"),
    "analyze_variables": ("sattlint.analyzers.variables", "analyze_variables"),
}


def __getattr__(name: str) -> object:
    target = _LAZY_ANALYZER_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attribute_name = target
    value = getattr(import_module(module_name), attribute_name)
    globals()[name] = value
    return value


class AnalyzerMetadataDict(TypedDict):
    """Serialized analyzer metadata: the single source for CLI and reports."""

    key: str
    name: str
    description: str
    category: str
    severity: Severity
    slow: bool


@dataclass(frozen=True)
class AnalyzerMetadata:
    spec: AnalyzerSpec
    delivery: AnalyzerDeliveryMetadata = field(default_factory=AnalyzerDeliveryMetadata)

    def to_dict(self) -> AnalyzerMetadataDict:
        return AnalyzerMetadataDict(
            key=self.spec.key,
            name=self.spec.name,
            description=self.spec.description,
            category=self.spec.category,
            severity=self.delivery.severity,
            slow=self.spec.slow,
        )


@dataclass(frozen=True)
class AnalyzerCatalog:
    analyzers: tuple[AnalyzerMetadata, ...]


def canonicalize_analyzer_key(key: str) -> str:
    return key.casefold()


def canonicalize_analyzer_keys(keys: tuple[str, ...] | list[str] | set[str]) -> tuple[str, ...]:
    return tuple(canonicalize_analyzer_key(key.strip()) for key in keys if key.strip())


@lru_cache(maxsize=8)
def _build_default_analyzer_catalog(plugin_generation: int) -> AnalyzerCatalog:
    # Building the catalog resolves every analyzer spec runner, and was previously
    # rebuilt from scratch on every collect_run_checks_result() call. The plugin
    # generation is part of the cache key, so a plugin registered after the first
    # build still reaches the catalogue; the remainder of the inputs is static
    # module-level data. get_default_analyzer_catalog stays the public,
    # monkeypatch-friendly entry point tests already rely on.
    del plugin_generation
    analyzer_specs = tuple(get_default_analyzers())

    analyzers = tuple(
        AnalyzerMetadata(
            spec=spec,
            delivery=build_delivery_metadata(spec),
        )
        for spec in analyzer_specs
    )

    return AnalyzerCatalog(analyzers=analyzers)


def get_default_analyzer_catalog() -> AnalyzerCatalog:
    # Discover installed entry-point plugins before reading the cache
    # generation, so the first catalogue build already includes them and the
    # generation key matches the registry state it was built from.
    get_registered_plugin_analyzers()
    return _build_default_analyzer_catalog(get_plugin_registry_generation())


@lru_cache(maxsize=8)
def _selectable_analyzers_for_generation(plugin_generation: int) -> tuple[AnalyzerSpec, ...]:
    # The generation changes on every plugin registration, removal, or
    # discovery failure, so one cached tuple serves repeated UI/app refreshes
    # while a plugin change still reaches the selection list.
    del plugin_generation
    return tuple(spec for spec in get_default_analyzers() if spec.enabled)


def get_selectable_analyzers() -> list[AnalyzerSpec]:
    """Every analyzer a run may select, honoring each spec's enablement."""
    get_registered_plugin_analyzers()
    return list(_selectable_analyzers_for_generation(get_plugin_registry_generation()))


def get_selectable_analyzer_keys() -> tuple[str, ...]:
    """Every analyzer key a run can select, in canonical spelling, sorted."""
    return tuple(sorted(spec.key for spec in get_selectable_analyzers()))


def get_default_analyzers() -> list[AnalyzerSpec]:
    return [
        *build_default_analyzers(),
        *get_registered_plugin_analyzers(),
    ]


__all__ = [
    "AnalyzerCatalog",
    "AnalyzerDeliveryMetadata",
    "AnalyzerMetadata",
    "AnalyzerMetadataDict",
    "AnalyzerSpec",
    "build_delivery_metadata",
    "canonicalize_analyzer_key",
    "canonicalize_analyzer_keys",
    "get_cli_dispatch_analyzers",
    "get_default_analyzer_catalog",
    "get_default_analyzers",
    "get_registered_plugin_analyzers",
    "get_registry_analyzer_spec",
    "get_selectable_analyzer_keys",
    "get_selectable_analyzers",
    "register_analyzer",
    "resolve_selected_analyzers",
    "run_registry_analyzer",
    "run_variables_registry_report",
]

"""Parameter usage of module types defined outside the analyzed unit.

A dependency module type is traversed for what it reads and writes through its
parameters, but its body is not reported on. Consumers that need the effect of
an instance on the surrounding scope (for example the mapped global a
dependency writes) ask this module for the parameter usage and then map it onto
the instance's parameter mappings.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sattlint.parser_api import BasePicture, ModuleTypeDef, ModuleTypeInstance

from ...resolution.common import varname_full
from ...utils.casefolding import identifier_key
from ..framework import published_variable_analyzer
from .variable_utils import mapping_target_name

if TYPE_CHECKING:
    from ..framework import AnalysisSharedArtifacts

#: A module type is only unique inside its library and source file, so both are
#: part of the cache key. Root-owned types carry the empty library; a definition
#: without a source file carries the empty file.
type DependencyUsageKey = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class DependencyParameterUsage:
    """Identifier keys of the parameters a dependency module type reads and writes."""

    reads: frozenset[str]
    writes: frozenset[str]

    def is_empty(self) -> bool:
        return not self.reads and not self.writes


@dataclass(frozen=True, slots=True)
class DependencyMappingAccess:
    """One access a dependency instance performs on a mapped source."""

    source_ref: str
    is_write: bool


def dependency_parameter_usage(
    base_picture: BasePicture,
    moduletype: ModuleTypeDef,
    *,
    cache: dict[DependencyUsageKey, DependencyParameterUsage] | None = None,
    shared_artifacts: AnalysisSharedArtifacts | None = None,
    unavailable_libraries: set[str] | None = None,
    analyzed_target_is_library: bool = False,
    debug: bool = False,
) -> DependencyParameterUsage:
    """Return the parameter reads and writes of a dependency module type.

    A published variable analyzer already holds the usage for every module type
    it traversed, so its facts are preferred. Otherwise the module type is
    analyzed in isolation, with its findings diverted.
    """
    if cache is not None:
        cached = cache.get(_cache_key(moduletype))
        if cached is not None:
            return cached

    usage = _published_usage(moduletype, shared_artifacts)
    if usage is None:
        usage = _analyzed_usage(
            base_picture,
            moduletype,
            unavailable_libraries=unavailable_libraries,
            analyzed_target_is_library=analyzed_target_is_library,
            shared_artifacts=shared_artifacts,
            debug=debug,
        )

    if cache is not None:
        cache[_cache_key(moduletype)] = usage
    return usage


def dependency_mapping_accesses(
    instance: ModuleTypeInstance,
    usage: DependencyParameterUsage,
) -> Iterator[DependencyMappingAccess]:
    """Yield the reads and writes an instance maps onto its source references."""
    if usage.is_empty():
        return

    seen: set[tuple[str, bool]] = set()
    for mapping in instance.parametermappings or []:
        source_ref = varname_full(mapping.source)
        target_name = mapping_target_name(mapping)
        if not source_ref or not target_name:
            continue
        target_key = identifier_key(target_name)
        for is_write, names in ((False, usage.reads), (True, usage.writes)):
            if target_key not in names:
                continue
            dedupe_key = (identifier_key(source_ref), is_write)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            yield DependencyMappingAccess(source_ref=source_ref, is_write=is_write)


def _cache_key(moduletype: ModuleTypeDef) -> DependencyUsageKey:
    return (
        identifier_key(moduletype.origin_lib or ""),
        identifier_key(moduletype.name),
        identifier_key(moduletype.origin_file or ""),
    )


def _published_usage(
    moduletype: ModuleTypeDef,
    shared_artifacts: AnalysisSharedArtifacts | None,
) -> DependencyParameterUsage | None:
    published = published_variable_analyzer(None if shared_artifacts is None else shared_artifacts.variable_analyzer)
    if published is None:
        return None

    from ..variables._variables_contracts import typedef_usage_key  # noqa: PLC0415

    key = typedef_usage_key(moduletype)
    reads = published.param_reads_by_typedef.get(key)
    writes = published.param_writes_by_typedef.get(key)
    if reads is None and writes is None:
        return None
    return DependencyParameterUsage(reads=_parameter_keys(reads), writes=_parameter_keys(writes))


def _analyzed_usage(
    base_picture: BasePicture,
    moduletype: ModuleTypeDef,
    *,
    unavailable_libraries: set[str] | None,
    analyzed_target_is_library: bool,
    shared_artifacts: AnalysisSharedArtifacts | None,
    debug: bool,
) -> DependencyParameterUsage:
    from ..variables import VariablesAnalyzer  # noqa: PLC0415
    from ..variables._variables_contracts import typedef_usage_key  # noqa: PLC0415
    from ..variables._variables_picture_display_support import build_typedef_root_context  # noqa: PLC0415

    analyzer = VariablesAnalyzer(
        base_picture,
        debug=debug,
        fail_loudly=False,
        unavailable_libraries=unavailable_libraries,
        analyzed_target_is_library=analyzed_target_is_library,
        include_dependency_moduletype_usage=True,
        shared_artifacts=shared_artifacts,
    )
    context_path = [base_picture.header.name, f"TypeDef:{moduletype.name}"]
    context = build_typedef_root_context(analyzer, moduletype, context_path)
    with analyzer.divert_issue_collection():
        analyzer.analyze_typedef_with_context(moduletype, context, context_path)

    key = typedef_usage_key(moduletype)
    return DependencyParameterUsage(
        reads=_parameter_keys(analyzer.param_reads_by_typedef.get(key)),
        writes=_parameter_keys(analyzer.param_writes_by_typedef.get(key)),
    )


def _parameter_keys(names: set[str] | None) -> frozenset[str]:
    return frozenset(identifier_key(name) for name in names or ())


__all__ = [
    "DependencyMappingAccess",
    "DependencyParameterUsage",
    "DependencyUsageKey",
    "dependency_mapping_accesses",
    "dependency_parameter_usage",
]

"""Parameter usage of module types defined outside the analyzed unit.

A dependency module type is traversed for what it reads and writes through its
parameters, but its body is not reported on. Consumers that need the effect of
an instance on the surrounding scope (for example the mapped global a
dependency writes) ask this module for the parameter usage and then map it onto
the instance's parameter mappings.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from sattlint.parser_api import BasePicture, ModuleTypeDef, ModuleTypeInstance, ParameterMapping

from ...resolution.common import varname_full
from ...resolution.scope import ScopeContext
from ...utils.casefolding import identifier_key
from ..framework import published_variable_analyzer
from .dependency_write_sites import (
    UNCONDITIONAL_SITE,
    DependencyWriteSite,
    dependency_write_sites,
    instance_guard_facts,
    unconditional_write_site,
)
from .guard_constraints import GuardConstraint
from .variable_utils import mapping_target_name

if TYPE_CHECKING:
    from ..framework import AnalysisSharedArtifacts

#: A module type is only unique inside its library and source file, so both are
#: part of the cache key. Root-owned types carry the empty library; a definition
#: without a source file carries the empty file.
type DependencyUsageKey = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class DependencyParameterUsage:
    """Identifier keys of the parameters a dependency module type reads and writes.

    ``write_sites`` is additive: callers that only need the flat names keep
    using ``reads`` and ``writes``, and callers that compare write sites use the
    site facts.
    """

    reads: frozenset[str]
    writes: frozenset[str]
    write_sites: frozenset[DependencyWriteSite] = frozenset()

    def is_empty(self) -> bool:
        return not self.reads and not self.writes


@dataclass(frozen=True, slots=True)
class DependencyMappingAccess:
    """One access a dependency instance performs on a mapped source."""

    source_ref: str
    is_write: bool
    continuous_site: str | None = None
    sequence_key: tuple[str, ...] | None = None
    guard_facts: frozenset[GuardConstraint] = frozenset()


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
    usage = _with_write_sites(moduletype, usage)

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


def dependency_write_site_accesses(
    instance: ModuleTypeInstance,
    usage: DependencyParameterUsage,
    parent_context: ScopeContext,
    instance_path: Sequence[str],
) -> Iterator[DependencyMappingAccess]:
    """Yield one write access per recorded site of every mapped parameter.

    The flat ``writes`` set says a parameter is written somewhere. This walks
    the recorded sites so the caller can place the write in its real site and
    compare it with another write. A usage fact without site detail falls back
    to an unconditional site, which keeps the previous behavior.
    """
    sites_by_parameter: dict[str, list[DependencyWriteSite]] = {}
    sites = usage.write_sites or frozenset(unconditional_write_site(key) for key in usage.writes)
    for site in sorted(sites, key=_write_site_order):
        sites_by_parameter.setdefault(site.parameter, []).append(site)

    mappings_by_target: dict[str, ParameterMapping] = {}
    for mapping in instance.parametermappings or []:
        target_name = mapping_target_name(mapping)
        if target_name:
            mappings_by_target.setdefault(identifier_key(target_name), mapping)

    seen: set[tuple[str, DependencyWriteSite]] = set()
    for mapping in instance.parametermappings or []:
        source_ref = varname_full(mapping.source)
        target_name = mapping_target_name(mapping)
        if not source_ref or not target_name:
            continue
        for site in sites_by_parameter.get(identifier_key(target_name), ()):
            dedupe_key = (identifier_key(source_ref), site)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            guard_facts: frozenset[GuardConstraint]
            if site.conditional:
                continuous_site = site.continuous_site
                sequence_key = None if site.sequence_key is None else (*instance_path, *site.sequence_key)
                guard_facts = instance_guard_facts(
                    site.guard_facts,
                    mappings_by_target,
                    parent_context,
                    instance_path,
                )
            else:
                continuous_site = UNCONDITIONAL_SITE
                sequence_key = None
                guard_facts = frozenset()
            yield DependencyMappingAccess(
                source_ref=source_ref,
                is_write=True,
                continuous_site=continuous_site,
                sequence_key=sequence_key,
                guard_facts=guard_facts,
            )


def _with_write_sites(moduletype: ModuleTypeDef, usage: DependencyParameterUsage) -> DependencyParameterUsage:
    """Attach the recorded write sites, filling gaps with unconditional sites.

    The site walk covers only the type's own module code, while the usage fact
    also carries writes a child module or module-type instance performs through
    its parameter mappings. A child invocation is not guard-bound, so a
    parameter it writes is written on every scan. When the type has any child,
    keep an unconditional site for every written parameter alongside the
    recorded conditional ones, so a root write under a disjoint guard still
    conflicts with the child's every-scan write.
    """
    if not usage.writes:
        return usage
    sites = {site for site in dependency_write_sites(moduletype) if site.parameter in usage.writes}
    covered = {site.parameter for site in sites}
    sites.update(unconditional_write_site(parameter) for parameter in usage.writes - covered)
    if moduletype.submodules:
        sites.update(unconditional_write_site(parameter) for parameter in usage.writes)
    return replace(usage, write_sites=frozenset(sites))


type _WriteSiteOrder = tuple[str, str, tuple[str, ...], tuple[tuple[tuple[str, ...], str, str], ...]]


def _write_site_order(site: DependencyWriteSite) -> _WriteSiteOrder:
    return (
        site.parameter,
        site.continuous_site or "",
        site.sequence_key or (),
        tuple(sorted((fact.symbol, fact.operator, repr(fact.value)) for fact in site.guard_facts)),
    )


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
    "DependencyWriteSite",
    "dependency_mapping_accesses",
    "dependency_parameter_usage",
    "dependency_write_site_accesses",
]

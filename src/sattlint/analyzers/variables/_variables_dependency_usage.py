"""Per-type dependency module usage reuse for variable analysis.

Dependency-owned module types do not report findings of their own. A dependency
type body only contributes parameter usage facts and the usage its parameter
mappings impose on the surrounding scope. Walking that body once per definition
and replaying the captured facts for each instance keeps repeated and diamond
instance trees bounded while preserving per-instance mapping effects, including
field-level usage and access locations.
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sattlint.parser_api import ModuleTypeDef, ParameterMapping, Variable

from ...resolution import AccessKind, ScopeContext
from ...utils.casefolding import identifier_key
from ._variables_contracts import TypedefUsageKey
from ._variables_picture_display_support import build_typedef_root_context

if TYPE_CHECKING:
    from . import VariablesAnalyzer

type MappingEntry = tuple[ParameterMapping, str | None, str | None]


@dataclass(frozen=True, slots=True)
class DependencyAccessFact:
    """One mapped usage imposed by a dependency module-type formal."""

    field_path: str
    kind: AccessKind
    ui_read: bool


@dataclass(frozen=True, slots=True)
class DependencyParameterFacts:
    """Deduplicated access facts for one dependency module-type formal."""

    accesses: tuple[DependencyAccessFact, ...]


def ensure_dependency_typedef_analyzed(
    analyzer: VariablesAnalyzer,
    moduletype: ModuleTypeDef,
    path: list[str],
) -> ScopeContext:
    """Walk one dependency module-type body once and return its neutral context."""
    mt_key = _typedef_key(moduletype)
    contexts = analyzer._dependency_declaration_contexts
    existing = contexts.get(mt_key)
    if mt_key in analyzer._analyzing_typedefs:
        # Recursive edge while the definition is on the active walk stack.
        return contexts[mt_key]
    if existing is not None and mt_key in analyzer._analyzed_dependency_typedefs:
        return existing

    neutral_context = build_typedef_root_context(analyzer, moduletype, path)
    contexts[mt_key] = neutral_context
    analyzer._analyzed_dependency_typedefs.add(mt_key)

    analyzer._walking_dependency_body_depth += 1
    try:
        analyzer.analyze_typedef_with_context(moduletype, neutral_context, path)
    finally:
        analyzer._walking_dependency_body_depth -= 1
    analyzer._dependency_parameter_facts[mt_key] = _snapshot_parameter_facts(analyzer, moduletype)
    return neutral_context


def build_dependency_instance_context(
    neutral_context: ScopeContext,
    parent_context: ScopeContext,
    child_path: list[str],
    child_display_path: list[str],
) -> ScopeContext:
    """Build a lightweight instance-path view over the shared dependency context."""
    context = ScopeContext(
        session=neutral_context.session,
        primary=neutral_context._primary,
        fallback=neutral_context._fallback,
        module_path=child_path,
        display_module_path=child_display_path,
        current_library=neutral_context.current_library or parent_context.current_library,
        current_file=neutral_context.current_file or parent_context.current_file,
        parent_context=parent_context,
    )
    # The type's declarations are identical for every instance; share the env.
    context._env = neutral_context._env
    return context


def apply_dependency_parameter_facts(
    analyzer: VariablesAnalyzer,
    moduletype: ModuleTypeDef,
    parent_context: ScopeContext,
    typedef_context: ScopeContext,
    child_path: list[str],
    mapping_entries: Sequence[MappingEntry],
) -> None:
    """Replay one dependency type's formal usage onto this instance's mappings."""
    facts_by_param = analyzer._dependency_parameter_facts.get(_typedef_key(moduletype))
    if not facts_by_param:
        return
    compact_dependency_targets = analyzer._walking_dependency_body_depth > 0
    seen_in_dependency_body = analyzer._dependency_application_seen
    seen_mappings = analyzer._dependency_mapping_application_seen if compact_dependency_targets else None
    mt_key = _typedef_key(moduletype)

    for mapping, full_source_name, target_name in mapping_entries:
        if full_source_name is None or target_name is None:
            continue
        parameter_facts = facts_by_param.get(target_name)
        if parameter_facts is None or not parameter_facts.accesses:
            continue
        source_var, source_prefix, decl_path, local_scope = _resolve_mapping_source(
            analyzer,
            mapping,
            full_source_name,
            parent_context,
            compact=compact_dependency_targets,
        )
        if source_var is None:
            continue
        if seen_mappings is not None:
            mapping_key = (
                id(parent_context),
                id(source_var),
                source_prefix,
                f"{mt_key.library}:{mt_key.name}:{mt_key.file}:{target_name}",
            )
            if mapping_key in seen_mappings:
                continue
            seen_mappings.add(mapping_key)
        for fact in parameter_facts.accesses:
            field_path = _join_field_path(source_prefix, fact.field_path)
            if compact_dependency_targets:
                application_key = (id(source_var), field_path, fact.kind, fact.ui_read)
                if application_key in seen_in_dependency_body:
                    continue
                seen_in_dependency_body.add(application_key)
            if compact_dependency_targets and local_scope:
                usage = analyzer.get_usage(source_var)
                if fact.kind is AccessKind.READ:
                    if field_path:
                        usage.mark_field_read(field_path, child_path, ui=fact.ui_read)
                    else:
                        usage.mark_read(child_path, ui=fact.ui_read)
                elif field_path:
                    usage.mark_field_written(field_path, child_path)
                else:
                    usage.mark_written(child_path)
                continue
            analyzer.usage_tracker.mark_ref_access(
                variable=source_var,
                field_path=field_path or None,
                decl_module_path=list(decl_path),
                context=typedef_context,
                path=child_path,
                kind=fact.kind,
                syntactic_ref=full_source_name,
                ui_read=fact.ui_read,
            )


def _typedef_key(moduletype: ModuleTypeDef) -> TypedefUsageKey:
    return TypedefUsageKey(
        library=identifier_key(moduletype.origin_lib or ""),
        name=identifier_key(moduletype.name),
        file=identifier_key(moduletype.origin_file or ""),
    )


def _snapshot_parameter_facts(
    analyzer: VariablesAnalyzer,
    moduletype: ModuleTypeDef,
) -> dict[str, DependencyParameterFacts]:
    facts: dict[str, DependencyParameterFacts] = {}
    for variable in moduletype.moduleparameters or []:
        facts[identifier_key(variable.name)] = _parameter_facts(analyzer, variable)
    return facts


def _parameter_facts(
    analyzer: VariablesAnalyzer,
    variable: Variable,
) -> DependencyParameterFacts:
    usage = analyzer.get_usage(variable)
    ui_locations = {tuple(location) for location in usage.ui_usage_locations}
    seen: set[tuple[str, AccessKind, bool]] = set()
    accesses: list[DependencyAccessFact] = []

    def add(field_path: str, kind: AccessKind, *, ui_read: bool) -> None:
        key = (field_path, kind, ui_read)
        if key in seen:
            return
        seen.add(key)
        accesses.append(DependencyAccessFact(field_path=field_path, kind=kind, ui_read=ui_read))

    for location, kind in usage.usage_locations:
        resolved_kind = AccessKind(kind.value)
        add(
            "",
            resolved_kind,
            ui_read=resolved_kind is AccessKind.READ and tuple(location) in ui_locations,
        )
    for field_path, locations in usage.field_reads.items():
        for location in locations:
            add(field_path, AccessKind.READ, ui_read=tuple(location) in ui_locations)
    for field_path in usage.field_writes:
        add(field_path, AccessKind.WRITE, ui_read=False)
    return DependencyParameterFacts(tuple(accesses))


def _resolve_mapping_source(
    analyzer: VariablesAnalyzer,
    mapping: ParameterMapping,
    full_source_name: str,
    parent_context: ScopeContext,
    *,
    compact: bool,
) -> tuple[Variable | None, str, list[str], bool]:
    if mapping.is_source_global:
        source_base, separator, source_field_path = full_source_name.partition(".")
        source_var, decl_path, _display_path = parent_context.resolve_global_name(source_base)
        return source_var, source_field_path if separator else "", list(decl_path), False
    source_base, separator, source_field_path = full_source_name.partition(".")
    env = parent_context.env
    direct_var = env.get(identifier_key(source_base))
    if direct_var is not None:
        if compact:
            return direct_var, source_field_path if separator else "", list(parent_context.module_path), True
        cache = analyzer._mapping_source_resolution_cache
        cache_key = (
            id(direct_var),
            full_source_name,
            str(parent_context.current_library or ""),
            id(parent_context),
        )
        cached = cache.get(cache_key)
        if cached is not None:
            source_var, field_prefix, decl_path = cached
            return source_var, field_prefix, list(decl_path), False
        source_var, field_prefix, decl_path, _display_path = parent_context.resolve_variable(full_source_name)
        cache[cache_key] = (source_var, field_prefix, list(decl_path))
        return source_var, field_prefix, list(decl_path), False
    source_var, field_prefix, decl_path, _display_path = parent_context.resolve_variable(full_source_name)
    return source_var, field_prefix, list(decl_path), False


def _join_field_path(prefix: str, field_path: str) -> str:
    if prefix and field_path:
        return f"{prefix}.{field_path}"
    return prefix or field_path


def walk_dependency_typedef_once(
    analyzer: VariablesAnalyzer,
    moduletype: ModuleTypeDef,
    path: list[str],
) -> ScopeContext:
    """Walk a dependency type with issue collection diverted."""
    with analyzer.divert_issue_collection():
        return ensure_dependency_typedef_analyzed(analyzer, moduletype, path)


__all__ = [
    "DependencyAccessFact",
    "DependencyParameterFacts",
    "MappingEntry",
    "apply_dependency_parameter_facts",
    "build_dependency_instance_context",
    "ensure_dependency_typedef_analyzed",
    "walk_dependency_typedef_once",
]

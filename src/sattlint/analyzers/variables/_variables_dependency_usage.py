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

from sattlint.parser_api import ModuleTypeDef, Variable

from ...resolution import AccessKind, ScopeContext
from ...utils.casefolding import identifier_key
from ._variables_contracts import TypedefUsageKey
from ._variables_mapping_refs import ResolvedMappingEntry
from ._variables_picture_display_support import build_typedef_root_context

if TYPE_CHECKING:
    from . import VariablesAnalyzer

type MappingEntry = ResolvedMappingEntry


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

    for entry in mapping_entries:
        full_source_name = entry.full_source_name
        target_name = entry.target_name
        if full_source_name is None or target_name is None:
            continue
        parameter_facts = facts_by_param.get(target_name)
        if parameter_facts is None or not parameter_facts.accesses:
            continue
        source_var, source_prefix, decl_path, local_scope = _resolved_dependency_source(
            entry,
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


def _resolved_dependency_source(
    entry: ResolvedMappingEntry,
    parent_context: ScopeContext,
    *,
    compact: bool,
) -> tuple[Variable | None, str, list[str], bool]:
    if entry.mapping.is_source_global:
        return (
            entry.context_resolved_variable,
            entry.nearest_field_path,
            list(entry.context_resolved_decl_path),
            False,
        )
    if compact and entry.env_direct_variable is not None:
        return (
            entry.env_direct_variable,
            entry.nearest_field_path,
            list(parent_context.module_path),
            True,
        )
    return (
        entry.context_resolved_variable,
        entry.context_resolved_field_path,
        list(entry.context_resolved_decl_path),
        False,
    )


def _join_field_path(prefix: str, field_path: str) -> str:
    if prefix and field_path:
        return f"{prefix}.{field_path}"
    return prefix or field_path


def walk_dependency_typedef_secure_only(
    analyzer: VariablesAnalyzer,
    moduletype: ModuleTypeDef,
    path: list[str],
) -> ScopeContext:
    """Walk one dependency module type only for secure-candidate facts.

    Non-consumer sequence types still need step writes, transition reads, and
    unconditional equation writes, plus the declaration contexts candidate
    validation reads. The body is walked under the normal traversal with usage,
    effect-flow, alias, and issue bookkeeping disabled so the one-time scan stays
    bounded like the full consumer walk.
    """
    mt_key = _typedef_key(moduletype)
    existing = analyzer._secure_dependency_contexts.get(mt_key)
    if existing is not None:
        return existing
    if mt_key in analyzer._analyzed_dependency_typedefs:
        return analyzer._dependency_declaration_contexts[mt_key]
    neutral_context = build_typedef_root_context(analyzer, moduletype, path)
    analyzer._secure_dependency_contexts[mt_key] = neutral_context
    analyzer._analyzing_typedefs.add(mt_key)
    analyzer._secure_only_dependency_depth += 1
    tracker = analyzer._effect_flow_tracker
    previous_enabled = tracker.enabled
    tracker.enabled = False
    try:
        with analyzer.divert_issue_collection():
            analyzer._walk_module_code(moduletype.modulecode, neutral_context, path)
            analyzer._walk_submodules(moduletype.submodules or [], parent_context=neutral_context, parent_path=path)
    finally:
        tracker.enabled = previous_enabled
        analyzer._secure_only_dependency_depth -= 1
        analyzer._analyzing_typedefs.discard(mt_key)
    return neutral_context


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
    "walk_dependency_typedef_secure_only",
]

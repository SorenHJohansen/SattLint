"""Helpers for extracting variable references from parameter mappings."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from sattlint.parser_api import ParameterMapping, Variable, VarRef

from ...resolution import ScopeContext, varname_base
from ...utils.casefolding import identifier_key

type AliasLink = tuple[Variable, Variable, str]
type LookupGlobalVariableFn = Callable[[str], Variable | None]


@dataclass(frozen=True, slots=True)
class ResolvedMappingEntry:
    """One mapping entry with its source resolved once for one instance.

    ``context_resolved_*`` is the lexical resolution shared by alias linking
    and dependency parameter replay. ``source_*`` is the propagation target
    after the immediate parent environment is preferred, and the effect fields
    are the key components for flow tracking. ``external_*`` mirror the
    separate effect-key lookup external mapping propagation has always used.
    """

    mapping: ParameterMapping
    full_source_name: str | None
    target_name: str | None
    context_resolved_variable: Variable | None
    context_resolved_field_path: str
    context_resolved_decl_path: tuple[str, ...]
    env_direct_variable: Variable | None
    source_variable: Variable | None
    source_field_path: str
    source_decl_path: tuple[str, ...]
    nearest_field_path: str
    effect_variable: Variable | None
    effect_decl_path: tuple[str, ...] | None
    effect_local_context: ScopeContext | None


class AliasLinks(list[AliasLink]):
    """Alias link list that stores each declaration link once per run."""

    def __init__(self) -> None:
        super().__init__()
        self._seen: set[tuple[int, int, str]] = set()

    def append(self, link: AliasLink) -> None:
        if link[0] is link[1]:
            return
        key = (id(link[0]), id(link[1]), link[2])
        if key in self._seen:
            return
        self._seen.add(key)
        super().append(link)

    def clear(self) -> None:
        super().clear()
        self._seen.clear()


def var_ref_text(value: object) -> str | None:
    if isinstance(value, VarRef):
        return value.name or None
    if isinstance(value, str):
        return value
    return None


def mapping_source_ref(pm: ParameterMapping) -> str | None:
    return var_ref_text(pm.source)


def mapping_target_ref(pm: ParameterMapping) -> str | None:
    return var_ref_text(pm.target)


def resolve_mapping_entry(  # noqa: PLR0915
    mapping: ParameterMapping,
    *,
    parent_env: dict[str, Variable],
    parent_path: list[str],
    parent_context: ScopeContext | None,
    lookup_global_variable: LookupGlobalVariableFn | None,
) -> ResolvedMappingEntry:
    """Resolve one mapping's source once for one module instance."""
    full_source = mapping_source_ref(mapping)
    target_name = varname_base(mapping_target_ref(mapping))
    if full_source is None:
        return ResolvedMappingEntry(
            mapping=mapping,
            full_source_name=None,
            target_name=target_name,
            context_resolved_variable=None,
            context_resolved_field_path="",
            context_resolved_decl_path=(),
            env_direct_variable=None,
            source_variable=None,
            source_field_path="",
            source_decl_path=tuple(parent_path),
            nearest_field_path="",
            effect_variable=None,
            effect_decl_path=None,
            effect_local_context=None,
        )
    source_base_text, separator, raw_field_path = full_source.partition(".")
    source_field = raw_field_path if separator else ""
    source_base = identifier_key(source_base_text)
    parent_path_key = tuple(parent_path)
    env_direct_variable = parent_env.get(source_base)
    lookup_global: LookupGlobalVariableFn = (
        lookup_global_variable if lookup_global_variable is not None else (lambda _name: None)
    )
    context_resolved_variable: Variable | None = None
    context_resolved_field_path = ""
    context_resolved_decl_path: tuple[str, ...] = ()
    if mapping.is_source_global:
        if parent_context is not None:
            resolved_var, resolved_decl_path, _display = parent_context.resolve_global_name(source_base_text)
            context_resolved_variable = resolved_var
            context_resolved_decl_path = tuple(resolved_decl_path)
            context_resolved_field_path = source_field
        else:
            context_resolved_variable = (
                env_direct_variable if env_direct_variable is not None else lookup_global(source_base_text)
            )
            context_resolved_field_path = source_field
            if context_resolved_variable is not None:
                context_resolved_decl_path = (source_base_text,)
        source_variable = context_resolved_variable
        source_field_path = source_field
        source_decl_path = parent_path_key
        effect_variable = context_resolved_variable
        effect_decl_path = (
            context_resolved_decl_path
            if parent_context is not None
            else (
                ()
                if env_direct_variable is not None
                else ((source_base_text,) if context_resolved_variable is not None else None)
            )
        )
        effect_local_context = None
    else:
        if parent_context is not None:
            resolved_var, resolved_field_path, resolved_decl_path, _display = parent_context.resolve_variable(
                full_source
            )
            context_resolved_variable = resolved_var
            context_resolved_field_path = resolved_field_path
            context_resolved_decl_path = tuple(resolved_decl_path)
        if env_direct_variable is not None:
            source_variable = env_direct_variable
            source_field_path = source_field
            source_decl_path = parent_path_key
        elif context_resolved_variable is not None:
            source_variable = context_resolved_variable
            source_field_path = context_resolved_field_path
            source_decl_path = context_resolved_decl_path
        else:
            source_variable = lookup_global(source_base_text)
            source_field_path = source_field
            source_decl_path = parent_path_key
        context_env_variable = None if parent_context is None else parent_context.env.get(source_base)
        if parent_context is not None and context_env_variable is not None:
            effect_variable = context_env_variable
            effect_decl_path = None
            effect_local_context = parent_context
        elif context_resolved_variable is not None:
            effect_variable = context_resolved_variable
            effect_decl_path = context_resolved_decl_path
            effect_local_context = None
        elif parent_context is None and source_variable is not None:
            effect_variable = source_variable
            effect_decl_path = (source_base,)
            effect_local_context = None
        else:
            effect_variable = None
            effect_decl_path = None
            effect_local_context = None
    return ResolvedMappingEntry(
        mapping=mapping,
        full_source_name=full_source,
        target_name=target_name,
        context_resolved_variable=context_resolved_variable,
        context_resolved_field_path=context_resolved_field_path,
        context_resolved_decl_path=context_resolved_decl_path,
        env_direct_variable=env_direct_variable if not mapping.is_source_global else None,
        source_variable=source_variable,
        source_field_path=source_field_path,
        source_decl_path=source_decl_path,
        nearest_field_path=source_field,
        effect_variable=effect_variable,
        effect_decl_path=effect_decl_path,
        effect_local_context=effect_local_context,
    )


def ordered_alias_links(links: Sequence[AliasLink]) -> Iterator[AliasLink]:
    """Yield alias links deepest first, so one pass reaches every ancestor.

    A link copies usage from its second variable (the mapped parameter) to its
    first (the mapping source). A link whose source is itself a mapped
    parameter must run after the links that fill that parameter; otherwise the
    outermost variable sees only the usage a shallower hop produced. Links that
    would revisit a variable in the same chain are skipped, which keeps
    recursive mappings finite.
    """

    indexed: list[AliasLink] = []
    by_parent: dict[int, list[AliasLink]] = {}
    seen_links: set[tuple[int, int, str]] = set()
    for link in links:
        # A self-link copies a declaration's usage onto itself, and repeated
        # instances of one module type build the same declaration link over and
        # over. Skip the no-op and keep one copy of each real link.
        if link[0] is link[1]:
            continue
        link_key = (id(link[0]), id(link[1]), link[2])
        if link_key in seen_links:
            continue
        seen_links.add(link_key)
        indexed.append(link)
        by_parent.setdefault(id(link[0]), []).append(link)

    settled: set[int] = set()
    visiting: set[int] = set()

    def _settle(variable: Variable) -> Iterator[AliasLink]:
        variable_id = id(variable)
        if variable_id in visiting or variable_id in settled:
            return
        visiting.add(variable_id)
        try:
            for link in by_parent.get(variable_id, ()):
                yield from _settle(link[1])
                yield link
        finally:
            visiting.discard(variable_id)
        settled.add(variable_id)

    for link in indexed:
        yield from _settle(link[0])


__all__ = [
    "AliasLink",
    "AliasLinks",
    "LookupGlobalVariableFn",
    "ResolvedMappingEntry",
    "mapping_source_ref",
    "mapping_target_ref",
    "ordered_alias_links",
    "resolve_mapping_entry",
    "var_ref_text",
]

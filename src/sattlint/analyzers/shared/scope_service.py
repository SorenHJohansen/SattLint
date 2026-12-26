"""Shared scope-context and parameter-mapping construction for analyzers.

The parser owns lexical scopes, module instances, record lookup, and
``GLOBAL`` resolution. This service is the one analyzer-facing seam that turns
parser contexts into the scope shapes analyzers traverse, preserving explicit
display paths and ``GLOBAL`` field suffixes.
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, cast

from sattlint.parser_api import (
    BasePicture,
    ConcreteInstanceScopes,
    FrameModule,
    InstanceVariableResolution,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    SingleModule,
    Variable,
    VarRef,
)

from ...models.project_graph import ProjectGraph
from ...resolution import ContextBuilder, ScopeContext, decorate_segment, varname_base
from ...utils.casefolding import identifier_key

type ParamMappingValue = tuple[Variable, str, list[str], list[str]]


def resolve_global_source(
    context: ScopeContext,
    full_source: str,
) -> tuple[Variable | None, str, list[str], list[str]]:
    """Resolve a GLOBAL-mapped source against the surrounding declarations.

    A GLOBAL source names the declaration directly, so parameter mappings in
    between are skipped. The field suffix after the declared name stays part of
    the mapping so a field write resolves to that field.
    """
    base, _, field_prefix = full_source.partition(".")
    variable, decl_path, decl_display_path = context.resolve_global_name(base)
    return variable, field_prefix, decl_path, decl_display_path


def resolve_variable_in_scope(
    context: ScopeContext,
    full_name: str,
) -> tuple[Variable | None, str, list[str], list[str]]:
    """Resolve a reference's root declaration and keep its field suffix.

    A dotted reference resolves to one root declaration plus a field path.
    Resolving only the root avoids rebuilding record field paths in the shared
    scope adapter; the state keys and record field lookups fold every field
    name, so the written suffix is equivalent to the canonical path.
    """
    base, separator, field = full_name.partition(".")
    if not separator:
        return context.resolve_variable(full_name)
    variable, field_path, decl_path, display_path = context.resolve_variable(base)
    suffix = f"{field_path}.{field}" if field_path else field
    return variable, suffix, decl_path, display_path


def build_parameter_mappings(
    mappings: Sequence[ParameterMapping],
    parent_context: ScopeContext,
) -> dict[str, ParamMappingValue]:
    """Build concrete parameter mappings, preserving GLOBAL sources and fields."""
    resolved: dict[str, ParamMappingValue] = {}
    for mapping in mappings:
        target_name = varname_base(mapping.target)
        if not target_name:
            continue
        source = cast(VarRef | str | None, mapping.source)
        if isinstance(source, VarRef):
            full_source = source.name
        elif isinstance(source, str):
            full_source = source
        else:
            continue
        if mapping.is_source_global:
            source_var, field_prefix, decl_path, decl_display_path = resolve_global_source(
                parent_context,
                str(full_source),
            )
        else:
            source_var, field_prefix, decl_path, decl_display_path = parent_context.resolve_variable(str(full_source))
        if source_var is None:
            continue
        resolved[identifier_key(target_name)] = (
            source_var,
            field_prefix,
            decl_path,
            decl_display_path,
        )
    return resolved


def decorated_typedef_root_display_path(path: Sequence[str]) -> list[str]:
    return [decorate_segment(path[0], "BP"), decorate_segment(path[1], "TD")]


class TypedefRootContextHost(Protocol):
    context_builder: ContextBuilder
    _contexts_by_module_path: dict[tuple[str, ...], ScopeContext]


def build_typedef_root_context(
    host: TypedefRootContextHost,
    moduletype: ModuleTypeDef,
    path: list[str],
    *,
    display_module_path: Sequence[str] | None = None,
) -> ScopeContext:
    display_path = (
        list(display_module_path) if display_module_path is not None else decorated_typedef_root_display_path(path)
    )
    context = host.context_builder.build_typedef_declaration(
        moduletype,
        path.copy(),
        display_path,
    )
    host._contexts_by_module_path[tuple(path)] = context
    return context


class AnalysisScopeService:
    """One shared scope and parameter-mapping construction service."""

    def __init__(
        self,
        base_picture: BasePicture,
        *,
        context_builder: ContextBuilder | None = None,
        graph: ProjectGraph | None = None,
    ) -> None:
        self.bp = base_picture
        self.context_builder = (
            context_builder if context_builder is not None else ContextBuilder(base_picture, graph=graph)
        )

    def instance_scopes(self) -> ConcreteInstanceScopes:
        """Parser-owned concrete instance scopes for this target."""
        return self.context_builder.session.instance_scopes()

    def resolve_instance_variable(
        self,
        instance_path: Sequence[str],
        source: object,
    ) -> InstanceVariableResolution:
        """Resolve a reference through the parser's concrete instance scopes."""
        return self.context_builder.session.resolve_instance_variable(instance_path, source)

    def build_root(self) -> ScopeContext:
        return self.context_builder.build_for_basepicture()

    def build_single(
        self,
        mod: SingleModule,
        parent_context: ScopeContext,
        module_path: list[str],
        *,
        display_module_path: Sequence[str] | None = None,
    ) -> ScopeContext:
        display = list(module_path) if display_module_path is None else list(display_module_path)
        return self.context_builder.build_for_single(mod, parent_context, module_path, display)

    def build_frame(
        self,
        frame: FrameModule,
        parent_context: ScopeContext,
        module_path: list[str],
        *,
        display_module_path: Sequence[str] | None = None,
    ) -> ScopeContext:
        display = list(module_path) if display_module_path is None else list(display_module_path)
        return self.context_builder.build_for_frame(frame, parent_context, module_path, display)

    def build_typedef_instance(
        self,
        moduletype: ModuleTypeDef,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext,
        module_path: list[str],
        *,
        display_module_path: Sequence[str] | None = None,
    ) -> ScopeContext:
        display = list(module_path) if display_module_path is None else list(display_module_path)
        return self.context_builder.build_for_typedef(
            moduletype,
            instance,
            parent_context,
            module_path=module_path,
            display_module_path=display,
        )

    def build_typedef_declaration(
        self,
        moduletype: ModuleTypeDef,
        module_path: list[str],
        *,
        display_module_path: Sequence[str] | None = None,
    ) -> ScopeContext:
        display = list(module_path) if display_module_path is None else list(display_module_path)
        return self.context_builder.build_typedef_declaration(moduletype, module_path, display)

    def parameter_mappings(
        self,
        mappings: Sequence[ParameterMapping],
        parent_context: ScopeContext,
    ) -> dict[str, ParamMappingValue]:
        return build_parameter_mappings(mappings, parent_context)


__all__ = [
    "AnalysisScopeService",
    "ParamMappingValue",
    "TypedefRootContextHost",
    "build_parameter_mappings",
    "build_typedef_root_context",
    "decorated_typedef_root_display_path",
    "resolve_global_source",
    "resolve_variable_in_scope",
]

from __future__ import annotations

# pyright: reportPrivateUsage=false
from typing import Protocol, cast

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    SingleModule,
    Variable,
    VarRef,
)

from ..resolution import ScopeContext, SemanticSession, build_frame_scope, varname_base
from ..utils.casefolding import identifier_key
from .shared.variable_utils import matches_root_origin


class _DependencyUsageScopeState(Protocol):
    bp: BasePicture
    _analyzed_target_is_library: bool
    _unavailable_libraries: set[str]
    _moduleparameter_keys_by_context: dict[int, set[str]]

    def _walk_module_code(
        self,
        modulecode: ModuleCode | None,
        context: ScopeContext,
        module_path: list[str],
    ) -> None: ...

    def _walk_modules(
        self,
        children: list[SingleModule | FrameModule | ModuleTypeInstance],
        parent_context: ScopeContext,
        parent_path: list[str],
    ) -> None: ...

    def _walk_typedef(
        self,
        moduletype: ModuleTypeDef,
        context: ScopeContext,
        module_path: list[str],
    ) -> None: ...

    def _build_scope_context(
        self,
        variables: list[Variable],
        *,
        moduleparameters: list[Variable] | None,
        param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]],
        module_path: list[str],
        current_library: str | None,
        parent_context: ScopeContext | None,
        current_file: str | None = None,
    ) -> ScopeContext: ...

    def _build_parameter_mappings(
        self,
        mappings: list[ParameterMapping],
        parent_context: ScopeContext,
    ) -> dict[str, tuple[Variable, str, list[str], list[str]]]: ...

    def _walk_moduletype_instance(
        self,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext,
        child_path: list[str],
    ) -> None: ...

    def _is_from_root_origin(
        self,
        origin_file: str | None,
        origin_lib: str | None = None,
    ) -> bool: ...


class DependencyUsageScopeSupportMixin:
    def _iter_root_typedefs(self: _DependencyUsageScopeState) -> list[ModuleTypeDef]:
        return [
            moduletype
            for moduletype in (self.bp.moduletype_defs or [])
            if self._is_from_root_origin(
                getattr(moduletype, "origin_file", None),
                getattr(moduletype, "origin_lib", None),
            )
        ]

    def _build_scope_context(
        self: _DependencyUsageScopeState,
        variables: list[Variable],
        *,
        moduleparameters: list[Variable] | None,
        param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]],
        module_path: list[str],
        current_library: str | None,
        parent_context: ScopeContext | None,
        current_file: str | None = None,
    ) -> ScopeContext:
        context = ScopeContext(
            env={identifier_key(variable.name): variable for variable in variables},
            param_mappings=param_mappings,
            module_path=module_path.copy(),
            display_module_path=module_path.copy(),
            current_library=current_library,
            current_file=current_file,
            parent_context=parent_context,
        )
        self._moduleparameter_keys_by_context[id(context)] = {
            identifier_key(variable.name) for variable in (moduleparameters or [])
        }
        return context

    def _build_parameter_mappings(
        self: _DependencyUsageScopeState,
        mappings: list[ParameterMapping],
        parent_context: ScopeContext,
    ) -> dict[str, tuple[Variable, str, list[str], list[str]]]:
        resolved: dict[str, tuple[Variable, str, list[str], list[str]]] = {}
        for mapping in mappings:
            if mapping.is_source_global:
                continue
            target_name = varname_base(mapping.target)
            if not target_name:  # pragma: no cover - a mapping always names a target
                continue
            source = mapping.source
            if not isinstance(source, VarRef):
                continue
            full_source = source.name
            source_var, field_prefix, decl_path, decl_display_path = parent_context.resolve_variable(full_source)
            if source_var is None:
                continue
            resolved[identifier_key(target_name)] = (
                source_var,
                field_prefix,
                decl_path,
                decl_display_path,
            )
        return resolved

    def _walk_modules(
        self: _DependencyUsageScopeState,
        children: list[SingleModule | FrameModule | ModuleTypeInstance],
        parent_context: ScopeContext,
        parent_path: list[str],
    ) -> None:
        for child in children:
            child_path = [*parent_path, child.header.name]
            if isinstance(child, SingleModule):
                child_context = self._build_scope_context(
                    [*(child.moduleparameters or []), *(child.localvariables or [])],
                    moduleparameters=child.moduleparameters or [],
                    param_mappings=self._build_parameter_mappings(child.parametermappings or [], parent_context),
                    module_path=child_path,
                    current_library=parent_context.current_library,
                    parent_context=parent_context,
                    current_file=getattr(parent_context, "current_file", None),
                )
                self._walk_module_code(child.modulecode, child_context, child_path)
                self._walk_modules(child.submodules or [], child_context, child_path)
                continue

            if isinstance(child, FrameModule):
                frame_context = build_frame_scope(
                    child,
                    parent_context,
                    child_path,
                    child_path.copy(),
                )
                self._moduleparameter_keys_by_context[id(frame_context)] = set(frame_context.moduleparameter_keys)
                self._walk_module_code(child.modulecode, frame_context, child_path)
                self._walk_modules(child.submodules or [], frame_context, child_path)
                continue

            self._walk_moduletype_instance(child, parent_context, child_path)

    def _walk_moduletype_instance(
        self: _DependencyUsageScopeState,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext,
        child_path: list[str],
    ) -> None:
        builder = getattr(self, "context_builder", None)
        if builder is not None:
            moduletype = builder.resolve_moduletype(
                instance.moduletype_name,
                current_library=parent_context.current_library,
                current_file=getattr(parent_context, "current_file", None),
            )
        else:
            session = cast(SemanticSession | None, getattr(self, "_semantic_session", None))
            if session is None:
                session = SemanticSession(self.bp)
                object.__setattr__(self, "_semantic_session", session)
            moduletype = session.resolve_moduletype(
                instance.moduletype_name,
                current_library=parent_context.current_library,
                current_file=getattr(parent_context, "current_file", None),
            ).moduletype
        if moduletype is None:
            return

        if not self._is_from_root_origin(
            getattr(moduletype, "origin_file", None),
            getattr(moduletype, "origin_lib", None),
        ):
            return

        typedef_context = self._build_scope_context(
            [*(moduletype.moduleparameters or []), *(moduletype.localvariables or [])],
            moduleparameters=moduletype.moduleparameters or [],
            param_mappings=self._build_parameter_mappings(instance.parametermappings or [], parent_context),
            module_path=child_path,
            current_library=moduletype.origin_lib or parent_context.current_library,
            parent_context=parent_context,
            current_file=moduletype.origin_file or parent_context.current_file,
        )
        self._walk_typedef(moduletype, typedef_context, child_path)

    def _is_from_root_origin(
        self: _DependencyUsageScopeState,
        origin_file: str | None,
        origin_lib: str | None = None,
    ) -> bool:
        return matches_root_origin(
            origin_file,
            getattr(self.bp, "origin_file", None),
            analyzed_target_is_library=self._analyzed_target_is_library,
            origin_lib=origin_lib,
            root_origin_lib=getattr(self.bp, "origin_lib", None),
        )


__all__ = ["DependencyUsageScopeSupportMixin"]

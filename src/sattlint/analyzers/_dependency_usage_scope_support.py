from __future__ import annotations

# pyright: reportPrivateUsage=false
from typing import Protocol

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
)

from ..resolution import ContextBuilder, ScopeContext
from .shared.variable_utils import matches_root_origin


class _DependencyUsageScopeState(Protocol):
    bp: BasePicture
    _analyzed_target_is_library: bool
    _unavailable_libraries: set[str]
    context_builder: ContextBuilder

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

    def _walk_modules(
        self: _DependencyUsageScopeState,
        children: list[SingleModule | FrameModule | ModuleTypeInstance],
        parent_context: ScopeContext,
        parent_path: list[str],
    ) -> None:
        for child in children:
            child_path = [*parent_path, child.header.name]
            if isinstance(child, SingleModule):
                child_context = self.context_builder.build_for_single(
                    child,
                    parent_context,
                    child_path,
                    child_path.copy(),
                )
                self._walk_module_code(child.modulecode, child_context, child_path)
                self._walk_modules(child.submodules or [], child_context, child_path)
                continue

            if isinstance(child, FrameModule):
                frame_context = self.context_builder.build_for_frame(
                    child,
                    parent_context,
                    child_path,
                    child_path.copy(),
                )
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
        moduletype = self.context_builder.resolve_moduletype(
            instance.moduletype_name,
            current_library=parent_context.current_library,
            current_file=parent_context.current_file,
        )
        if moduletype is None:
            return

        if not self._is_from_root_origin(
            getattr(moduletype, "origin_file", None),
            getattr(moduletype, "origin_lib", None),
        ):
            return

        typedef_context = self.context_builder.build_for_typedef(
            moduletype,
            instance,
            parent_context,
            module_path=child_path,
            display_module_path=child_path.copy(),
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

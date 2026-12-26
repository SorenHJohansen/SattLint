# pyright: reportPrivateUsage=false
# Module helpers read analyzer-private seams by design.
from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Protocol, cast

from sattlint.parser_api import (
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    SingleModule,
    Variable,
    VarRef,
)

from ...resolution import ScopeContext
from ...utils.casefolding import identifier_key
from ..shared.scope_service import (
    AnalysisScopeService,
    build_parameter_mappings,
    resolve_variable_in_scope,
)
from ._dataflow_common import StateMap

if TYPE_CHECKING:
    from . import DataflowAnalyzer


# A Protocol base lets each method annotate ``self`` with the concrete analyzer.
class DataflowScopeSupportMixin(Protocol):
    def _child_mapped_source_keys(
        self: DataflowAnalyzer,
        children: Iterable[SingleModule | FrameModule | ModuleTypeInstance],
        context: ScopeContext,
    ) -> set[tuple[str, ...]]:
        """Symbol keys a direct child can write through its parameter mappings."""
        keys: set[tuple[str, ...]] = set()
        for child in children:
            mappings = cast(list[ParameterMapping], getattr(child, "parametermappings", None) or [])
            for mapping in mappings:
                if mapping.is_source_global:
                    continue
                source = mapping.source
                if isinstance(source, VarRef):
                    full_source = source.name
                else:
                    continue
                if not full_source:
                    continue
                variable, field_path, decl_path, _display_path = resolve_variable_in_scope(context, full_source)
                if variable is None:
                    continue
                keys.add(self._state_key(decl_path, variable.name, field_path))
        return keys

    def _mapped_source_keys_for_scope(
        self: DataflowAnalyzer,
        context: ScopeContext,
    ) -> frozenset[tuple[str, ...]]:
        """Resolve a scope's child mapping roots once, only when a scan uses them."""
        cached = self._mapped_source_keys_cache.get(context)
        if cached is not None:
            return cached
        keys = set(context.submodule_mapped_source_keys)
        keys.update(self._child_mapped_source_keys(self._scope_children.get(context, ()), context))
        mapped = frozenset(keys)
        context.submodule_mapped_source_keys.update(mapped)
        self._mapped_source_keys_cache[context] = mapped
        return mapped

    def _iter_root_typedefs(self: DataflowAnalyzer) -> list[ModuleTypeDef]:
        moduletype_defs = cast(list[ModuleTypeDef] | None, getattr(self.bp, "moduletype_defs", None))
        return [
            moduletype
            for moduletype in (moduletype_defs or [])
            if self._is_from_root_origin(
                getattr(moduletype, "origin_file", None),
                getattr(moduletype, "origin_lib", None),
            )
        ]

    def _finish_scope_context(
        self: DataflowAnalyzer,
        context: ScopeContext,
        *,
        variables: list[Variable],
        moduleparameter_keys: frozenset[str],
        param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]],
        children: Iterable[SingleModule | FrameModule | ModuleTypeInstance] = (),
    ) -> ScopeContext:
        self._scope_children[context] = tuple(children)
        if self._analyzed_target_is_library:
            mapped_names = param_mappings.keys()
            self._unmapped_interface_parameter_ids.update(
                id(variable)
                for variable in variables
                if identifier_key(variable.name) in moduleparameter_keys
                and identifier_key(variable.name) not in mapped_names
            )
        return context

    def _build_root_scope_context(self: DataflowAnalyzer) -> ScopeContext:
        variables = list(self.bp.localvariables or [])
        scope_service = AnalysisScopeService(self.bp, context_builder=self.context_builder)
        context = scope_service.build_root()
        return self._finish_scope_context(
            context,
            variables=variables,
            moduleparameter_keys=frozenset(
                identifier_key(variable.name) for variable in self.bp.moduleparameters or []
            ),
            param_mappings=context.param_mappings,
            children=self.bp.submodules or [],
        )

    def _build_typedef_seed(
        self: DataflowAnalyzer,
        moduletype: ModuleTypeDef,
        module_path: list[str],
    ) -> tuple[ScopeContext, StateMap]:
        variables = [*(moduletype.moduleparameters or []), *(moduletype.localvariables or [])]
        scope_service = AnalysisScopeService(self.bp, context_builder=self.context_builder)
        context = scope_service.build_typedef_declaration(moduletype, module_path)
        context = self._finish_scope_context(
            context,
            variables=variables,
            moduleparameter_keys=frozenset(
                identifier_key(variable.name) for variable in moduletype.moduleparameters or []
            ),
            param_mappings=context.param_mappings,
            children=moduletype.submodules or [],
        )
        return context, self._seed_state({}, module_path, variables)

    def _build_frame_context(
        self: DataflowAnalyzer,
        frame: FrameModule,
        parent_context: ScopeContext,
        module_path: list[str],
    ) -> ScopeContext:
        """Build the scope of a frame module over its parent scope.

        A frame declares its own parameters and locals but maps no parameters
        of its own, and names it does not declare fall through to the parent.
        """
        variables = [*(frame.moduleparameters or []), *(frame.localvariables or [])]
        scope_service = AnalysisScopeService(self.bp, context_builder=self.context_builder)
        context = scope_service.build_frame(frame, parent_context, module_path)
        return self._finish_scope_context(
            context,
            variables=variables,
            moduleparameter_keys=frozenset(identifier_key(variable.name) for variable in frame.moduleparameters or []),
            param_mappings=context.param_mappings,
            children=frame.submodules or [],
        )

    def _build_single_context(
        self: DataflowAnalyzer,
        mod: SingleModule,
        parent_context: ScopeContext,
        module_path: list[str],
    ) -> ScopeContext:
        variables = [*(mod.moduleparameters or []), *(mod.localvariables or [])]
        scope_service = AnalysisScopeService(self.bp, context_builder=self.context_builder)
        context = scope_service.build_single(mod, parent_context, module_path)
        return self._finish_scope_context(
            context,
            variables=variables,
            moduleparameter_keys=frozenset(identifier_key(variable.name) for variable in mod.moduleparameters or []),
            param_mappings=context.param_mappings,
            children=mod.submodules or [],
        )

    def _build_typedef_context(
        self: DataflowAnalyzer,
        moduletype: ModuleTypeDef,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext,
        module_path: list[str],
    ) -> ScopeContext:
        variables = [*(moduletype.moduleparameters or []), *(moduletype.localvariables or [])]
        scope_service = AnalysisScopeService(self.bp, context_builder=self.context_builder)
        context = scope_service.build_typedef_instance(
            moduletype,
            instance,
            parent_context,
            module_path,
        )
        return self._finish_scope_context(
            context,
            variables=variables,
            moduleparameter_keys=frozenset(
                identifier_key(variable.name) for variable in moduletype.moduleparameters or []
            ),
            param_mappings=context.param_mappings,
            children=moduletype.submodules or [],
        )

    def _build_parameter_mappings(
        self: DataflowAnalyzer,
        mappings: list[ParameterMapping],
        parent_context: ScopeContext,
    ) -> dict[str, tuple[Variable, str, list[str], list[str]]]:
        return build_parameter_mappings(mappings, parent_context)


__all__ = ["DataflowScopeSupportMixin"]

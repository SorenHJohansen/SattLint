"""Builder for ScopeContexts with variable resolution and symbol registration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sattlint.parser_api import BasePicture, FrameModule, ModuleTypeInstance, SingleModule, Variable

from ..models._variable_issues import VariableIssue
from ..utils.casefolding import casefold_key, identifier_key
from ._alias_utils import varname_base, varname_full
from ._moduletype_resolution import resolve_moduletype_def_strict
from .paths import decorate_segment
from .scope import ScopeContext
from .symbol_table import SymbolKind

if TYPE_CHECKING:
    from sattlint.parser_api import ModuleTypeDef

    from .symbol_table import CanonicalSymbolTable
    from .type_graph import TypeGraph


@dataclass(frozen=True)
class _TypedefContextTemplate:
    env: dict[str, Variable]
    moduleparameter_keys: frozenset[str]
    param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]]


def build_frame_scope(
    frame: FrameModule,
    parent_context: ScopeContext,
    module_path: list[str],
    display_module_path: list[str],
) -> ScopeContext:
    """Return the scope shared by every frame-module consumer.

    A frame declares its own parameters and locals like any other module but
    has no parameter mappings of its own. References the frame cannot resolve
    fall through to the parent scope.
    """
    params = list(frame.moduleparameters or [])
    locals_ = list(frame.localvariables or [])
    env: dict[str, Variable] = {}
    for variable in params:
        env[identifier_key(variable.name)] = variable
    for variable in locals_:
        env[identifier_key(variable.name)] = variable

    return ScopeContext(
        env=env,
        param_mappings={},
        module_path=module_path,
        display_module_path=display_module_path,
        moduleparameter_keys=frozenset(identifier_key(variable.name) for variable in params),
        current_library=parent_context.current_library,
        current_file=parent_context.current_file,
        parent_context=parent_context,
    )


def find_var_in_scope(bp: BasePicture, instance_path: list[str], var_name: str) -> Variable | None:
    return ContextBuilder.resolve_variable_in_scope(bp, instance_path, var_name)


class ContextBuilder:
    def __init__(
        self,
        base_picture: BasePicture,
        symbol_table: CanonicalSymbolTable,
        type_graph: TypeGraph,
        issues: list[VariableIssue],
        global_lookup_fn: Callable[[str | None], Variable | None],
        root_library: str | None = None,
    ):
        self.bp = base_picture
        self.symbol_table = symbol_table
        self.type_graph = type_graph
        self.issues = issues
        self.global_lookup_fn = global_lookup_fn
        self.root_library = root_library if root_library is not None else getattr(base_picture, "origin_lib", None)
        self._typedef_context_cache: dict[tuple[object, ...], _TypedefContextTemplate] = {}
        self._typedef_static_env_cache: dict[int, tuple[ModuleTypeDef, dict[str, Variable], frozenset[str]]] = {}
        self._typedef_mapping_signature_cache: dict[int, tuple[ModuleTypeInstance, tuple[tuple[str, ...], ...]]] = {}

    def _typedef_static_env(self, moduletype: ModuleTypeDef) -> tuple[dict[str, Variable], frozenset[str]]:
        cached = self._typedef_static_env_cache.get(id(moduletype))
        if cached is not None:
            return cached[1], cached[2]
        params = list(moduletype.moduleparameters or [])
        env: dict[str, Variable] = {}
        for variable in params:
            env[identifier_key(variable.name)] = variable
        for variable in moduletype.localvariables or []:
            env[identifier_key(variable.name)] = variable
        parameter_keys = frozenset(identifier_key(variable.name) for variable in params)
        self._typedef_static_env_cache[id(moduletype)] = (moduletype, env, parameter_keys)
        return env, parameter_keys

    def _typedef_mapping_signature(self, instance: ModuleTypeInstance) -> tuple[tuple[str, ...], ...]:
        cached = self._typedef_mapping_signature_cache.get(id(instance))
        if cached is not None:
            return cached[1]
        signature: list[tuple[str, ...]] = []
        for parameter_mapping in instance.parametermappings or []:
            signature.append(
                (
                    identifier_key(varname_full(parameter_mapping.target) or ""),
                    casefold_key(parameter_mapping.source_type or ""),
                    identifier_key(varname_full(parameter_mapping.source) or ""),
                    "1" if parameter_mapping.is_source_global else "0",
                    "1" if parameter_mapping.is_duration else "0",
                    ""
                    if parameter_mapping.source_literal is None
                    else casefold_key(str(parameter_mapping.source_literal)),
                )
            )
        result = tuple(signature)
        self._typedef_mapping_signature_cache[id(instance)] = (instance, result)
        return result

    def _typedef_context_cache_key(
        self,
        moduletype: ModuleTypeDef,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext | None,
    ) -> tuple[object, ...]:
        parent_key = (
            () if parent_context is None else tuple(identifier_key(segment) for segment in parent_context.module_path)
        )
        return (
            identifier_key(moduletype.name),
            parent_key,
            self._typedef_mapping_signature(instance),
            None
            if parent_context is None
            else identifier_key(parent_context.current_library)
            if parent_context.current_library
            else None,
        )

    @staticmethod
    def resolve_variable_in_scope(
        base_picture: BasePicture,
        instance_path: list[str],
        var_name: str,
        *,
        root_library: str | None = None,
    ) -> Variable | None:
        if not var_name:
            return None

        context = ScopeContext(
            env={identifier_key(variable.name): variable for variable in base_picture.localvariables or []},
            param_mappings={},
            module_path=[base_picture.header.name],
            display_module_path=[decorate_segment(base_picture.header.name, "BP")],
            current_library=root_library if root_library is not None else getattr(base_picture, "origin_lib", None),
            parent_context=None,
        )
        if not instance_path:
            return context.resolve_global_name(var_name)[0]

        raw_segments = list(instance_path)
        if raw_segments and identifier_key(raw_segments[0]) == identifier_key(base_picture.header.name):
            raw_segments = raw_segments[1:]

        current_node: BasePicture | SingleModule | FrameModule | ModuleTypeDef = base_picture
        for segment in raw_segments[:-1]:
            child = ContextBuilder._find_child_node(base_picture, current_node, segment, context.current_library)
            if child is None:
                return None

            if isinstance(child, SingleModule):
                context = ScopeContext(
                    env={
                        identifier_key(variable.name): variable
                        for variable in [*list(child.moduleparameters or []), *list(child.localvariables or [])]
                    },
                    param_mappings={},
                    module_path=[*context.module_path, child.header.name],
                    display_module_path=[*context.display_module_path, decorate_segment(child.header.name, "SM")],
                    moduleparameter_keys=frozenset(
                        identifier_key(variable.name) for variable in child.moduleparameters or []
                    ),
                    current_library=context.current_library,
                    parent_context=context,
                )
                current_node = child
                continue

            if isinstance(child, FrameModule):
                current_node = child
                continue

            typedef = ContextBuilder._resolve_instance_typedef(
                base_picture, child, context.current_library, current_file=context.current_file
            )
            if typedef is None:
                return None
            context = ScopeContext(
                env={
                    identifier_key(variable.name): variable
                    for variable in [*list(typedef.moduleparameters or []), *list(typedef.localvariables or [])]
                },
                param_mappings={},
                module_path=[*context.module_path, child.header.name],
                display_module_path=[
                    *context.display_module_path,
                    decorate_segment(child.header.name, "MT", child.moduletype_name),
                ],
                moduleparameter_keys=frozenset(
                    identifier_key(variable.name) for variable in typedef.moduleparameters or []
                ),
                current_library=typedef.origin_lib or context.current_library,
                current_file=typedef.origin_file or context.current_file,
                parent_context=context,
            )
            current_node = typedef

        return context.resolve_global_name(var_name)[0]

    @staticmethod
    def _find_child_node(
        base_picture: BasePicture,
        current_node: BasePicture | SingleModule | FrameModule | ModuleTypeDef,
        segment: str,
        current_library: str | None,
    ) -> SingleModule | FrameModule | ModuleTypeInstance | None:
        children = list(current_node.submodules or [])
        wanted = identifier_key(segment)
        for child in children:
            if identifier_key(child.header.name) == wanted:
                return child
        return None

    @staticmethod
    def _resolve_instance_typedef(
        base_picture: BasePicture,
        instance: ModuleTypeInstance,
        current_library: str | None,
        *,
        current_file: str | None = None,
    ) -> ModuleTypeDef | None:
        try:
            return resolve_moduletype_def_strict(
                base_picture,
                instance.moduletype_name,
                current_library=current_library,
                current_file=current_file,
                respect_privacy=False,
            )
        except ValueError:
            return None

    def _register_typedef_variables(
        self,
        moduletype: ModuleTypeDef,
        module_path: list[str],
        library: str | None,
    ) -> None:
        for variable in moduletype.moduleparameters or []:
            self.symbol_table.add_variable_root(
                module_path=module_path,
                var=variable,
                kind=SymbolKind.PARAMETER,
                type_graph=self.type_graph,
                library=library,
            )
        for variable in moduletype.localvariables or []:
            self.symbol_table.add_variable_root(
                module_path=module_path,
                var=variable,
                kind=SymbolKind.LOCAL,
                type_graph=self.type_graph,
                library=library,
            )

    def _build_typedef_context_template(
        self,
        moduletype: ModuleTypeDef,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext | None,
    ) -> _TypedefContextTemplate:
        env, parameter_keys = self._typedef_static_env(moduletype)

        param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]] = {}
        for parameter_mapping in instance.parametermappings or []:
            target_name = varname_base(parameter_mapping.target)
            if not target_name:
                continue
            target_key = identifier_key(target_name)

            if target_key not in parameter_keys:
                continue

            if parameter_mapping.is_source_global:
                continue

            if parent_context is None:
                continue

            full_source = varname_full(parameter_mapping.source)
            if not full_source:
                continue

            source_var, source_field_prefix, source_decl_path, source_decl_display_path = (
                parent_context.resolve_variable(full_source)
            )
            if source_var:
                param_mappings[target_key] = (
                    source_var,
                    source_field_prefix,
                    source_decl_path,
                    source_decl_display_path,
                )

        return _TypedefContextTemplate(
            env=env,
            moduleparameter_keys=parameter_keys,
            param_mappings=param_mappings,
        )

    def build_for_basepicture(self) -> ScopeContext:
        """Build root scope context for BasePicture.

        Root programs may declare ``MODULEPARAMETERS`` alongside locals; both
        resolve in the root scope, and parameters keep their parameter
        classification for contract-value handling.
        """
        params = list(self.bp.moduleparameters or [])
        locals_ = list(self.bp.localvariables or [])
        env: dict[str, Variable] = {}
        for variable in params:
            env[identifier_key(variable.name)] = variable
        for variable in locals_:
            env[identifier_key(variable.name)] = variable

        module_path = [self.bp.header.name]
        display_path = [decorate_segment(self.bp.header.name, "BP")]

        for variable in params:
            self.symbol_table.add_variable_root(
                module_path=module_path,
                var=variable,
                kind=SymbolKind.PARAMETER,
                type_graph=self.type_graph,
                library=self.root_library,
            )
        for variable in locals_:
            self.symbol_table.add_variable_root(
                module_path=module_path,
                var=variable,
                kind=SymbolKind.LOCAL,
                type_graph=self.type_graph,
                library=self.root_library,
            )

        return ScopeContext(
            env=env,
            param_mappings={},
            module_path=module_path,
            display_module_path=display_path,
            moduleparameter_keys=frozenset(identifier_key(variable.name) for variable in params),
            current_library=self.root_library,
            current_file=self.bp.origin_file,
            parent_context=None,
        )

    def build_for_single(
        self,
        mod: SingleModule,
        parent_context: ScopeContext,
        module_path: list[str],
        display_module_path: list[str],
    ) -> ScopeContext:
        """Build scope context with parameter mapping resolution."""
        env: dict[str, Variable] = {}

        params = list(mod.moduleparameters or [])
        locals_ = list(mod.localvariables or [])

        param_keys = {identifier_key(variable.name): variable for variable in params}

        for variable in params:
            env[identifier_key(variable.name)] = variable
            self.symbol_table.add_variable_root(
                module_path=module_path,
                var=variable,
                kind=SymbolKind.PARAMETER,
                type_graph=self.type_graph,
                library=parent_context.current_library,
            )
        for variable in locals_:
            env[identifier_key(variable.name)] = variable
            self.symbol_table.add_variable_root(
                module_path=module_path,
                var=variable,
                kind=SymbolKind.LOCAL,
                type_graph=self.type_graph,
                library=parent_context.current_library,
            )

        param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]] = {}

        for parameter_mapping in mod.parametermappings or []:
            target_name = varname_base(parameter_mapping.target)
            if not target_name:
                continue
            target_key = identifier_key(target_name)

            if target_key not in param_keys:
                continue

            if parameter_mapping.is_source_global:
                continue

            full_source = varname_full(parameter_mapping.source)
            if not full_source:
                continue

            source_var, source_field_prefix, source_decl_path, source_decl_display_path = (
                parent_context.resolve_variable(full_source)
            )

            if source_var:
                param_mappings[target_key] = (
                    source_var,
                    source_field_prefix,
                    source_decl_path,
                    source_decl_display_path,
                )

        return ScopeContext(
            env=env,
            param_mappings=param_mappings,
            module_path=module_path,
            display_module_path=display_module_path,
            moduleparameter_keys=frozenset(param_keys.keys()),
            current_library=parent_context.current_library,
            current_file=parent_context.current_file,
            parent_context=parent_context,
        )

    def build_for_frame(
        self,
        frame: FrameModule,
        parent_context: ScopeContext,
        module_path: list[str],
        display_module_path: list[str],
    ) -> ScopeContext:
        """Build the scope of a frame module and register its declarations."""
        for variable in frame.moduleparameters or []:
            self.symbol_table.add_variable_root(
                module_path=module_path,
                var=variable,
                kind=SymbolKind.PARAMETER,
                type_graph=self.type_graph,
                library=parent_context.current_library,
            )
        for variable in frame.localvariables or []:
            self.symbol_table.add_variable_root(
                module_path=module_path,
                var=variable,
                kind=SymbolKind.LOCAL,
                type_graph=self.type_graph,
                library=parent_context.current_library,
            )
        return build_frame_scope(frame, parent_context, module_path, display_module_path)

    def build_for_typedef(
        self,
        moduletype: ModuleTypeDef,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext | None = None,
        module_path: list[str] | None = None,
        display_module_path: list[str] | None = None,
    ) -> ScopeContext:
        """Build scope context for a typedef instance with parameter mappings."""
        module_path = module_path or []
        display_module_path = display_module_path or []

        cache_key = self._typedef_context_cache_key(moduletype, instance, parent_context)
        template = self._typedef_context_cache.get(cache_key)
        if template is None:
            template = self._build_typedef_context_template(moduletype, instance, parent_context)
            self._typedef_context_cache[cache_key] = template

        current_library = moduletype.origin_lib or (parent_context.current_library if parent_context else None)
        self._register_typedef_variables(moduletype, module_path, current_library)

        return ScopeContext(
            env=template.env,
            param_mappings=template.param_mappings,
            module_path=module_path,
            display_module_path=display_module_path,
            moduleparameter_keys=template.moduleparameter_keys,
            current_library=current_library,
            current_file=moduletype.origin_file or (parent_context.current_file if parent_context else None),
            parent_context=parent_context,
        )

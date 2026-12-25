"""Effect flow tracking and mapping resolution for variable usage analysis."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Protocol

from sattlint.parser_api import BasePicture, ParameterMapping, SLExpression, Variable
from sattlint.resolution import AccessKind, ScopeContext, decorate_segment, find_nearest_declaration, varname_base

from ...core.call_signatures import resolve_call_signature
from ...utils.casefolding import identifier_key
from ..shared._array_builtins import get_dynamic_array_builtin_spec
from ._variables_effect_sources import (
    collect_expression_effect_sources as _collect_expression_effect_sources,
)
from ._variables_effect_sources import (
    collect_function_input_effect_keys as _collect_function_input_effect_keys,
)
from ._variables_mapping_refs import (
    ResolvedMappingEntry,
)
from ._variables_mapping_refs import (
    mapping_source_ref as _mapping_source_ref,
)
from ._variables_mapping_refs import (
    mapping_target_ref as _mapping_target_ref,
)
from ._variables_mapping_refs import var_ref_text as _var_ref_text

_COPY_BUILTINS = frozenset({identifier_key("copyvariable"), identifier_key("copyvarnosort")})
_INIT_VARIABLE = identifier_key("initvariable")
_EFFECT_KEY_CACHE_LIMIT = 32768

type EffectKey = tuple[str, ...]
type LookupGlobalVariableFn = Callable[[str], Variable | None]
# Both callback aliases stay ``Any``: the tracker treats the path value as
# opaque and only passes it from ``canonical_path_fn`` to ``record_access_fn``.
# Callers may inject their own pair, so the value's type is theirs to choose.
type CanonicalPathFn = Callable[[list[str], Variable, str], Any]
type RecordAccessFn = Callable[[AccessKind, Any, ScopeContext, str], None]


class UsageRecorder(Protocol):
    def mark_read(self, module_path: list[str], *, ui: bool = False) -> None: ...

    def mark_ui_read(self, module_path: list[str]) -> None: ...

    def mark_written(self, module_path: list[str]) -> None: ...

    def mark_field_read(self, field_path: str, location: list[str], *, ui: bool = False) -> None: ...

    def mark_field_written(self, field_path: str, location: list[str]) -> None: ...


type GetUsageCallback = Callable[[Variable], UsageRecorder | None]


@dataclass(frozen=True, slots=True)
class MappingPropagation:
    """Inputs for propagating one parameter mapping into the parent scope.

    The child usage sets hold identifier keys of the child's formal parameters.
    A set that is ``None`` means the child usage is unknown, so that direction is
    not credited. Both contexts are optional because callers without a resolved
    scope fall back to the environment and the global index.
    """

    mapping: ParameterMapping
    child_used_reads: set[str] | None
    child_ui_reads: set[str] | None
    child_non_ui_reads: set[str] | None
    child_used_writes: set[str] | None
    parent_env: dict[str, Variable]
    parent_path: list[str]
    external_typename: str | None
    parent_context: ScopeContext | None = None
    child_context: ScopeContext | None = None
    source_resolution: ResolvedMappingEntry | None = None


class EffectFlowTracker:
    """Helper for tracking variable effect flows and mapping propagation."""

    def __init__(
        self,
        effect_flow_edges: dict[EffectKey, set[EffectKey]],
        effect_flow_display_names: dict[EffectKey, str],
        external_effect_sinks: set[EffectKey],
        effective_output_keys: set[EffectKey],
        lookup_global_variable_fn: LookupGlobalVariableFn,
        get_usage_fn: GetUsageCallback,
        canonical_path_fn: CanonicalPathFn,
        record_access_fn: RecordAccessFn,
        enabled: bool = True,
    ):
        """Initialize with references to analyzer's data structures and methods."""
        self.enabled = enabled
        self._effect_flow_edges = effect_flow_edges
        self._effect_flow_display_names = effect_flow_display_names
        self._external_effect_sinks = external_effect_sinks
        self._effective_output_keys = effective_output_keys
        self._lookup_global_variable: LookupGlobalVariableFn = lookup_global_variable_fn
        self._get_usage: GetUsageCallback = get_usage_fn
        self._canonical_path: CanonicalPathFn = canonical_path_fn
        self._record_access: RecordAccessFn = record_access_fn
        self._control_sources: list[set[EffectKey]] = []
        # Folded declaration paths repeat for every reference in the same
        # instance scope. Cache the folded segment tuple per path list object
        # and revalidate identity so an id cannot be reused by a new list.
        self._folded_path_cache: dict[int, tuple[list[str], tuple[str, ...]]] = {}
        self._resolved_effect_key_cache: dict[tuple[int, str], tuple[ScopeContext, EffectKey | None]] = {}
        self._variable_effect_key_cache: dict[tuple[int, tuple[str, ...]], tuple[Variable, EffectKey]] = {}
        # Effective output keys form a monotone reverse reachability closure
        # over edges that only grow during one run. Keep reverse adjacency and
        # extend the closure incrementally instead of rebuilding it for every
        # module type whose code is collected.
        self._incoming_edges: dict[EffectKey, set[EffectKey]] = defaultdict(set)
        self._edge_log: list[tuple[EffectKey, EffectKey]] = []
        self._processed_edge_count = 0
        self._effective_output_cache: set[EffectKey] = set()
        for source_key, target_keys in effect_flow_edges.items():
            for target_key in target_keys:
                self._incoming_edges[target_key].add(source_key)
                self._edge_log.append((source_key, target_key))

    def reset_effective_output_cache(self) -> None:
        """Clear the monotone closure after the owning analyzer resets its edges."""
        self._incoming_edges.clear()
        self._edge_log.clear()
        self._processed_edge_count = 0
        self._effective_output_cache.clear()
        self._folded_path_cache.clear()
        self._resolved_effect_key_cache.clear()
        self._variable_effect_key_cache.clear()
        self._control_sources.clear()

    def _folded_path_segments(self, decl_module_path: list[str]) -> tuple[str, ...]:
        cached = self._folded_path_cache.get(id(decl_module_path))
        if cached is not None:
            return cached[1]
        folded = tuple(identifier_key(segment) for segment in decl_module_path)
        self._folded_path_cache[id(decl_module_path)] = (decl_module_path, folded)
        return folded

    def effect_key_for_variable(
        self,
        variable: Variable,
        decl_module_path: list[str],
        *,
        folded_path: tuple[str, ...] | None = None,
    ) -> tuple[str, ...]:
        """Get the canonical effect key for a variable declaration."""
        resolved_path = self._folded_path_segments(decl_module_path) if folded_path is None else folded_path
        cache_key = (id(variable), resolved_path)
        cached = self._variable_effect_key_cache.get(cache_key)
        if cached is not None and cached[0] is variable:
            return cached[1]
        key = (*resolved_path, identifier_key(variable.name))
        if self.enabled and key not in self._effect_flow_display_names:
            self._effect_flow_display_names[key] = ".".join((*decl_module_path, variable.name))
        self._variable_effect_key_cache[cache_key] = (variable, key)
        return key

    def resolve_effect_key(
        self,
        full_ref: str,
        context: ScopeContext,
    ) -> tuple[str, ...] | None:
        """Resolve an effect key from a variable reference and context."""
        cache_key = (id(context), full_ref)
        cached = self._resolved_effect_key_cache.get(cache_key)
        if cached is not None:
            return cached[1]

        base_text = full_ref.partition(".")[0]
        result: EffectKey | None = None
        if base_text:
            local_var = context.env.get(identifier_key(base_text))
            if local_var is not None:
                result = self._declaration_effect_key(local_var, context)
        if result is None:
            variable, _field_path, decl_module_path, _decl_display = context.resolve_variable(full_ref)
            if variable is not None:
                result = self.effect_key_for_variable(variable, decl_module_path)
        if len(self._resolved_effect_key_cache) >= _EFFECT_KEY_CACHE_LIMIT:
            self._resolved_effect_key_cache.clear()
        self._resolved_effect_key_cache[cache_key] = (context, result)
        return result

    def _declaration_effect_key(self, variable: Variable, context: ScopeContext) -> EffectKey:
        owner = context
        name = identifier_key(variable.name)
        while owner.parent_context is not None and owner.parent_context.env.get(name) is variable:
            owner = owner.parent_context
        return self.effect_key_for_variable(
            variable,
            owner.module_path,
            folded_path=getattr(owner, "folded_module_path", None),
        )

    def mapping_source_effect_key(
        self,
        pm: ParameterMapping,
        *,
        parent_env: dict[str, Variable],
        parent_context: ScopeContext | None,
    ) -> tuple[str, ...] | None:
        """Get the effect key for a parameter mapping's source."""
        full_source = _mapping_source_ref(pm)
        if full_source is None:
            return None

        if pm.is_source_global:
            source_base = full_source.split(".", 1)[0]
            if parent_context is not None:
                source_var, decl_path, _decl_display = parent_context.resolve_global_name(source_base)
            else:
                source_var = parent_env.get(identifier_key(source_base))
                decl_path: list[str] = []
                if source_var is None:
                    source_var = self._lookup_global_variable(source_base)
                    decl_path = [source_base] if source_var is not None else []
            if source_var is None:
                return None
            return self.effect_key_for_variable(source_var, decl_path)

        if parent_context is not None:
            return self.resolve_effect_key(full_source, parent_context)

        source_base = varname_base(full_source)
        if not source_base:
            return None
        source_var = parent_env.get(identifier_key(source_base)) or self._lookup_global_variable(source_base)
        if source_var is None:
            return None
        return self.effect_key_for_variable(source_var, [source_base])

    def resolve_local_effect_key(
        self,
        full_ref: str,
        context: ScopeContext,
    ) -> tuple[str, ...] | None:
        """Resolve an effect key for a local variable reference."""
        base = identifier_key(full_ref.split(".", 1)[0])
        variable = context.env.get(base)
        if variable is None:
            return None
        return self._declaration_effect_key(variable, context)

    def source_effect_key_from_resolution(
        self,
        resolution: ResolvedMappingEntry,
        *,
        external: bool = False,
        parent_context: ScopeContext | None = None,
    ) -> tuple[str, ...] | None:
        """Resolve an effect key from one pre-resolved mapping source."""
        if external:
            full_source = resolution.full_source_name
            if full_source is None or parent_context is None:
                return None
            if resolution.mapping.is_source_global:
                source_base = full_source.partition(".")[0]
                local_variable = parent_context.env.get(identifier_key(source_base))
                if local_variable is not None:
                    return self._declaration_effect_key(local_variable, parent_context)
                variable, _field_path, decl_path, _display_path = parent_context.resolve_variable(full_source)
                if variable is None:
                    return None
                return self.effect_key_for_variable(variable, list(decl_path))
        variable = resolution.effect_variable
        if variable is None:
            return None
        local_context = resolution.effect_local_context
        if local_context is not None:
            return self._declaration_effect_key(variable, local_context)
        return self.effect_key_for_variable(variable, list(resolution.effect_decl_path or ()))

    def record_external_mapping_input(
        self,
        mapping: ParameterMapping,
        parent_env: dict[str, Variable],
        parent_context: ScopeContext,
        *,
        source_resolution: ResolvedMappingEntry | None = None,
    ) -> None:
        if not self.enabled:
            return
        key = (
            self.source_effect_key_from_resolution(source_resolution)
            if source_resolution is not None
            else self.mapping_source_effect_key(mapping, parent_env=parent_env, parent_context=parent_context)
        )
        if key is not None:
            self._external_effect_sinks.add(key)

    def resolve_mapped_effect_source_key(
        self,
        full_ref: str,
        context: ScopeContext,
    ) -> tuple[str, ...] | None:
        """Resolve effect key for a mapped parameter's source."""
        base = identifier_key(full_ref.split(".", 1)[0])
        mapping = context.param_mappings.get(base)
        if mapping is None:
            return None
        source_var, _field_prefix, source_decl_path, _source_decl_display_path = mapping
        return self.effect_key_for_variable(source_var, source_decl_path)

    def record_effect_flow(
        self,
        source_key: tuple[str, ...] | None,
        target_key: tuple[str, ...] | None,
    ) -> None:
        """Record a flow edge from source to target key."""
        if not self.enabled or source_key is None or target_key is None:
            return
        targets = self._effect_flow_edges[source_key]
        if target_key in targets:
            return
        targets.add(target_key)
        self._incoming_edges[target_key].add(source_key)
        self._edge_log.append((source_key, target_key))

    @contextmanager
    def conditional_effects(
        self, conditions: SLExpression | Sequence[SLExpression | None], context: ScopeContext
    ) -> Generator[None]:
        if not self.enabled:
            yield
            return
        sources = self.collect_expression_effect_sources(conditions, context)
        with self.conditional_effect_sources(sources):
            yield

    @contextmanager
    def conditional_effect_sources(self, sources: set[tuple[str, ...]]) -> Generator[None]:
        """Nest already-resolved conditional effect sources for a planned replay."""
        if not self.enabled or not sources:
            yield
            return
        self._control_sources.append(sources)
        try:
            yield
        finally:
            self._control_sources.pop()

    def record_controlled_write(self, full_ref: str, context: ScopeContext) -> None:
        if not self.enabled or not self._control_sources:
            return
        target = self.resolve_effect_key(full_ref, context)
        for sources in self._control_sources:
            for source in sources:
                self.record_effect_flow(source, target)

    def collect_function_input_effect_keys(
        self,
        fn_name: str | None,
        args: Sequence[object],
        context: ScopeContext,
    ) -> set[tuple[str, ...]]:
        """Collect effect keys for function inputs based on signature."""
        if not self.enabled:
            return set()
        return _collect_function_input_effect_keys(
            fn_name,
            args,
            context,
            resolve_effect_key=self.resolve_effect_key,
        )

    def collect_expression_effect_sources(
        self,
        obj: object,
        context: ScopeContext,
    ) -> set[tuple[str, ...]]:
        """Recursively collect effect keys from an expression."""
        if not self.enabled:
            return set()
        return _collect_expression_effect_sources(
            obj,
            context,
            resolve_effect_key=self.resolve_effect_key,
        )

    def record_assignment_effect_flow(
        self,
        target_ref: str,
        expr: object,
        context: ScopeContext,
    ) -> None:
        """Record effect flow from an expression to an assignment target."""
        if not self.enabled:
            return
        target_key = self.resolve_effect_key(target_ref, context)
        for source_key in self.collect_expression_effect_sources(expr, context):
            self.record_effect_flow(source_key, target_key)

    def record_function_call_effect_flow(
        self,
        fn_name: str | None,
        args: Sequence[object],
        context: ScopeContext,
    ) -> None:
        """Record effect flows for a function call based on parameter directions."""
        if not self.enabled or not fn_name:
            return

        fn_key = identifier_key(fn_name)
        array_spec = get_dynamic_array_builtin_spec(fn_name)
        if array_spec is not None:
            if len(args) <= max(array_spec.array_index, array_spec.element_index):
                return
            array_ref = _var_ref_text(args[array_spec.array_index])
            element_ref = _var_ref_text(args[array_spec.element_index])
            if array_ref is None or element_ref is None:
                return
            if array_spec.effect_source == "element":
                source_key = self.resolve_effect_key(element_ref, context)
                target_key = self.resolve_effect_key(array_ref, context)
            else:
                source_key = self.resolve_effect_key(array_ref, context)
                target_key = self.resolve_effect_key(element_ref, context)
            self.record_effect_flow(source_key, target_key)
            return

        if fn_key in _COPY_BUILTINS:
            if len(args) < 2:
                return
            source_ref = _var_ref_text(args[0])
            target_ref = _var_ref_text(args[1])
            if source_ref is None or target_ref is None:
                return
            source_key = self.resolve_effect_key(source_ref, context)
            target_key = self.resolve_effect_key(target_ref, context)
            self.record_effect_flow(source_key, target_key)
            return

        if fn_key == _INIT_VARIABLE:
            if len(args) < 2:
                return
            source_ref = _var_ref_text(args[1])
            target_ref = _var_ref_text(args[0])
            if source_ref is None or target_ref is None:
                return
            source_key = self.resolve_effect_key(source_ref, context)
            target_key = self.resolve_effect_key(target_ref, context)
            self.record_effect_flow(source_key, target_key)
            return

        signature = resolve_call_signature(fn_name)
        if signature is None:
            return

        input_keys: set[tuple[str, ...]] = set()
        output_keys: set[tuple[str, ...]] = set()
        for idx, arg in enumerate(args):
            parameter = signature.parameters[idx] if idx < len(signature.parameters) else None

            if parameter is None or parameter.is_input:
                input_keys.update(self.collect_expression_effect_sources(arg, context))

            if parameter is not None and parameter.is_output:
                arg_ref = _var_ref_text(arg)
                key = self.resolve_effect_key(arg_ref, context) if arg_ref is not None else None
                if key is not None:
                    output_keys.add(key)

        for output_key in output_keys:
            for input_key in input_keys:
                self.record_effect_flow(input_key, output_key)

    def collect_effect_sink_keys(
        self,
        bp: BasePicture,
        analyzed_target_is_library: bool,
        is_from_root_origin_fn: Callable[[str | None], bool],
    ) -> set[tuple[str, ...]]:
        """Collect all variables that should be treated as effect sinks."""
        if not self.enabled:
            return set()
        sink_keys = set(self._external_effect_sinks)

        if not analyzed_target_is_library:
            for variable in bp.localvariables or []:
                sink_keys.add(self.effect_key_for_variable(variable, [bp.header.name]))

        if analyzed_target_is_library:
            for moduletype in bp.moduletype_defs or []:
                if not is_from_root_origin_fn(getattr(moduletype, "origin_file", None)):
                    continue
                decl_path: list[str] = [bp.header.name, f"TypeDef:{moduletype.name}"]
                for variable in moduletype.moduleparameters or []:
                    sink_keys.add(self.effect_key_for_variable(variable, decl_path))

        return sink_keys

    def compute_effective_output_keys(self, sink_keys: set[tuple[str, ...]]) -> set[tuple[str, ...]]:
        """Compute all variables that have effect flows reaching the sinks."""
        if not self.enabled or not sink_keys:
            return set()

        effective_keys = self._effective_output_cache
        pending: list[EffectKey] = []
        for sink_key in sink_keys:
            if sink_key not in effective_keys:
                effective_keys.add(sink_key)
                pending.append(sink_key)

        if self._processed_edge_count < len(self._edge_log):
            new_edges = self._edge_log[self._processed_edge_count :]
            self._processed_edge_count = len(self._edge_log)
            for source_key, target_key in new_edges:
                if target_key in effective_keys and source_key not in effective_keys:
                    effective_keys.add(source_key)
                    pending.append(source_key)

        while pending:
            target_key = pending.pop()
            for source_key in self._incoming_edges.get(target_key, ()):
                if source_key in effective_keys:
                    continue
                effective_keys.add(source_key)
                pending.append(source_key)
        return set(effective_keys)

    def _mark_nearest_declaration_usage(
        self,
        *,
        parent_context: ScopeContext | None,
        source_base: str,
        field_path: str,
        resolved_var: Variable,
        target_name: str | None,
        child_ui_reads: set[str] | None,
        child_non_ui_reads: set[str] | None,
        child_used_writes: set[str] | None,
        external_typename: str | None,
    ) -> None:
        """Credit the nearest declaration a mapping passes through.

        A frame's environment holds only its own declarations, so resolving a
        mapping source through the scope chain lands on the aliased root
        variable and skips every parameter the value is forwarded through.
        Those parameters consume the mapping as well; without this credit a
        forwarded parameter looks like it is never used.
        """
        if parent_context is None or target_name is None:
            return
        declaration = _nearest_declaration(parent_context, source_base)
        if declaration is None or declaration[0] is resolved_var:
            return
        variable, decl_path, _display_path = declaration
        usage = self._get_usage(variable)
        if usage is None:
            return
        if external_typename is not None:
            if field_path:
                usage.mark_field_read(field_path, decl_path)
                usage.mark_field_written(field_path, decl_path)
            else:
                usage.mark_read(decl_path)
                usage.mark_written(decl_path)
            return
        if child_ui_reads is not None and target_name in child_ui_reads:
            if field_path:
                usage.mark_field_read(field_path, decl_path, ui=True)
            else:
                usage.mark_ui_read(decl_path)
        if child_non_ui_reads is not None and target_name in child_non_ui_reads:
            if field_path:
                usage.mark_field_read(field_path, decl_path)
            else:
                usage.mark_read(decl_path)
        if child_used_writes is not None and target_name in child_used_writes:
            if field_path:
                usage.mark_field_written(field_path, decl_path)
            else:
                usage.mark_written(decl_path)

    def _propagate_external_mapping_usage(
        self,
        *,
        src_var: Variable,
        full_source: str,
        source_field_path: str,
        decl_path: list[str],
        parent_context: ScopeContext | None,
        resolved_source_key: tuple[str, ...] | None = None,
        use_resolved_source_key: bool = False,
    ) -> None:
        """Conservatively treat an external mapping source as read and written."""
        if parent_context is not None:
            source_key = (
                resolved_source_key if use_resolved_source_key else self.resolve_effect_key(full_source, parent_context)
            )
            if source_key is not None:
                self._external_effect_sinks.add(source_key)

        display_path: list[str] = []
        if decl_path:
            display_path.append(decorate_segment(decl_path[0], "BP"))
            display_path.extend(decl_path[1:])
        if parent_context is None:
            raise RuntimeError("external mapping propagation requires a parser scope context")
        use_context = parent_context.with_path(decl_path.copy(), display_path)

        usage = self._get_usage(src_var)
        if source_field_path:
            if usage is not None:
                usage.mark_field_read(source_field_path, decl_path)
                usage.mark_field_written(source_field_path, decl_path)
            canonical_path = self._canonical_path(decl_path, src_var, source_field_path)
        else:
            if usage is not None:
                usage.mark_read(decl_path)
                usage.mark_written(decl_path)
            canonical_path = self._canonical_path(decl_path, src_var, "")
        self._record_access(AccessKind.READ, canonical_path, use_context, full_source)
        self._record_access(AccessKind.WRITE, canonical_path, use_context, full_source)

    def propagate_mapping_to_parent(self, request: MappingPropagation) -> None:  # noqa: PLR0915
        """Propagate mapping effects to parent scope."""
        pm = request.mapping
        child_used_reads = request.child_used_reads
        child_ui_reads = request.child_ui_reads
        child_non_ui_reads = request.child_non_ui_reads
        child_used_writes = request.child_used_writes
        parent_env = request.parent_env
        parent_path = request.parent_path
        external_typename = request.external_typename
        parent_context = request.parent_context
        child_context = request.child_context
        source_resolution = request.source_resolution
        target_ref = _mapping_target_ref(pm)
        target_name = varname_base(target_ref) if target_ref is not None else None

        if child_context is not None and target_name is not None:
            target_var = child_context.env.get(identifier_key(target_name))
            source_key = (
                self.source_effect_key_from_resolution(source_resolution)
                if source_resolution is not None
                else self.mapping_source_effect_key(
                    pm,
                    parent_env=parent_env,
                    parent_context=parent_context,
                )
            )
            if target_var is not None and source_key is not None:
                target_key = self.effect_key_for_variable(
                    target_var,
                    child_context.module_path,
                    folded_path=getattr(child_context, "folded_module_path", None),
                )
                if child_used_reads is not None and target_name in child_used_reads:
                    self.record_effect_flow(source_key, target_key)
                if child_used_writes is not None and target_name in child_used_writes:
                    self.record_effect_flow(target_key, source_key)

        # GLOBAL: resolve by walking up scopes, and only mark if parameter is used
        if pm.is_source_global:
            if source_resolution is not None:
                full_source = source_resolution.full_source_name
                if full_source is None:
                    return
                source_field_path = source_resolution.nearest_field_path
                src_var = source_resolution.source_variable
            else:
                full_source = _mapping_source_ref(pm)
                if full_source is None:
                    return

                source_parts = full_source.split(".", 1)
                source_base = source_parts[0]
                source_field_path = source_parts[1] if len(source_parts) > 1 else ""

                if parent_context is not None:
                    src_var, _decl_path, _decl_display = parent_context.resolve_global_name(source_base)
                else:
                    src_var = parent_env.get(identifier_key(source_base))
                    if src_var is None:
                        src_var = self._lookup_global_variable(source_base)

            if src_var is None:
                return

            # External types: conservatively treat mapping as read+written
            if external_typename is not None:
                external_key = (
                    self.source_effect_key_from_resolution(
                        source_resolution,
                        external=True,
                        parent_context=parent_context,
                    )
                    if source_resolution is not None
                    else None
                )
                self._propagate_external_mapping_usage(
                    src_var=src_var,
                    full_source=full_source,
                    source_field_path=source_field_path,
                    decl_path=parent_path,
                    parent_context=parent_context,
                    resolved_source_key=external_key,
                    use_resolved_source_key=source_resolution is not None,
                )
                return

            if target_name is not None:
                usage = self._get_usage(src_var)
                if usage is not None:
                    if child_ui_reads is not None and target_name in child_ui_reads:
                        if source_field_path:
                            usage.mark_field_read(source_field_path, parent_path, ui=True)
                        else:
                            usage.mark_ui_read(parent_path)

                    if child_non_ui_reads is not None and target_name in child_non_ui_reads:
                        if source_field_path:
                            usage.mark_field_read(source_field_path, parent_path)
                        else:
                            usage.mark_read(parent_path)

                    if child_used_writes is not None and target_name in child_used_writes:
                        if source_field_path:
                            usage.mark_field_written(source_field_path, parent_path)
                        else:
                            usage.mark_written(parent_path)
            return

        # Extract full source path with fields
        if source_resolution is not None:
            full_source = source_resolution.full_source_name
            if full_source is None:
                return
            source_base = identifier_key(full_source.partition(".")[0])
            source_field_path = source_resolution.source_field_path
            written_field_path = source_resolution.nearest_field_path
            src_var = source_resolution.source_variable
            decl_path = list(source_resolution.source_decl_path)
        else:
            full_source = _mapping_source_ref(pm)
            if full_source is None:
                return

            # Parse the source to get base and field path
            source_parts = full_source.split(".", 1)
            source_base = identifier_key(source_parts[0])
            source_field_path = source_parts[1] if len(source_parts) > 1 else ""

            # Resolve the actual. The immediate parent environment holds the scope's
            # declarations, so it keeps the seam semantics when the actual is local.
            # A frame's environment holds only its own declarations, so fall back to the
            # scope chain, which finds an actual declared in an ancestor; the global index
            # is the last resort for a reference the scope chain cannot resolve.
            written_field_path = source_field_path
            src_var = parent_env.get(source_base)
            decl_path = parent_path
            if src_var is None and parent_context is not None:
                src_var, resolved_field_path, resolved_decl_path, _resolved_display_path = (
                    parent_context.resolve_variable(full_source)
                )
                if src_var is not None:
                    source_field_path = resolved_field_path
                    decl_path = resolved_decl_path

            if src_var is None:
                src_var = self._lookup_global_variable(source_base)

        if src_var is None:
            return

        self._mark_nearest_declaration_usage(
            parent_context=parent_context,
            source_base=source_base,
            field_path=written_field_path,
            resolved_var=src_var,
            target_name=target_name,
            child_ui_reads=child_ui_reads,
            child_non_ui_reads=child_non_ui_reads,
            child_used_writes=child_used_writes,
            external_typename=external_typename,
        )

        # External types: conservatively treat mapping as read+written
        if external_typename is not None:
            external_key = (
                self.source_effect_key_from_resolution(
                    source_resolution,
                    external=True,
                    parent_context=parent_context,
                )
                if source_resolution is not None
                else None
            )
            self._propagate_external_mapping_usage(
                src_var=src_var,
                full_source=full_source,
                source_field_path=source_field_path,
                decl_path=decl_path,
                parent_context=parent_context,
                resolved_source_key=external_key,
                use_resolved_source_key=source_resolution is not None,
            )
            return

        # Internal types with field-aware propagation
        if target_name is not None:
            usage = self._get_usage(src_var)
            if usage is not None:
                if child_ui_reads is not None and target_name in child_ui_reads:
                    if source_field_path:
                        usage.mark_field_read(source_field_path, decl_path, ui=True)
                    else:
                        usage.mark_ui_read(decl_path)

                if child_non_ui_reads is not None and target_name in child_non_ui_reads:
                    if source_field_path:
                        usage.mark_field_read(source_field_path, decl_path)
                    else:
                        usage.mark_read(decl_path)

                # If the child used the parameter for writing
                if child_used_writes is not None and target_name in child_used_writes:
                    if source_field_path:
                        usage.mark_field_written(source_field_path, decl_path)
                    else:
                        usage.mark_written(decl_path)


def _nearest_declaration(
    parent_context: ScopeContext,
    base_name: str,
) -> tuple[Variable, list[str], list[str]] | None:
    """Return the closest scope declaration of a name, ignoring aliases."""
    return find_nearest_declaration(parent_context, base_name)

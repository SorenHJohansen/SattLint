# pyright: reportPrivateUsage=false
# Module helpers read analyzer-private seams by design.
from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING, Protocol, cast

from sattlint.parser_api import CodeComment, SLExpression, Variable, VarRef, walk

from ...resolution.scope import ScopeContext
from ._dataflow_common import (
    CONSTANT_TRACE_PREFIX,
    INITIALIZED,
    UNKNOWN,
    ConstantTrace,
    PendingWrite,
    ResolvedRef,
    ScalarValue,
    StateMap,
    is_scalar_value,
)

if TYPE_CHECKING:
    from . import DataflowAnalyzer


class _DataflowStatePure(Protocol):
    """Invalidation helpers that are pure state transitions.

    They read no analyzer attribute, so they are typed against this surface
    rather than the analyzer. That keeps the transitions testable on a bare
    mixin instance while ``_DataflowStateSurface`` names the analyzer for
    everything that does read analyzer state.
    """

    def _invalidate_symbol(self: _DataflowStatePure, state: StateMap, key: tuple[str, ...]) -> StateMap: ...

    def _invalidate_symbols(
        self: _DataflowStatePure,
        state: StateMap,
        keys: Collection[tuple[str, ...]],
    ) -> StateMap: ...

    def _invalidate_symbol_for_write(
        self: _DataflowStatePure,
        state: StateMap,
        key: tuple[str, ...],
    ) -> StateMap: ...


# A Protocol base lets each method annotate ``self`` with the concrete analyzer.
class _DataflowStateSurface(_DataflowStatePure, Protocol):
    def _collect_stateful_refs(
        self: DataflowAnalyzer,
        expr: SLExpression | CodeComment | None,
        context: ScopeContext,
    ) -> list[ResolvedRef]:
        collected: list[ResolvedRef] = []
        for event in walk(expr):
            node = event.node
            if not isinstance(node, VarRef):
                continue
            resolved = self._resolve_ref(node, context)
            if resolved is not None and resolved.is_state_variable:
                collected.append(resolved)
        return collected

    def _apply_write_target(
        self: DataflowAnalyzer,
        resolved: ResolvedRef,
        value: ScalarValue | object,
        state: StateMap,
        *,
        module_path: list[str],
        treat_as_root_overwrite: bool = False,
    ) -> StateMap:
        if resolved.state_access == "old":
            return state

        self._mutated_symbols.add(resolved.symbol_key)
        self._mutated_symbols.add(resolved.symbol_root_key)

        next_state = state.copy()
        whole_symbol_write = treat_as_root_overwrite or resolved.symbol_key == resolved.symbol_root_key

        if whole_symbol_write:
            overwritten = self._pop_pending_writes_for_root(next_state, resolved.symbol_root_key)
            for pending in overwritten:
                if not self._same_pending_value(pending, resolved, value, state):
                    self._report_dead_overwrite(pending, resolved, module_path)
        else:
            next_state.pop(self._pending_state_key(resolved.symbol_root_key), None)
            pending_key = self._pending_state_key(resolved.symbol_key)
            pending_write = next_state.pop(pending_key, None)
            if isinstance(pending_write, PendingWrite) and not self._same_pending_value(
                pending_write, resolved, value, state
            ):
                self._report_dead_overwrite(pending_write, resolved, module_path)

        invalidated_key = resolved.symbol_root_key if treat_as_root_overwrite else resolved.symbol_key
        next_state = self._invalidate_symbol(next_state, invalidated_key)
        next_state[resolved.symbol_key] = INITIALIZED if value is UNKNOWN else value
        next_state[self._pending_state_key(resolved.symbol_key)] = PendingWrite(
            key=resolved.symbol_key,
            root_key=resolved.symbol_root_key,
            display_name=resolved.base_display_name,
            sites=(self._site_str(),),
            is_enter_reset=(
                isinstance(value, int | float | bool)
                and value == 0
                and bool(self._site_stack)
                and self._site_stack[-1].startswith("STEP:")
                and self._site_stack[-1].endswith(":ENTER")
            ),
        )
        if is_scalar_value(value):
            self._invalidate_constant_traces(next_state, resolved.symbol_key, preserve_exact=True)
            self._track_constant_write(resolved, value, next_state, module_path)
        else:
            self._invalidate_constant_traces(next_state, resolved.symbol_key)
        return next_state

    def _same_pending_value(
        self: DataflowAnalyzer,
        pending: PendingWrite,
        resolved: ResolvedRef,
        value: ScalarValue | object,
        state: StateMap,
    ) -> bool:
        previous = state.get(pending.key, UNKNOWN)
        return (
            pending.key == resolved.symbol_key
            and is_scalar_value(previous)
            and is_scalar_value(value)
            and type(previous) is type(value)
            and previous == value
        )

    def _constant_trace_key(self: DataflowAnalyzer, symbol_key: tuple[str, ...]) -> tuple[str, ...]:
        return CONSTANT_TRACE_PREFIX + symbol_key

    def _is_constant_trace_key(self: DataflowAnalyzer, key: tuple[str, ...]) -> bool:
        return key[: len(CONSTANT_TRACE_PREFIX)] == CONSTANT_TRACE_PREFIX

    def _symbol_paths_overlap(
        self: DataflowAnalyzer,
        left: tuple[str, ...],
        right: tuple[str, ...],
    ) -> bool:
        return left[: len(right)] == right or right[: len(left)] == left

    def _invalidate_constant_traces(
        self: DataflowAnalyzer,
        state: StateMap,
        symbol_key: tuple[str, ...],
        *,
        preserve_exact: bool = False,
    ) -> None:
        for trace_key in tuple(state):
            if not self._is_constant_trace_key(trace_key):
                continue
            traced_symbol_key = trace_key[len(CONSTANT_TRACE_PREFIX) :]
            overlaps = self._symbol_paths_overlap(traced_symbol_key, symbol_key)
            if overlaps and not (preserve_exact and traced_symbol_key == symbol_key):
                state.pop(trace_key, None)

    def _clear_write_effect_state(self: DataflowAnalyzer, state: StateMap) -> StateMap:
        """Drop write-effect bookkeeping that must not cross an SFC step phase.

        SFC steps run in different scans. Carrying pending writes or constant
        traces across ENTER/ACTIVE/EXIT boundaries turns intentional
        enable/disable sequences into false dead-overwrite or conflicting-
        constant findings. Values remain in the state so a step's outgoing
        transition still sees what its enter and active code assigned; exit
        code runs after that guard fires.
        """
        next_state = state.copy()
        for key in tuple(next_state):
            if self._is_pending_state_key(key) or self._is_constant_trace_key(key):
                next_state.pop(key, None)
        return next_state

    def _track_constant_write(
        self: DataflowAnalyzer,
        resolved: ResolvedRef,
        value: ScalarValue,
        state: StateMap,
        module_path: list[str],
    ) -> None:
        if resolved.state_access == "old":
            return
        trace_key = self._constant_trace_key(resolved.symbol_key)
        trace = state.get(trace_key)
        if isinstance(trace, ConstantTrace) and trace.read_since_write and trace.last_value != value:
            self._report_conflicting_constants(resolved, value, trace.last_value, module_path)
        state[trace_key] = ConstantTrace(last_value=value, read_since_write=False)

    def _mark_constant_trace_read(self: DataflowAnalyzer, state: StateMap, symbol_key: tuple[str, ...]) -> None:
        for trace_key, trace in tuple(state.items()):
            if not self._is_constant_trace_key(trace_key) or not isinstance(trace, ConstantTrace):
                continue
            traced_symbol_key = trace_key[len(CONSTANT_TRACE_PREFIX) :]
            if self._symbol_paths_overlap(traced_symbol_key, symbol_key):
                state[trace_key] = ConstantTrace(last_value=trace.last_value, read_since_write=True)

    def _has_pending_write_for_symbol(
        self: DataflowAnalyzer,
        state: StateMap,
        resolved: ResolvedRef,
    ) -> bool:
        for pending in state.values():
            if not isinstance(pending, PendingWrite):
                continue
            if pending.root_key != resolved.symbol_root_key:
                continue
            if pending.key in {resolved.symbol_key, resolved.symbol_root_key}:
                return True
        return False

    def _consume_pending_reads(
        self: DataflowAnalyzer,
        state: StateMap,
        resolved: ResolvedRef,
    ) -> None:
        for pending_key in [
            key
            for key, pending in state.items()
            if self._is_pending_state_key(key)
            and isinstance(pending, PendingWrite)
            and pending.root_key == resolved.symbol_root_key
            and self._symbol_paths_overlap(pending.key, resolved.symbol_key)
        ]:
            state.pop(pending_key, None)

    def _pop_pending_writes_for_root(
        self: DataflowAnalyzer,
        state: StateMap,
        root_key: tuple[str, ...],
    ) -> list[PendingWrite]:
        popped: list[PendingWrite] = []
        for pending_key in [
            key
            for key, pending in state.items()
            if self._is_pending_state_key(key) and isinstance(pending, PendingWrite) and pending.root_key == root_key
        ]:
            pending = state.pop(pending_key, None)
            if isinstance(pending, PendingWrite):  # pragma: no branch - filtered before the pop
                popped.append(pending)
        return popped

    def _seed_state(
        self: DataflowAnalyzer,
        state: StateMap,
        module_path: list[str],
        variables: list[Variable],
    ) -> StateMap:
        next_state = state.copy()
        for variable in variables:
            # An OpSave value is restored from the saved state on every start
            # after the first one, so its declaration initializer is not the
            # value the code observes.
            if variable.opsave and not variable.const:
                continue
            # A library's unmapped module parameter is part of its public
            # interface; the program that connects it decides the value.
            if id(variable) in self._unmapped_interface_parameter_ids:
                continue
            current_key = self._state_key(module_path, variable.name, "")
            old_key = self._old_state_key(current_key)
            value = self._static_literal(variable.init_value)
            if value is UNKNOWN:
                if variable.init_value is None:
                    continue
                next_state[current_key] = INITIALIZED
                next_state[old_key] = INITIALIZED
                continue
            next_state[current_key] = value
            next_state[old_key] = value
        return next_state

    def _invalidate_symbol(
        self: _DataflowStatePure,
        state: StateMap,
        key: tuple[str, ...],
    ) -> StateMap:
        """Drop ``key`` and every field below it, sharing ``state`` when nothing matches.

        A write invalidates whatever this state knew about the target symbol. Most
        writes target a symbol this state never recorded, so the map is returned
        unchanged instead of copied: the traversal moves a state of hundreds of
        symbols through every write, and an unconditional copy dominated the run.

        A caller that goes on to mutate the result must own it; call
        :meth:`_invalidate_symbol_for_write` for that.
        """
        return self._invalidate_symbols(state, (key,))

    def _invalidate_symbols(
        self: _DataflowStatePure,
        state: StateMap,
        keys: Collection[tuple[str, ...]],
    ) -> StateMap:
        """Drop every ``keys`` entry and its fields in one pass over the state.

        A step boundary invalidates every module parameter in scope, and testing
        each of those against every tracked symbol made invalidation the largest
        cost of the analyzer. Grouping the keys by their containing path lets one
        pass answer all of them: a tracked key matches a key ``(*path, name)`` when
        it starts with ``path`` and continues with ``name``.
        """
        groups: dict[tuple[str, ...], set[str]] = {}
        for key in keys:
            if key:
                groups.setdefault(key[:-1], set()).add(key[-1])
        if not groups:
            return state
        scopes = [(len(path), path, names) for path, names in groups.items()]
        stale: list[tuple[str, ...]] = []
        for existing in state:
            existing_length = len(existing)
            for path_length, path, names in scopes:
                if existing_length > path_length and existing[path_length] in names and existing[:path_length] == path:
                    stale.append(existing)
                    break
        if not stale:
            return state
        next_state = state.copy()
        for existing in stale:
            del next_state[existing]
        return next_state

    def _invalidate_symbol_for_write(
        self: _DataflowStatePure,
        state: StateMap,
        key: tuple[str, ...],
    ) -> StateMap:
        """Invalidate ``key`` and return a map the caller may freely mutate."""
        next_state = self._invalidate_symbol(state, key)
        return state.copy() if next_state is state else next_state

    def _merge_states(self: DataflowAnalyzer, states: list[StateMap]) -> StateMap:
        if not states:
            return {}
        merged: StateMap = {}
        value_keys: set[tuple[str, ...]] = set()
        for state in states:
            value_keys.update(
                key for key in state if not self._is_pending_state_key(key) and not self._is_constant_trace_key(key)
            )
        pending_keys_per_state: list[set[tuple[str, ...]]] = [
            {key for key in state if self._is_pending_state_key(key)} for state in states
        ]
        for key in value_keys:
            values = [state.get(key, UNKNOWN) for state in states]
            first = values[0]
            if first is UNKNOWN:
                continue
            if all(value == first for value in values[1:]):
                merged[key] = first
                continue
            if all(value is not UNKNOWN for value in values):
                merged[key] = INITIALIZED

        constant_trace_keys_per_state: list[set[tuple[str, ...]]] = [
            {key for key in state if self._is_constant_trace_key(key)} for state in states
        ]
        common_constant_trace_keys: set[tuple[str, ...]] = (
            set(constant_trace_keys_per_state[0]) if constant_trace_keys_per_state else set()
        )
        for trace_keys in constant_trace_keys_per_state[1:]:
            common_constant_trace_keys.intersection_update(trace_keys)
        for trace_key in common_constant_trace_keys:
            trace_values = [state.get(trace_key) for state in states]
            if not all(isinstance(value, ConstantTrace) for value in trace_values):
                continue
            first_trace = cast(ConstantTrace, trace_values[0])
            if all(value == first_trace for value in trace_values[1:]):
                merged[trace_key] = first_trace

        common_pending_keys: set[tuple[str, ...]] = set(pending_keys_per_state[0]) if pending_keys_per_state else set()
        for pending_keys in pending_keys_per_state[1:]:
            common_pending_keys.intersection_update(pending_keys)
        for pending_key in common_pending_keys:
            pending_values = [state.get(pending_key) for state in states]
            if not all(isinstance(value, PendingWrite) for value in pending_values):
                continue
            first_pending = cast(PendingWrite, pending_values[0])
            merged[pending_key] = PendingWrite(
                key=first_pending.key,
                root_key=first_pending.root_key,
                display_name=first_pending.display_name,
                is_enter_reset=all(value.is_enter_reset for value in pending_values if isinstance(value, PendingWrite)),
                sites=tuple(
                    sorted(
                        {site for value in pending_values if isinstance(value, PendingWrite) for site in value.sites}
                    )
                ),
            )
        return merged


class _DataflowStateMixin(_DataflowStateSurface):
    """Instantiable state mixin; the annotated surface lives in the protocol."""


DataflowStateMixin = _DataflowStateMixin

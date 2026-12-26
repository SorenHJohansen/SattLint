# pyright: reportPrivateUsage=false
"""Symbol invalidation keeps the state map's copy-on-write contract cheap."""

from __future__ import annotations

from collections.abc import MutableMapping

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
    IntLiteral,
    ModuleCode,
    ModuleHeader,
    ScalarDatatype,
    Variable,
)
from sattline_parser.models.expressions import Assignment, Compare, IfStmt, VarRef

from sattlint.analyzers.dataflow import DataflowAnalyzer
from sattlint.analyzers.dataflow._dataflow_common import (
    CONSTANT_TRACE_PREFIX,
    INITIALIZED,
    OLD_PREFIX,
    PENDING_PREFIX,
    UNKNOWN,
    ConstantTrace,
    DataflowState,
    PendingWrite,
    ResolvedRef,
    StateMap,
    StateValue,
)
from sattlint.analyzers.dataflow._dataflow_state import _DataflowStateMixin

SymbolKey = tuple[str, ...]


def _state() -> dict[SymbolKey, object]:
    return {
        ("root", "counter"): INITIALIZED,
        ("root", "counter", "value"): 3,
        ("root", "started"): True,
    }


def test_invalidation_drops_the_symbol_and_its_fields() -> None:
    mixin = _DataflowStateMixin()
    state = _state()

    result = mixin._invalidate_symbol(state, ("root", "counter"))

    assert result == {("root", "started"): True}
    assert state == _state()


def test_invalidation_leaves_unrelated_symbols_alone() -> None:
    mixin = _DataflowStateMixin()
    state = _state()

    result = mixin._invalidate_symbol(state, ("root", "absent"))

    assert result == state


def test_invalidation_without_a_match_shares_the_state() -> None:
    """The common case: a write to a symbol this state never recorded.

    Copying hundreds of tracked symbols to remove nothing dominated the analyzer's
    run time, so an unchanged map is returned as-is.
    """
    mixin = _DataflowStateMixin()
    state = _state()

    assert mixin._invalidate_symbol(state, ("root", "absent")) is state


def test_write_invalidation_always_returns_a_private_map() -> None:
    mixin = _DataflowStateMixin()
    state = _state()

    result = mixin._invalidate_symbol_for_write(state, ("root", "absent"))

    assert result is not state
    assert result == state
    result[("root", "written")] = INITIALIZED
    assert ("root", "written") not in state


def test_write_invalidation_does_not_share_a_matched_state() -> None:
    mixin = _DataflowStateMixin()
    state = _state()

    result = mixin._invalidate_symbol_for_write(state, ("root", "counter"))

    assert result == {("root", "started"): True}
    result[("root", "counter")] = INITIALIZED
    assert ("root", "counter") in state


def test_batch_invalidation_drops_every_listed_symbol_and_its_fields() -> None:
    mixin = _DataflowStateMixin()
    state = _state() | {("root", "other"): INITIALIZED, ("root", "other", "flag"): False}

    result = mixin._invalidate_symbols(state, [("root", "counter"), ("root", "other")])

    assert result == {("root", "started"): True}
    assert state == _state() | {("root", "other"): INITIALIZED, ("root", "other", "flag"): False}


def test_batch_invalidation_matches_a_symbol_named_like_a_prefix_segment() -> None:
    """A key must not match through a shorter path that only shares a segment."""
    mixin = _DataflowStateMixin()
    state = {("root", "counter", "state"): INITIALIZED, ("root", "counter"): INITIALIZED}

    result = mixin._invalidate_symbols(state, [("root", "count")])

    assert result == state


def test_batch_invalidation_without_a_match_shares_the_state() -> None:
    mixin = _DataflowStateMixin()
    state = _state()

    assert mixin._invalidate_symbols(state, [("root", "absent"), ("root", "alsoAbsent")]) is state


def test_batch_invalidation_with_no_keys_shares_the_state() -> None:
    mixin = _DataflowStateMixin()
    state = _state()

    assert mixin._invalidate_symbols(state, []) is state


def test_an_empty_key_never_clears_the_state() -> None:
    """A symbol key always names a variable, so an empty key is not a wildcard."""
    mixin = _DataflowStateMixin()
    state = _state()

    assert mixin._invalidate_symbols(state, [()]) is state


# --- Partitioned state compatibility and parity ------------------------------


def _snapshot(state: StateMap) -> dict[SymbolKey, StateValue]:
    return {key: state[key] for key in state}


def _pending(
    key: SymbolKey = ("root", "counter"),
    root_key: SymbolKey | None = None,
    sites: tuple[str, ...] = ("EQ:Main",),
    *,
    is_enter_reset: bool = False,
) -> PendingWrite:
    return PendingWrite(
        key=key,
        root_key=key if root_key is None else root_key,
        display_name=".".join(key),
        sites=sites,
        is_enter_reset=is_enter_reset,
    )


def _trace(value: int | str = 1, read_since_write: bool = False) -> ConstantTrace:
    return ConstantTrace(last_value=value, read_since_write=read_since_write)


def _flat_state() -> dict[SymbolKey, StateValue]:
    return {
        ("root", "counter"): 1,
        ("root", "counter", "value"): 3,
        ("root", "other"): 2,
        (*OLD_PREFIX, "root", "counter"): 0,
        (*PENDING_PREFIX, "root", "counter"): _pending(),
        (*CONSTANT_TRACE_PREFIX, "root", "counter"): _trace(),
    }


def _partitioned() -> DataflowState:
    return DataflowState.from_mapping(_flat_state())


def _resolved_ref(
    symbol_key: SymbolKey,
    *,
    root_key: SymbolKey | None = None,
    state_access: str | None = None,
) -> ResolvedRef:
    root = symbol_key if root_key is None else root_key
    return ResolvedRef(
        key=symbol_key,
        root_key=root,
        symbol_key=symbol_key,
        symbol_root_key=root,
        display_name=".".join(symbol_key),
        base_display_name=".".join(symbol_key),
        state_access=state_access,
        is_state_variable=False,
    )


def _hdr() -> ModuleHeader:
    return ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _analyzer(*variables: Variable) -> DataflowAnalyzer:
    return DataflowAnalyzer(
        BasePicture(
            header=_hdr(),
            localvariables=list(variables),
            modulecode=ModuleCode(equationblocks=[], sequences=[]),
        )
    )


def test_dataflow_state_routes_every_partition_and_matches_a_dict_view() -> None:
    state = DataflowState()
    pending = _pending()
    trace = _trace()
    state[("root", "counter")] = 1
    state[("root", "counter", "value")] = 3
    state[("root", "other")] = 2
    state[(*OLD_PREFIX, "root", "counter")] = 0
    state[(*PENDING_PREFIX, "root", "counter")] = pending
    state[(*CONSTANT_TRACE_PREFIX, "root", "counter")] = trace

    assert isinstance(state, MutableMapping)
    assert state.scalars == {
        ("root", "counter"): 1,
        ("root", "counter", "value"): 3,
        ("root", "other"): 2,
    }
    assert state.old_values == {("root", "counter"): 0}
    assert state.pending == {("root", "counter"): pending}
    assert state.constant_traces == {("root", "counter"): trace}
    assert state[("root", "counter")] == 1
    assert state[(*OLD_PREFIX, "root", "counter")] == 0
    assert state[(*PENDING_PREFIX, "root", "counter")] is pending
    assert state[(*CONSTANT_TRACE_PREFIX, "root", "counter")] is trace
    assert state.get(("root", "counter")) == 1
    assert state.get(("root", "absent"), UNKNOWN) is UNKNOWN
    assert state.get((*OLD_PREFIX, "root", "absent"), UNKNOWN) is UNKNOWN
    assert state.get((*PENDING_PREFIX, "root", "absent"), UNKNOWN) is UNKNOWN
    assert state.get((*CONSTANT_TRACE_PREFIX, "root", "absent"), UNKNOWN) is UNKNOWN
    flat = _flat_state()
    assert state == flat
    assert flat == state
    assert dict(state) == flat
    assert dict(state.items()) == flat
    assert set(state) == set(flat)
    assert len(state) == len(flat)
    assert set(state.keys()) == set(flat)
    assert set(state.values()) == {1, 3, 2, 0, pending, trace}


def test_dataflow_state_deletes_from_every_partition_and_empty_key() -> None:
    state = _partitioned()
    del state[(*PENDING_PREFIX, "root", "counter")]
    assert state.pending == {}
    del state[(*OLD_PREFIX, "root", "counter")]
    assert state.old_values == {}
    del state[(*CONSTANT_TRACE_PREFIX, "root", "counter")]
    assert state.constant_traces == {}
    del state[("root", "counter", "value")]
    assert ("root", "counter", "value") not in state
    state[()] = 9
    assert state.scalars[()] == 9
    assert state[()] == 9
    assert state.get((), UNKNOWN) == 9
    del state[()]
    assert () not in state
    with pytest.raises(KeyError):
        del state[("root", "absent")]
    with pytest.raises(KeyError):
        del state[(*PENDING_PREFIX, "root", "absent")]


def test_dataflow_state_pop_covers_partition_and_default_arms() -> None:
    state = _partitioned()
    pending = state[(*PENDING_PREFIX, "root", "counter")]
    old = state[(*OLD_PREFIX, "root", "counter")]
    trace = state[(*CONSTANT_TRACE_PREFIX, "root", "counter")]
    scalar = state[("root", "counter")]

    assert state.pop((*PENDING_PREFIX, "root", "counter")) is pending
    assert state.pop((*OLD_PREFIX, "root", "counter")) == old
    assert state.pop((*CONSTANT_TRACE_PREFIX, "root", "counter")) is trace
    assert state.pop(("root", "counter")) == scalar

    state = _partitioned()
    assert state.pop((*PENDING_PREFIX, "root", "counter"), UNKNOWN) is not UNKNOWN
    assert state.pop((*PENDING_PREFIX, "root", "counter"), UNKNOWN) is UNKNOWN
    assert state.pop((*OLD_PREFIX, "root", "counter"), UNKNOWN) == 0
    assert state.pop((*OLD_PREFIX, "root", "absent"), UNKNOWN) is UNKNOWN
    assert state.pop((*CONSTANT_TRACE_PREFIX, "root", "counter"), UNKNOWN) is not UNKNOWN
    assert state.pop((*CONSTANT_TRACE_PREFIX, "root", "absent"), UNKNOWN) is UNKNOWN
    assert state.pop(("root", "counter"), UNKNOWN) == 1
    assert state.pop(("root", "absent"), UNKNOWN) is UNKNOWN
    state[()] = 7
    assert state.pop(()) == 7
    state[()] = 8
    assert state.pop((), UNKNOWN) == 8
    with pytest.raises(KeyError):
        state.pop(("root", "absent"))
    with pytest.raises(KeyError):
        state.pop((*PENDING_PREFIX, "root", "absent"))


def test_dataflow_state_update_covers_mapping_state_and_iterable_arms() -> None:
    state = _partitioned()
    pending = _pending(("root", "other"))
    trace = _trace(4, read_since_write=True)
    plain_update = {
        ("root", "counter"): 5,
        (*OLD_PREFIX, "root", "other"): 4,
        (*PENDING_PREFIX, "root", "other"): pending,
        (*CONSTANT_TRACE_PREFIX, "root", "other"): trace,
    }
    state.update(plain_update)
    assert state.scalars[("root", "counter")] == 5
    assert state.scalars[("root", "other")] == 2
    assert state.old_values[("root", "other")] == 4
    assert state.pending[("root", "other")] is pending
    assert state.constant_traces[("root", "other")] is trace

    other = DataflowState()
    other[("root", "counter")] = 9
    other[(*OLD_PREFIX, "root", "counter")] = 8
    other[(*PENDING_PREFIX, "root", "counter")] = _pending(sites=("IF:BRANCH:0",))
    other[(*CONSTANT_TRACE_PREFIX, "root", "counter")] = _trace(9)
    state.update(other)
    assert state.scalars[("root", "counter")] == 9
    assert state.old_values[("root", "counter")] == 8
    assert state.constant_traces[("root", "counter")] == _trace(9)

    state.update()
    state.update([(("root", "iterated"), 11)])
    assert state[("root", "iterated")] == 11
    with pytest.raises(TypeError):
        state.update({}, {})
    with pytest.raises(TypeError):
        state.update({}, extra=1)
    with pytest.raises(TypeError):
        state.update(3)


def test_dataflow_state_replace_with_copies_mapping_and_state_arms() -> None:
    state = _partitioned()
    pending = _pending(("root", "new"), sites=("ELSE:BRANCH",))
    trace = _trace(6)
    flat = {
        ("root", "new"): 4,
        (*OLD_PREFIX, "root", "new"): 3,
        (*PENDING_PREFIX, "root", "new"): pending,
        (*CONSTANT_TRACE_PREFIX, "root", "new"): trace,
    }
    state.replace_with(flat)
    assert state == flat
    assert state.scalars == {("root", "new"): 4}
    assert state.old_values == {("root", "new"): 3}
    assert state.pending == {("root", "new"): pending}
    assert state.constant_traces == {("root", "new"): trace}

    other = DataflowState.from_mapping(_flat_state())
    state.replace_with(other)
    assert state == other
    assert state is not other
    assert state.scalars is not other.scalars
    assert state.pending is not other.pending
    state[("root", "counter")] = 42
    state.pop((*PENDING_PREFIX, "root", "counter"))
    assert other[("root", "counter")] == 1
    assert (*PENDING_PREFIX, "root", "counter") in other


def test_dataflow_state_from_mapping_copies_plain_and_partitioned_inputs() -> None:
    flat = _flat_state()
    converted = DataflowState.from_mapping(flat)
    assert converted == flat
    assert converted.pending == {("root", "counter"): flat[(*PENDING_PREFIX, "root", "counter")]}
    converted[("root", "counter")] = 99
    assert flat[("root", "counter")] == 1

    source = _partitioned()
    copied = DataflowState.from_mapping(source)
    assert copied == source
    assert copied is not source
    assert copied.scalars is not source.scalars
    assert copied.constant_traces is not source.constant_traces
    copied[(*CONSTANT_TRACE_PREFIX, "root", "counter")] = _trace(7)
    assert source[(*CONSTANT_TRACE_PREFIX, "root", "counter")] == _trace()


def test_dataflow_state_setdefault_popitem_clear_and_union_operations() -> None:
    state = DataflowState()
    pending = _pending()
    trace = _trace()
    assert state.setdefault(("root", "counter"), 1) == 1
    assert state.setdefault(("root", "counter"), 2) == 1
    assert state.setdefault((*OLD_PREFIX, "root", "counter"), 0) == 0
    assert state.setdefault((*OLD_PREFIX, "root", "counter"), 5) == 0
    assert state.setdefault((*PENDING_PREFIX, "root", "counter"), pending) is pending
    assert state.setdefault((*PENDING_PREFIX, "root", "counter"), _pending()) is pending
    assert state.setdefault((*CONSTANT_TRACE_PREFIX, "root", "counter"), trace) is trace
    assert state.setdefault((*CONSTANT_TRACE_PREFIX, "root", "counter"), _trace(2)) is trace
    state[()] = 3
    assert state.setdefault((), 4) == 3
    del state[()]

    scalar_only = DataflowState()
    scalar_only[("root", "counter")] = 1
    assert scalar_only.popitem() == (("root", "counter"), 1)
    old_only = DataflowState()
    old_only[(*OLD_PREFIX, "root", "counter")] = 0
    assert old_only.popitem() == ((*OLD_PREFIX, "root", "counter"), 0)
    pending_only = DataflowState()
    pending_only[(*PENDING_PREFIX, "root", "counter")] = pending
    assert pending_only.popitem() == ((*PENDING_PREFIX, "root", "counter"), pending)
    trace_only = DataflowState()
    trace_only[(*CONSTANT_TRACE_PREFIX, "root", "counter")] = trace
    assert trace_only.popitem() == ((*CONSTANT_TRACE_PREFIX, "root", "counter"), trace)
    with pytest.raises(KeyError):
        trace_only.popitem()


def test_dataflow_state_union_and_clear_operations() -> None:
    state = DataflowState.from_mapping(_flat_state())
    left = state | {("root", "union"): 2}
    assert isinstance(left, DataflowState)
    assert left == {**_snapshot(state), ("root", "union"): 2}
    assert ("root", "union") not in state
    right = {("root", "union"): 2} | state
    assert isinstance(right, DataflowState)
    assert right == left
    alias = state
    state |= {("root", "union"): 2}
    assert state is alias
    assert state == left
    with pytest.raises(TypeError):
        _ = state | 1
    with pytest.raises(TypeError):
        _ = 1 | state
    with pytest.raises(TypeError):
        state |= 1
    state.clear()
    assert len(state) == 0
    assert state.scalars == {}
    assert state.old_values == {}
    assert state.pending == {}
    assert state.constant_traces == {}


def test_dataflow_state_copy_is_independent_in_every_partition() -> None:
    state = _partitioned()
    copied = state.copy()
    assert copied == state
    assert copied is not state
    assert copied.scalars is not state.scalars
    assert copied.old_values is not state.old_values
    assert copied.pending is not state.pending
    assert copied.constant_traces is not state.constant_traces
    copied[("root", "counter")] = 7
    copied[(*OLD_PREFIX, "root", "counter")] = 8
    copied.pop((*PENDING_PREFIX, "root", "counter"))
    copied[(*CONSTANT_TRACE_PREFIX, "root", "counter")] = _trace(9)
    assert state == _flat_state()


def test_partitioned_invalidation_matches_dict_and_keeps_copy_on_write_identity() -> None:
    mixin = _DataflowStateMixin()
    flat = _flat_state()
    keys_cases: list[list[SymbolKey]] = [
        [("root", "counter")],
        [(*OLD_PREFIX, "root", "counter")],
        [(*PENDING_PREFIX, "root", "counter")],
        [(*CONSTANT_TRACE_PREFIX, "root", "counter")],
        [(*OLD_PREFIX, "root"), (*PENDING_PREFIX, "root"), (*CONSTANT_TRACE_PREFIX, "root")],
        [("root", "absent"), (*OLD_PREFIX, "root", "absent")],
    ]
    for keys in keys_cases:
        dict_state = dict(flat)
        partitioned_state = DataflowState.from_mapping(flat)
        dict_result = mixin._invalidate_symbols(dict_state, keys)
        partitioned_result = mixin._invalidate_symbols(partitioned_state, keys)
        assert _snapshot(dict_result) == _snapshot(partitioned_result)
        assert (dict_result is dict_state) == (partitioned_result is partitioned_state)

    state = DataflowState.from_mapping(flat)
    assert mixin._invalidate_symbol(state, ("root", "absent")) is state
    result = mixin._invalidate_symbol(state, ("root", "counter"))
    assert result is not state
    assert _snapshot(result) == _snapshot(mixin._invalidate_symbol(dict(flat), ("root", "counter")))
    assert state == flat
    assert state.invalidate_keys({()}) is state
    assert state.invalidate_keys({("root", "absent")}) is state
    result[("root", "written")] = INITIALIZED
    assert ("root", "written") not in state
    write_result = mixin._invalidate_symbol_for_write(state, ("root", "absent"))
    assert write_result is not state
    assert write_result == state
    write_result[("root", "written")] = INITIALIZED
    assert ("root", "written") not in state


def test_partitioned_constant_trace_and_write_operations_match_dict_states() -> None:
    analyzer = _analyzer()
    resolved = _resolved_ref(("ROOT", "VALUE"), root_key=("ROOT", "VALUE"))
    value_trace = _trace(1, read_since_write=True)
    flat: dict[SymbolKey, StateValue] = {
        ("ROOT", "VALUE"): 2,
        (*OLD_PREFIX, "ROOT", "VALUE"): 1,
        (*CONSTANT_TRACE_PREFIX, "ROOT", "VALUE"): value_trace,
        (*CONSTANT_TRACE_PREFIX, "ROOT", "VALUE", "FIELD"): _trace(3),
        (*CONSTANT_TRACE_PREFIX, "ROOT", "OTHER"): _trace(4),
        (*CONSTANT_TRACE_PREFIX, "ROOT", "WEIRD"): 3,
    }

    dict_state = dict(flat)
    partitioned_state = DataflowState.from_mapping(flat)
    analyzer._invalidate_constant_traces(dict_state, ("ROOT", "VALUE"))
    partitioned_analyzer = _analyzer()
    partitioned_analyzer._invalidate_constant_traces(partitioned_state, ("ROOT", "VALUE"))
    assert _snapshot(partitioned_state) == dict_state

    dict_state = dict(flat)
    partitioned_state = DataflowState.from_mapping(flat)
    analyzer._invalidate_constant_traces(dict_state, ("ROOT", "VALUE"), preserve_exact=True)
    partitioned_analyzer._invalidate_constant_traces(partitioned_state, ("ROOT", "VALUE"), preserve_exact=True)
    assert _snapshot(partitioned_state) == dict_state

    empty = DataflowState()
    analyzer._invalidate_constant_traces(empty, ("ROOT", "VALUE"))
    assert empty == {}

    dict_state = dict(flat)
    partitioned_state = DataflowState.from_mapping(flat)
    analyzer._mark_constant_trace_read(dict_state, ("ROOT", "VALUE"))
    partitioned_analyzer._mark_constant_trace_read(partitioned_state, ("ROOT", "VALUE"))
    assert _snapshot(partitioned_state) == dict_state
    assert partitioned_state.constant_traces[("ROOT", "VALUE")] == _trace(1, read_since_write=True)
    empty = DataflowState()
    analyzer._mark_constant_trace_read(empty, ("ROOT", "VALUE"))
    assert empty == {}

    write_flat: dict[SymbolKey, StateValue] = {
        ("ROOT", "VALUE"): 1,
        (*OLD_PREFIX, "ROOT", "VALUE"): 0,
        (*PENDING_PREFIX, "ROOT", "VALUE"): _pending(("ROOT", "VALUE"), root_key=("ROOT", "VALUE")),
        (*CONSTANT_TRACE_PREFIX, "ROOT", "VALUE"): value_trace,
    }
    dict_analyzer = _analyzer()
    partitioned_analyzer = _analyzer()
    dict_state = dict(write_flat)
    partitioned_state = DataflowState.from_mapping(write_flat)
    dict_analyzer._track_constant_write(resolved, 2, dict_state, ["Root"])
    partitioned_analyzer._track_constant_write(resolved, 2, partitioned_state, ["Root"])
    assert _snapshot(partitioned_state) == dict_state
    assert [issue.kind for issue in dict_analyzer.issues] == [issue.kind for issue in partitioned_analyzer.issues]
    assert dict_analyzer.issues[0].data == partitioned_analyzer.issues[0].data

    old_resolved = _resolved_ref(("ROOT", "VALUE"), root_key=("ROOT", "VALUE"), state_access="old")
    before = partitioned_state.copy()
    partitioned_analyzer._track_constant_write(old_resolved, 5, partitioned_state, ["Root"])
    assert partitioned_state == before


def test_partitioned_write_target_and_old_values_match_dict_states() -> None:
    dict_analyzer = _analyzer(Variable(name="Value", datatype=ScalarDatatype.INTEGER, state=True))
    partitioned_analyzer = _analyzer(Variable(name="Value", datatype=ScalarDatatype.INTEGER, state=True))
    dict_context = dict_analyzer.context_builder.build_for_basepicture()
    partitioned_context = partitioned_analyzer.context_builder.build_for_basepicture()
    dict_resolved = dict_analyzer._resolve_ref(VarRef(name="Value"), dict_context)
    partitioned_resolved = partitioned_analyzer._resolve_ref(VarRef(name="Value"), partitioned_context)
    assert dict_resolved is not None
    assert partitioned_resolved is not None
    flat: dict[SymbolKey, StateValue] = {
        **_flat_state(),
        ("ROOT", "VALUE"): 1,
        (*OLD_PREFIX, "ROOT", "VALUE"): 0,
        (*PENDING_PREFIX, "ROOT", "VALUE"): _pending(("ROOT", "VALUE"), root_key=("ROOT", "VALUE")),
        (*CONSTANT_TRACE_PREFIX, "ROOT", "VALUE"): _trace(1),
    }
    dict_state: StateMap = dict(flat)
    partitioned_state = DataflowState.from_mapping(flat)
    dict_result = dict_analyzer._apply_write_target(dict_resolved, 5, dict_state, module_path=["Root"])
    partitioned_result = partitioned_analyzer._apply_write_target(
        partitioned_resolved, 5, partitioned_state, module_path=["Root"]
    )
    assert _snapshot(dict_result) == _snapshot(partitioned_result)
    assert dict_result[("ROOT", "VALUE")] == 5
    assert partitioned_result[(*OLD_PREFIX, "ROOT", "VALUE")] == 0


def test_partitioned_pending_operations_match_dict_states() -> None:
    analyzer = _analyzer()
    pending_root = _pending(("ROOT", "REC"), root_key=("ROOT", "REC"))
    pending_field = _pending(("ROOT", "REC", "A"), root_key=("ROOT", "REC"))
    pending_other = _pending(("ROOT", "OTHER"), root_key=("ROOT", "OTHER"))
    flat: dict[SymbolKey, StateValue] = {
        ("ROOT", "REC"): 1,
        (*PENDING_PREFIX, "ROOT", "REC"): pending_root,
        (*PENDING_PREFIX, "ROOT", "REC", "A"): pending_field,
        (*PENDING_PREFIX, "ROOT", "OTHER"): pending_other,
        (*PENDING_PREFIX, "ROOT", "WEIRD"): INITIALIZED,
        ("ROOT", "KEEP"): 7,
    }
    resolved_field = _resolved_ref(("ROOT", "REC", "B"), root_key=("ROOT", "REC"))
    resolved_root = _resolved_ref(("ROOT", "REC"), root_key=("ROOT", "REC"))

    sibling_flat: dict[SymbolKey, StateValue] = {
        (*PENDING_PREFIX, "ROOT", "REC", "A"): pending_field,
        (*PENDING_PREFIX, "ROOT", "OTHER"): pending_other,
        (*PENDING_PREFIX, "ROOT", "WEIRD"): INITIALIZED,
    }
    sibling_dict = dict(sibling_flat)
    sibling_partitioned = DataflowState.from_mapping(sibling_flat)
    assert analyzer._has_pending_write_for_symbol(sibling_dict, resolved_field) is False
    assert analyzer._has_pending_write_for_symbol(sibling_partitioned, resolved_field) is False

    dict_state = dict(flat)
    partitioned_state = DataflowState.from_mapping(flat)
    assert analyzer._has_pending_write_for_symbol(dict_state, resolved_field) is True
    assert analyzer._has_pending_write_for_symbol(partitioned_state, resolved_field) is True
    assert analyzer._has_pending_write_for_symbol(dict_state, resolved_root) is True
    assert analyzer._has_pending_write_for_symbol(partitioned_state, resolved_root) is True
    assert analyzer._pending_writes(dict_state) == analyzer._pending_writes(partitioned_state)
    assert len(analyzer._pending_writes(partitioned_state)) == 3

    dict_state = dict(flat)
    partitioned_state = DataflowState.from_mapping(flat)
    analyzer._consume_pending_reads(dict_state, resolved_field)
    analyzer._consume_pending_reads(partitioned_state, resolved_field)
    assert _snapshot(partitioned_state) == dict_state
    assert (*PENDING_PREFIX, "ROOT", "REC") not in partitioned_state
    assert (*PENDING_PREFIX, "ROOT", "REC", "A") in partitioned_state

    dict_state = dict(flat)
    partitioned_state = DataflowState.from_mapping(flat)
    popped_dict = analyzer._pop_pending_writes_for_root(dict_state, ("ROOT", "REC"))
    popped_partitioned = analyzer._pop_pending_writes_for_root(partitioned_state, ("ROOT", "REC"))
    assert popped_partitioned == popped_dict
    assert _snapshot(partitioned_state) == dict_state
    empty = DataflowState()
    assert analyzer._consume_pending_reads(empty, resolved_field) is None
    assert analyzer._pop_pending_writes_for_root(empty, ("ROOT", "REC")) == []


def test_partitioned_clear_write_effect_state_matches_dict_state() -> None:
    analyzer = _analyzer()
    flat = _flat_state()
    dict_state = dict(flat)
    partitioned_state = DataflowState.from_mapping(flat)
    dict_result = analyzer._clear_write_effect_state(dict_state)
    partitioned_result = analyzer._clear_write_effect_state(partitioned_state)
    assert isinstance(partitioned_result, DataflowState)
    assert _snapshot(dict_result) == _snapshot(partitioned_result)
    assert partitioned_result.scalars == {("root", "counter"): 1, ("root", "counter", "value"): 3, ("root", "other"): 2}
    assert partitioned_result.old_values == {("root", "counter"): 0}
    assert partitioned_result.pending == {}
    assert partitioned_result.constant_traces == {}


def test_partitioned_seed_state_returns_full_mutable_state_from_dict_input() -> None:
    variable = Variable(name="Value", datatype=ScalarDatatype.INTEGER, init_value=3)
    analyzer = _analyzer(variable)
    flat: dict[SymbolKey, StateValue] = {
        (*PENDING_PREFIX, "ROOT", "OTHER"): _pending(("ROOT", "OTHER"), root_key=("ROOT", "OTHER"))
    }
    seeded = analyzer.seed_state(flat, ["Root"], [variable])
    assert isinstance(seeded, DataflowState)
    assert isinstance(seeded, MutableMapping)
    assert seeded[("ROOT", "VALUE")] == 3
    assert seeded[(*OLD_PREFIX, "ROOT", "VALUE")] == 3
    assert (*PENDING_PREFIX, "ROOT", "OTHER") in seeded
    assert seeded.setdefault(("ROOT", "NEW"), 4) == 4
    assert seeded.pop(("ROOT", "NEW")) == 4
    merged = seeded | {("ROOT", "UNION"): 5}
    assert merged[("ROOT", "UNION")] == 5
    seeded |= {("ROOT", "UNION"): 5}
    assert seeded[("ROOT", "UNION")] == 5
    item_key, item_value = seeded.popitem()
    assert item_value in {3, 4, 5}
    assert item_key in {
        ("ROOT", "VALUE"),
        (*OLD_PREFIX, "ROOT", "VALUE"),
        ("ROOT", "UNION"),
        (*PENDING_PREFIX, "ROOT", "OTHER"),
    }

    existing = DataflowState.from_mapping(flat)
    seeded_from_state = analyzer.seed_state(existing, ["Root"], [variable])
    assert isinstance(seeded_from_state, DataflowState)
    assert seeded_from_state is not existing
    assert seeded_from_state == seeded
    assert existing.constant_traces == {}
    assert (*PENDING_PREFIX, "ROOT", "OTHER") in existing
    seeded_from_state[(*OLD_PREFIX, "ROOT", "VALUE")] = 9
    assert existing.get((*OLD_PREFIX, "ROOT", "VALUE"), UNKNOWN) is UNKNOWN


def test_partitioned_merge_matches_dict_merge_across_all_branches() -> None:
    analyzer1 = _analyzer()
    analyzer2 = _analyzer()
    p1 = _pending(("ROOT", "A"), root_key=("ROOT", "A"), sites=("EQ:Main",))
    p2 = _pending(("ROOT", "A"), root_key=("ROOT", "A"), sites=("EQ:Other",), is_enter_reset=True)
    p3 = _pending(("ROOT", "B"), root_key=("ROOT", "B"), sites=("EQ:Main",))
    trace_equal1 = _trace(1)
    trace_equal2 = _trace(1)
    trace_different = _trace(2)
    states: list[dict[SymbolKey, StateValue]] = [
        {
            ("ROOT", "A"): 1,
            ("ROOT", "C"): 2,
            ("ROOT", "MISSING"): 4,
            ("ROOT", "DIFF"): 5,
            (*OLD_PREFIX, "ROOT", "A"): 1,
            (*OLD_PREFIX, "ROOT", "C"): 1,
            (*OLD_PREFIX, "ROOT", "DIFF"): 2,
            (*PENDING_PREFIX, "ROOT", "A"): p1,
            (*PENDING_PREFIX, "ROOT", "B"): p3,
            (*PENDING_PREFIX, "ROOT", "WEIRD"): INITIALIZED,
            (*CONSTANT_TRACE_PREFIX, "ROOT", "A"): trace_equal1,
            (*CONSTANT_TRACE_PREFIX, "ROOT", "C"): trace_equal1,
            (*CONSTANT_TRACE_PREFIX, "ROOT", "WEIRD"): 3,
        },
        {
            ("ROOT", "A"): 1,
            ("ROOT", "C"): 9,
            ("ROOT", "DIFF"): 6,
            ("ROOT", "ONLY_LATER"): 4,
            (*OLD_PREFIX, "ROOT", "A"): 1,
            (*OLD_PREFIX, "ROOT", "C"): 9,
            (*OLD_PREFIX, "ROOT", "DIFF"): 3,
            (*PENDING_PREFIX, "ROOT", "A"): p2,
            (*PENDING_PREFIX, "ROOT", "B"): p3,
            (*PENDING_PREFIX, "ROOT", "WEIRD"): INITIALIZED,
            (*CONSTANT_TRACE_PREFIX, "ROOT", "A"): trace_equal2,
            (*CONSTANT_TRACE_PREFIX, "ROOT", "C"): trace_different,
            (*CONSTANT_TRACE_PREFIX, "ROOT", "WEIRD"): 4,
        },
        {
            ("ROOT", "A"): 1,
            ("ROOT", "C"): 9,
            ("ROOT", "MISSING"): 4,
            ("ROOT", "DIFF"): 7,
            (*OLD_PREFIX, "ROOT", "A"): 1,
            (*OLD_PREFIX, "ROOT", "C"): 9,
            (*OLD_PREFIX, "ROOT", "DIFF"): 4,
            (*PENDING_PREFIX, "ROOT", "A"): p1,
            (*PENDING_PREFIX, "ROOT", "B"): INITIALIZED,
            (*PENDING_PREFIX, "ROOT", "WEIRD"): INITIALIZED,
            (*CONSTANT_TRACE_PREFIX, "ROOT", "A"): trace_equal1,
            (*CONSTANT_TRACE_PREFIX, "ROOT", "C"): trace_equal1,
            (*CONSTANT_TRACE_PREFIX, "ROOT", "WEIRD"): 5,
        },
    ]
    dict_states: list[StateMap] = [dict(state) for state in states]
    partitioned_states: list[StateMap] = [DataflowState.from_mapping(state) for state in states]
    dict_merged = analyzer1._merge_states(dict_states)
    partitioned_merged = analyzer2._merge_states(partitioned_states)
    assert isinstance(partitioned_merged, DataflowState)
    assert _snapshot(partitioned_merged) == dict_merged
    assert partitioned_merged[("ROOT", "A")] == 1
    assert partitioned_merged[("ROOT", "C")] == INITIALIZED
    assert partitioned_merged[("ROOT", "DIFF")] == INITIALIZED
    assert ("ROOT", "MISSING") not in partitioned_merged
    assert ("ROOT", "ONLY_LATER") not in partitioned_merged
    assert partitioned_merged[(*PENDING_PREFIX, "ROOT", "A")] == _pending(
        ("ROOT", "A"),
        root_key=("ROOT", "A"),
        sites=("EQ:Main", "EQ:Other"),
        is_enter_reset=False,
    )
    assert (*PENDING_PREFIX, "ROOT", "B") not in partitioned_merged
    assert (*PENDING_PREFIX, "ROOT", "WEIRD") not in partitioned_merged
    assert partitioned_merged[(*CONSTANT_TRACE_PREFIX, "ROOT", "A")] == _trace(1)
    assert (*CONSTANT_TRACE_PREFIX, "ROOT", "C") not in partitioned_merged
    assert (*CONSTANT_TRACE_PREFIX, "ROOT", "WEIRD") not in partitioned_merged

    empty = analyzer2._merge_states([])
    assert isinstance(empty, DataflowState)
    assert empty == {}
    mixed = analyzer2._merge_states([partitioned_states[0], dict_states[1]])
    assert _snapshot(mixed) == _snapshot(analyzer1._merge_states([dict_states[0], dict_states[1]]))


def test_partitioned_and_dict_traversal_branch_merge_match() -> None:
    variables = [
        Variable(name="Mode", datatype=ScalarDatatype.INTEGER),
        Variable(name="Value", datatype=ScalarDatatype.INTEGER),
    ]
    statements: list[CodeItem] = [
        IfStmt(
            branches=(
                (
                    Compare(left=VarRef(name="Mode"), op="==", right=1),
                    (Assignment(target=VarRef(name="Value"), value=IntLiteral(1)),),
                ),
            ),
            else_block=(Assignment(target=VarRef(name="Value"), value=IntLiteral(2)),),
        )
    ]
    dict_analyzer = _analyzer(*variables)
    partitioned_analyzer = _analyzer(*variables)
    dict_context = dict_analyzer.context_builder.build_for_basepicture()
    partitioned_context = partitioned_analyzer.context_builder.build_for_basepicture()
    flat: dict[SymbolKey, StateValue] = {
        ("ROOT", "VALUE"): 0,
        (*OLD_PREFIX, "ROOT", "VALUE"): 0,
        (*PENDING_PREFIX, "ROOT", "VALUE"): _pending(("ROOT", "VALUE"), root_key=("ROOT", "VALUE")),
        (*CONSTANT_TRACE_PREFIX, "ROOT", "VALUE"): _trace(0),
    }
    dict_state: StateMap = dict(flat)
    partitioned_state = DataflowState.from_mapping(flat)
    dict_result = dict_analyzer.analyze_block(statements, dict_context, ["Root"], dict_state)
    partitioned_result = partitioned_analyzer.analyze_block(
        statements, partitioned_context, ["Root"], partitioned_state
    )
    assert isinstance(partitioned_result, DataflowState)
    assert _snapshot(partitioned_result) == dict_result
    assert [issue.kind for issue in partitioned_analyzer.issues] == [issue.kind for issue in dict_analyzer.issues]

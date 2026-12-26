from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, MutableMapping
from dataclasses import dataclass
from typing import Literal, TypeGuard

ScalarValue = bool | int | float | str
type CompareConditionPayload = tuple[str, ScalarValue]
type BoolConditionFact = tuple[Literal["bool"], tuple[str, ...], bool]
type CompareConditionFact = tuple[Literal["compare"], tuple[str, ...], CompareConditionPayload]
type ConditionFact = BoolConditionFact | CompareConditionFact

UNKNOWN = object()
INITIALIZED = object()
PENDING_PREFIX = ("__pending__",)
OLD_PREFIX = ("__old__",)
CONSTANT_TRACE_PREFIX = ("__constant_trace__",)

SymbolKey = tuple[str, ...]
StateValue = ScalarValue | object
_PENDING_HEAD = PENDING_PREFIX[0]
_PENDING_LENGTH = len(PENDING_PREFIX)
_OLD_HEAD = OLD_PREFIX[0]
_OLD_LENGTH = len(OLD_PREFIX)
_TRACE_HEAD = CONSTANT_TRACE_PREFIX[0]
_TRACE_LENGTH = len(CONSTANT_TRACE_PREFIX)
_MISSING = object()


def is_scalar_value(value: ScalarValue | object) -> TypeGuard[ScalarValue]:
    return isinstance(value, bool | int | float | str)


def _is_state_mapping(value: StateValue) -> TypeGuard[Mapping[SymbolKey, StateValue]]:
    return isinstance(value, Mapping)


def _is_state_items(value: StateValue) -> TypeGuard[Iterable[tuple[SymbolKey, StateValue]]]:
    return isinstance(value, Iterable)


def invert_compare_operator(operator: str) -> str:
    return {
        "<": ">",
        ">": "<",
        "<=": ">=",
        ">=": "<=",
    }.get(operator, operator)


@dataclass(frozen=True)
class ResolvedRef:
    key: tuple[str, ...]
    root_key: tuple[str, ...]
    symbol_key: tuple[str, ...]
    symbol_root_key: tuple[str, ...]
    display_name: str
    base_display_name: str
    state_access: str | None
    is_state_variable: bool


@dataclass(frozen=True)
class PendingWrite:
    key: tuple[str, ...]
    root_key: tuple[str, ...]
    display_name: str
    sites: tuple[str, ...]
    is_enter_reset: bool = False


@dataclass(frozen=True)
class ConstantTrace:
    """Per-symbol trace of the last constant write on the current path.

    ``read_since_write`` records whether the constant value was observed by a
    read before the next write, which distinguishes a conflicting-constants
    finding from a plain dead overwrite.
    """

    last_value: ScalarValue
    read_since_write: bool


def _matching_keys(mapping: Mapping[SymbolKey, StateValue], key_set: set[SymbolKey]) -> list[SymbolKey]:
    key_lengths = {len(key) for key in key_set}
    stale: list[SymbolKey] = []
    for existing in mapping:
        existing_length = len(existing)
        for key_length in key_lengths:
            if key_length <= existing_length and existing[:key_length] in key_set:
                stale.append(existing)
                break
    return stale


class DataflowState(MutableMapping[SymbolKey, StateValue]):
    """State partitions indexed by the unprefixed symbol key.

    Values, old values, pending writes, and constant traces previously shared
    one flat dictionary distinguished by key prefixes. Every scan of the state
    therefore had to filter unrelated entries by prefix. Storing each kind in
    its own map keeps the mapping view used by callers intact while letting
    invalidation and reads touch only the partition they own.
    """

    __slots__ = ("constant_traces", "old_values", "pending", "scalars")

    def __init__(self) -> None:
        self.scalars: dict[SymbolKey, StateValue] = {}
        self.old_values: dict[SymbolKey, StateValue] = {}
        self.pending: dict[SymbolKey, StateValue] = {}
        self.constant_traces: dict[SymbolKey, StateValue] = {}

    def __getitem__(self, key: SymbolKey) -> StateValue:
        if key:
            head = key[0]
            if head == _PENDING_HEAD:
                return self.pending[key[_PENDING_LENGTH:]]
            if head == _OLD_HEAD:
                return self.old_values[key[_OLD_LENGTH:]]
            if head == _TRACE_HEAD:
                return self.constant_traces[key[_TRACE_LENGTH:]]
        return self.scalars[key]

    def __setitem__(self, key: SymbolKey, value: StateValue) -> None:
        if key:
            head = key[0]
            if head == _PENDING_HEAD:
                self.pending[key[_PENDING_LENGTH:]] = value
                return
            if head == _OLD_HEAD:
                self.old_values[key[_OLD_LENGTH:]] = value
                return
            if head == _TRACE_HEAD:
                self.constant_traces[key[_TRACE_LENGTH:]] = value
                return
        self.scalars[key] = value

    def __delitem__(self, key: SymbolKey) -> None:
        if key:
            head = key[0]
            if head == _PENDING_HEAD:
                del self.pending[key[_PENDING_LENGTH:]]
                return
            if head == _OLD_HEAD:
                del self.old_values[key[_OLD_LENGTH:]]
                return
            if head == _TRACE_HEAD:
                del self.constant_traces[key[_TRACE_LENGTH:]]
                return
        del self.scalars[key]

    def __iter__(self) -> Iterator[SymbolKey]:
        yield from self.scalars
        for key in self.old_values:
            yield OLD_PREFIX + key
        for key in self.pending:
            yield PENDING_PREFIX + key
        for key in self.constant_traces:
            yield CONSTANT_TRACE_PREFIX + key

    def __len__(self) -> int:
        return len(self.scalars) + len(self.old_values) + len(self.pending) + len(self.constant_traces)

    def get(self, key: SymbolKey, default: StateValue = None) -> StateValue:
        if key:
            head = key[0]
            if head == _PENDING_HEAD:
                return self.pending.get(key[_PENDING_LENGTH:], default)
            if head == _OLD_HEAD:
                return self.old_values.get(key[_OLD_LENGTH:], default)
            if head == _TRACE_HEAD:
                return self.constant_traces.get(key[_TRACE_LENGTH:], default)
        return self.scalars.get(key, default)

    def pop(self, key: SymbolKey, default: StateValue = _MISSING) -> StateValue:
        if key:
            head = key[0]
            if head == _PENDING_HEAD:
                subkey = key[_PENDING_LENGTH:]
                if default is _MISSING:
                    return self.pending.pop(subkey)
                return self.pending.pop(subkey, default)
            if head == _OLD_HEAD:
                subkey = key[_OLD_LENGTH:]
                if default is _MISSING:
                    return self.old_values.pop(subkey)
                return self.old_values.pop(subkey, default)
            if head == _TRACE_HEAD:
                subkey = key[_TRACE_LENGTH:]
                if default is _MISSING:
                    return self.constant_traces.pop(subkey)
                return self.constant_traces.pop(subkey, default)
        if default is _MISSING:
            return self.scalars.pop(key)
        return self.scalars.pop(key, default)

    def copy(self) -> DataflowState:
        copied = DataflowState()
        copied.scalars = self.scalars.copy()
        copied.old_values = self.old_values.copy()
        copied.pending = self.pending.copy()
        copied.constant_traces = self.constant_traces.copy()
        return copied

    def clear(self) -> None:
        self.scalars.clear()
        self.old_values.clear()
        self.pending.clear()
        self.constant_traces.clear()

    def setdefault(self, key: SymbolKey, default: StateValue = None) -> StateValue:
        if key:
            head = key[0]
            if head == _PENDING_HEAD:
                return self.pending.setdefault(key[_PENDING_LENGTH:], default)
            if head == _OLD_HEAD:
                return self.old_values.setdefault(key[_OLD_LENGTH:], default)
            if head == _TRACE_HEAD:
                return self.constant_traces.setdefault(key[_TRACE_LENGTH:], default)
        return self.scalars.setdefault(key, default)

    def popitem(self) -> tuple[SymbolKey, StateValue]:
        if self.scalars:
            key = next(reversed(self.scalars))
            return key, self.scalars.pop(key)
        if self.old_values:
            key = next(reversed(self.old_values))
            return OLD_PREFIX + key, self.old_values.pop(key)
        if self.pending:
            key = next(reversed(self.pending))
            return PENDING_PREFIX + key, self.pending.pop(key)
        if self.constant_traces:
            key = next(reversed(self.constant_traces))
            return CONSTANT_TRACE_PREFIX + key, self.constant_traces.pop(key)
        raise KeyError("popitem(): dictionary is empty")

    def update(self, *args: StateValue, **kwargs: StateValue) -> None:
        if len(args) > 1:
            raise TypeError(f"update expected at most 1 argument, got {len(args)}")
        if kwargs:
            raise TypeError("keyword arguments are not supported for tuple-keyed state")
        if not args:
            return
        other = args[0]
        if isinstance(other, DataflowState):
            self.scalars.update(other.scalars)
            self.old_values.update(other.old_values)
            self.pending.update(other.pending)
            self.constant_traces.update(other.constant_traces)
            return
        if _is_state_mapping(other):
            for key, value in other.items():
                self[key] = value
            return
        if _is_state_items(other):
            for key, value in other:
                self[key] = value
            return
        raise TypeError("update expects a mapping or iterable of key-value pairs")

    def __or__(self, other: StateValue) -> DataflowState:
        if not _is_state_mapping(other):
            raise TypeError("unsupported operand type for |")
        merged = self.copy()
        merged.update(other)
        return merged

    def __ror__(self, other: StateValue) -> DataflowState:
        if not _is_state_mapping(other):
            raise TypeError("unsupported operand type for |")
        merged = DataflowState.from_mapping(other)
        merged.update(self)
        return merged

    def __ior__(self, other: StateValue) -> DataflowState:
        self.update(other)
        return self

    def replace_with(self, other: Mapping[SymbolKey, StateValue]) -> None:
        if isinstance(other, DataflowState):
            self.scalars = other.scalars.copy()
            self.old_values = other.old_values.copy()
            self.pending = other.pending.copy()
            self.constant_traces = other.constant_traces.copy()
            return
        self.clear()
        for key, value in other.items():
            self[key] = value

    @classmethod
    def from_mapping(cls, state: Mapping[SymbolKey, StateValue]) -> DataflowState:
        if isinstance(state, DataflowState):
            return state.copy()
        converted = cls()
        for key, value in state.items():
            converted[key] = value
        return converted

    def invalidate_keys(self, keys: set[SymbolKey]) -> DataflowState:
        value_keys: set[SymbolKey] = set()
        old_keys: set[SymbolKey] = set()
        pending_keys: set[SymbolKey] = set()
        trace_keys: set[SymbolKey] = set()
        for key in keys:
            if not key:
                continue
            head = key[0]
            if head == _PENDING_HEAD:
                pending_keys.add(key[_PENDING_LENGTH:])
            elif head == _OLD_HEAD:
                old_keys.add(key[_OLD_LENGTH:])
            elif head == _TRACE_HEAD:
                trace_keys.add(key[_TRACE_LENGTH:])
            else:
                value_keys.add(key)

        stale_values = _matching_keys(self.scalars, value_keys) if value_keys else []
        stale_old = _matching_keys(self.old_values, old_keys) if old_keys else []
        stale_pending = _matching_keys(self.pending, pending_keys) if pending_keys else []
        stale_traces = _matching_keys(self.constant_traces, trace_keys) if trace_keys else []
        if not (stale_values or stale_old or stale_pending or stale_traces):
            return self

        next_state = self.copy()
        for key in stale_values:
            del next_state.scalars[key]
        for key in stale_old:
            del next_state.old_values[key]
        for key in stale_pending:
            del next_state.pending[key]
        for key in stale_traces:
            del next_state.constant_traces[key]
        return next_state


StateMap = DataflowState | dict[SymbolKey, StateValue]

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Literal

from sattlint.parser_api import BuiltinFunction, BuiltinParameter, get_function_signature

from ..utils.casefolding import identifier_key

_STATUS_PARAMETER_NAMES = frozenset(identifier_key(name) for name in ("status", "debugstatus"))
_STATUS_SUFFIX = identifier_key("status")
_ASYNC_OPERATION = identifier_key("asyncoperation")


def _channel_kind(builtin: BuiltinParameter) -> str | None:
    """Classify one parser parameter once, not on every call-site check."""
    name_key = identifier_key(getattr(builtin, "name", ""))
    datatype_key = identifier_key(getattr(builtin, "datatype", ""))
    if name_key in _STATUS_PARAMETER_NAMES or name_key.endswith(_STATUS_SUFFIX):
        return "status"
    if name_key == _ASYNC_OPERATION or datatype_key == _ASYNC_OPERATION:
        return "async-operation"
    return None


@dataclass(frozen=True, slots=True)
class CallParameter:
    """Derived view over one parser ``BuiltinParameter``."""

    builtin: BuiltinParameter
    channel_kind_value: str | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "channel_kind_value", _channel_kind(self.builtin))

    @property
    def name(self) -> str:
        return self.builtin.name

    @property
    def datatype(self) -> str:
        return self.builtin.datatype

    @property
    def direction(self) -> Literal["in", "in var", "out", "inout"]:
        return self.builtin.direction

    @property
    def is_input(self) -> bool:
        """Whether the caller's argument is read by the callee."""
        return self.direction in {"in", "in var", "inout"}

    @property
    def is_output(self) -> bool:
        """Whether the callee writes back into the caller's argument."""
        return self.direction in {"out", "inout"}

    @property
    def channel_kind(self) -> str | None:
        return self.channel_kind_value

    @property
    def is_status_channel(self) -> bool:
        return self.channel_kind_value is not None and self.is_output


@dataclass(frozen=True, slots=True)
class CallSignature:
    """Derived view over one parser ``BuiltinFunction``."""

    builtin: BuiltinFunction
    #: Built once: analyzers index this tuple per call site.
    parameters: tuple[CallParameter, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", tuple(CallParameter(parameter) for parameter in self.builtin.parameters))

    @property
    def name(self) -> str:
        return self.builtin.name


@dataclass(frozen=True, slots=True)
class CallSignatureOccurrence:
    name: str
    call_kind: str
    module_path: tuple[str, ...]
    source_file: str | None
    source_library: str | None
    signature: CallSignature


@lru_cache(maxsize=4096)
def _cached_call_signature(
    name: str,
    _resolver: Callable[[str | None], BuiltinFunction | None],
) -> CallSignature | None:
    builtin = _resolver(name)
    if builtin is None:
        return None
    return CallSignature(builtin=builtin)


def resolve_call_signature(name: str | None) -> CallSignature | None:
    if not name:
        return None
    # The resolver participates in the key so a test or embedding that swaps
    # ``get_function_signature`` cannot receive a signature built by another
    # resolver. Production keeps one resolver for the process.
    return _cached_call_signature(name, get_function_signature)


__all__ = [
    "CallParameter",
    "CallSignature",
    "CallSignatureOccurrence",
    "resolve_call_signature",
]

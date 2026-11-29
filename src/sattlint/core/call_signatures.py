from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from sattlint.parser_api import BuiltinFunction, BuiltinParameter, get_function_signature

from ..utils.casefolding import identifier_key

_STATUS_PARAMETER_NAMES = frozenset(identifier_key(name) for name in ("status", "debugstatus"))
_STATUS_SUFFIX = identifier_key("status")
_ASYNC_OPERATION = identifier_key("asyncoperation")


@dataclass(frozen=True, slots=True)
class CallParameter:
    """Derived view over one parser ``BuiltinParameter``."""

    builtin: BuiltinParameter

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
        name_key = identifier_key(self.name)
        datatype_key = identifier_key(self.datatype)
        if name_key in _STATUS_PARAMETER_NAMES or name_key.endswith(_STATUS_SUFFIX):
            return "status"
        if name_key == _ASYNC_OPERATION or datatype_key == _ASYNC_OPERATION:
            return "async-operation"
        return None

    @property
    def is_status_channel(self) -> bool:
        return self.channel_kind is not None and self.is_output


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


def resolve_call_signature(name: str | None) -> CallSignature | None:
    if not name:
        return None
    builtin = get_function_signature(name)
    if builtin is None:
        return None
    return CallSignature(builtin=builtin)


__all__ = [
    "CallParameter",
    "CallSignature",
    "CallSignatureOccurrence",
    "resolve_call_signature",
]

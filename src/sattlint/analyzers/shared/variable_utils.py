"""Shared pure helpers for variable analysis."""

from __future__ import annotations

from typing import Protocol

from sattlint.parser_api import ParameterMapping, ScalarDatatype, Variable

from ...core.string_inference.contexts import matches_root_origin, same_origin_file_stem
from ...resolution import varname_base
from ...utils.casefolding import identifier_key

_MMS_READ_WRITE = identifier_key("mmsreadwrite")
_INPUT_VARIABLE = identifier_key("inputvariable")
_OUTPUT_VARIABLE = identifier_key("outputvariable")
_MMS_READ_TARGETS = frozenset(
    identifier_key(name) for name in {"localvariable", "outputvariable", "error", "mmsreaderror"}
)
_MMS_WRITE_TARGETS = frozenset(identifier_key(name) for name in {"localvariable", "writedata", "inputvariable"})


def is_const_candidate(_host: object, variable: Variable) -> bool:
    return (
        isinstance(variable.datatype, ScalarDatatype)
        and variable.datatype is not ScalarDatatype.TIME
        and variable.datatype is not ScalarDatatype.DURATION
        and not bool(variable.opsave)
        and not bool(variable.secure)
    )


def external_mapping_usage(moduletype_name: str, target_name: str | None) -> tuple[bool, bool] | None:
    mt_key = identifier_key(moduletype_name)
    target_key = identifier_key(target_name) if target_name is not None else ""

    if mt_key == _MMS_READ_WRITE:
        if target_key == _INPUT_VARIABLE:
            return (True, False)
        if target_key == _OUTPUT_VARIABLE:
            return (False, True)

    if mt_key.startswith("MMSREAD") and target_key in _MMS_READ_TARGETS:
        return (False, True)

    if mt_key.startswith("MMSWRITE") and target_key in _MMS_WRITE_TARGETS:
        return (True, False)

    return None


def merge_variable_env(
    env: dict[str, Variable],
    variables: list[Variable] | None,
) -> dict[str, Variable]:
    merged = dict(env)
    for variable in variables or []:
        merged[identifier_key(variable.name)] = variable
    return merged


def mapping_target_name(mapping: ParameterMapping) -> str | None:
    return varname_base(mapping.target)


def build_local_variable_env(
    moduleparameters: list[Variable] | None,
    localvariables: list[Variable] | None,
) -> dict[str, Variable]:
    """Fold one module's parameters and locals into a name-keyed environment."""
    env: dict[str, Variable] = {}
    for variable in moduleparameters or []:
        env[identifier_key(variable.name)] = variable
    for variable in localvariables or []:
        env[identifier_key(variable.name)] = variable
    return env


class VariablesConstMixin(Protocol):
    def _is_const_candidate(self: object, variable: Variable) -> bool:
        return is_const_candidate(self, variable)


__all__ = [
    "VariablesConstMixin",
    "build_local_variable_env",
    "external_mapping_usage",
    "is_const_candidate",
    "mapping_target_name",
    "matches_root_origin",
    "merge_variable_env",
    "same_origin_file_stem",
]

"""Variable shadowing collection inside the variables analyzer."""

# pyright: reportPrivateUsage=false
# Module helpers read analyzer-private seams by design.

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    Variable,
)

from ...models._variable_issues import DECLARATION_ROLE_LOCAL_VARIABLE
from ...reporting.variables_report import ShadowingIssue
from ...resolution.common import resolve_moduletype_def_strict
from ...utils.casefolding import identifier_key

if TYPE_CHECKING:
    from . import VariablesAnalyzer

_INTEGER_TYPE_KEY = identifier_key("integer")
#: Integer status-indicator declarations are named ``si`` or ``si<n>``.
_SI_PREFIX = identifier_key("si")


@dataclass(frozen=True)
class _ShadowedVar:
    variable: Variable
    module_path: list[str]


def _declared_variables(
    moduleparameters: Iterable[Variable] | None,
    localvariables: Iterable[Variable] | None,
) -> list[Variable]:
    """Return every name a scope declares, in declaration order.

    Parameters are part of the visible scope: a same-named local in a nested
    scope captures the value they receive, so both kinds extend the parent
    name set.
    """
    return [*(moduleparameters or ()), *(localvariables or ())]


def _shadowing_candidates(localvariables: Iterable[Variable] | None) -> list[Variable]:
    """Return the declarations that can hide an outer name.

    A module parameter is an explicit alias for the caller's variable, and its
    mapping is visible at the invocation, so a parameter repeating an outer
    name forwards that same value instead of hiding it. Only a local
    declaration creates a name the outer scope no longer reaches.
    """
    return list(localvariables or ())


def collect_shadowing_issues(self: VariablesAnalyzer) -> None:
    """Append ``IssueKind.SHADOWING`` issues for declarations hiding outer names."""
    if getattr(self, "_limit_to_module_path", None) is not None:
        return

    bp = self.bp
    root_path = [bp.header.name]
    parent_locals = {
        identifier_key(variable.name): _ShadowedVar(variable, root_path)
        for variable in _declared_variables(bp.moduleparameters, bp.localvariables)
    }
    _walk_shadowing_submodules(
        self,
        bp,
        bp.submodules or [],
        parent_path=root_path,
        parent_locals=parent_locals,
        current_library=getattr(bp, "origin_lib", None),
        current_file=getattr(bp, "origin_file", None),
    )


def _walk_shadowing_submodules(
    self: VariablesAnalyzer,
    bp: BasePicture,
    children: Iterable[SingleModule | FrameModule | ModuleTypeInstance],
    parent_path: list[str],
    parent_locals: dict[str, _ShadowedVar],
    current_library: str | None,
    current_file: str | None = None,
) -> None:
    for child in children:
        child_path = [*parent_path, child.header.name]

        if isinstance(child, SingleModule):
            child_variables = _declared_variables(child.moduleparameters, child.localvariables)
            _check_shadowing(self, _shadowing_candidates(child.localvariables), parent_locals, child_path)
            next_locals = _extend_locals(parent_locals, child_variables, child_path)
            _walk_shadowing_submodules(
                self,
                bp,
                child.submodules or [],
                parent_path=child_path,
                parent_locals=next_locals,
                current_library=current_library,
                current_file=current_file,
            )
        elif isinstance(child, FrameModule):
            frame_variables = _declared_variables(child.moduleparameters, child.localvariables)
            _check_shadowing(self, _shadowing_candidates(child.localvariables), parent_locals, child_path)
            frame_locals = _extend_locals(parent_locals, frame_variables, child_path)
            _walk_shadowing_submodules(
                self,
                bp,
                child.submodules or [],
                parent_path=child_path,
                parent_locals=frame_locals,
                current_library=current_library,
                current_file=current_file,
            )
        else:
            moduletype = _resolve_moduletype(self, bp, child, current_library, current_file)
            if moduletype is None:
                continue
            if not self._is_from_root_origin(
                getattr(moduletype, "origin_file", None),
                getattr(moduletype, "origin_lib", None),
            ):
                continue

            child_variables = _declared_variables(moduletype.moduleparameters, moduletype.localvariables)
            _check_shadowing(self, _shadowing_candidates(moduletype.localvariables), parent_locals, child_path)
            next_locals = _extend_locals(parent_locals, child_variables, child_path)
            _walk_shadowing_submodules(
                self,
                bp,
                moduletype.submodules or [],
                parent_path=child_path,
                parent_locals=next_locals,
                current_library=moduletype.origin_lib or current_library,
                current_file=moduletype.origin_file or current_file,
            )


def _resolve_moduletype(
    self: VariablesAnalyzer,
    bp: BasePicture,
    inst: ModuleTypeInstance,
    current_library: str | None,
    current_file: str | None = None,
) -> ModuleTypeDef | None:
    try:
        return resolve_moduletype_def_strict(
            bp,
            inst.moduletype_name,
            current_library=current_library,
            current_file=current_file,
            unavailable_libraries=getattr(self, "_unavailable_libraries", None) or set(),
            library_dependencies=getattr(self, "library_dependencies", None),
            source_dependencies=getattr(self, "source_dependencies", None),
            respect_privacy=False,
        )
    except ValueError:
        return None


def _check_shadowing(
    self: VariablesAnalyzer,
    locals_: Iterable[Variable],
    parent_locals: dict[str, _ShadowedVar],
    module_path: list[str],
) -> None:
    append_issue = getattr(self, "_append_issue", None)
    for var in locals_:
        key = identifier_key(var.name)
        parent = parent_locals.get(key)
        if not parent:
            continue
        if _is_integer_status_indicator(self, var) or _is_integer_status_indicator(self, parent.variable):
            continue
        parent_path = ".".join(parent.module_path)
        issue = ShadowingIssue(
            module_path=module_path.copy(),
            variable=var,
            role=f"shadows {parent.variable.name!r} from {parent_path}",
            declaration_role=DECLARATION_ROLE_LOCAL_VARIABLE,
            source_variable=parent.variable,
        )
        if callable(append_issue):
            append_issue(issue)
        else:
            self._issues.append(issue)


def _is_integer_status_indicator(self: VariablesAnalyzer, variable: Variable) -> bool:
    datatype = variable.datatype
    is_integer = datatype == ScalarDatatype.INTEGER or (
        isinstance(datatype, str) and identifier_key(datatype) == _INTEGER_TYPE_KEY
    )
    if not is_integer:
        return False

    name = identifier_key(variable.name)
    if name == _SI_PREFIX or (name.startswith(_SI_PREFIX) and name[len(_SI_PREFIX) :].isdigit()):
        return True

    return any(binding.channel_kind == "status" for binding in self.procedure_status_bindings.get(id(variable), []))


def _extend_locals(
    parent_locals: dict[str, _ShadowedVar],
    locals_: Iterable[Variable],
    module_path: list[str],
) -> dict[str, _ShadowedVar]:
    merged = dict(parent_locals)
    for var in locals_:
        merged[identifier_key(var.name)] = _ShadowedVar(var, module_path)
    return merged


__all__ = ["collect_shadowing_issues"]

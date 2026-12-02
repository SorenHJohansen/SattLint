"""Module-level issue collection helpers for variable analysis."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from sattlint.parser_api import FrameModule, ModuleTypeDef, ModuleTypeInstance, SingleModule, Variable

from ...models._variable_issues import (
    DECLARATION_ROLE_LOCAL_VARIABLE,
    DECLARATION_ROLE_MODULE_PARAMETER,
    DeclarationRole,
)
from ...reporting.variables_report import (
    IssueKind,
    NeverReadIssue,
    ProcedureStatusIssue,
    ReadOnlyNonConstIssue,
    UnusedIssue,
    WriteWithoutEffectIssue,
)
from ._variables_contracts import (
    should_collect_any_issue_kinds as _should_collect_any_issue_kinds,
)
from ._variables_contracts import (
    should_collect_issue_kind as _should_collect_issue_kind,
)
from ._variables_status import has_out_of_origin_consumer as _has_out_of_origin_consumer

if TYPE_CHECKING:
    from . import VariablesAnalyzer


_MODULE_VARIABLE_ISSUE_KINDS: frozenset[IssueKind] = frozenset(
    {
        IssueKind.UNUSED,
        IssueKind.READ_ONLY_NON_CONST,
        IssueKind.PROCEDURE_STATUS,
        IssueKind.NEVER_READ,
        IssueKind.WRITE_WITHOUT_EFFECT,
    }
)


def _collect_variable_issues(
    self: VariablesAnalyzer,
    variables: list[Variable] | None,
    path: list[str],
    *,
    role: DeclarationRole,
) -> None:
    collect_unused = _should_collect_issue_kind(self, IssueKind.UNUSED)
    collect_procedure_status = _should_collect_issue_kind(self, IssueKind.PROCEDURE_STATUS)
    collect_read_only_non_const = _should_collect_issue_kind(self, IssueKind.READ_ONLY_NON_CONST)
    collect_never_read = _should_collect_issue_kind(self, IssueKind.NEVER_READ)
    collect_write_without_effect = _should_collect_issue_kind(self, IssueKind.WRITE_WITHOUT_EFFECT)

    if not (
        collect_unused
        or collect_procedure_status
        or collect_read_only_non_const
        or collect_never_read
        or collect_write_without_effect
    ):
        return

    for variable in variables or []:
        usage = self.get_usage(variable)
        # A contract outside the analyzed origin proves the variable is consumed even
        # though the read is invisible, so absence of use is not evidence of dead code.
        consumed_out_of_origin = _has_out_of_origin_consumer(self, variable)
        if (
            collect_unused
            and usage.is_unused
            and not consumed_out_of_origin
            and not (role == DECLARATION_ROLE_MODULE_PARAMETER and getattr(self, "analyzed_target_is_library", False))
        ):
            self.append_issue(UnusedIssue(module_path=path.copy(), variable=variable, role=role, declaration_role=role))
            continue

        procedure_status = self.procedure_status_issue(variable, usage) if collect_procedure_status else None
        if collect_procedure_status and procedure_status is not None:
            status_role, field_path = procedure_status
            self.append_issue(
                ProcedureStatusIssue(
                    module_path=path.copy(),
                    variable=variable,
                    role=status_role,
                    field_path=field_path,
                    declaration_role=role,
                )
            )
            continue

        if (
            collect_read_only_non_const
            and role == DECLARATION_ROLE_LOCAL_VARIABLE
            and usage.is_read_only
            and not bool(variable.const)
            and self.is_const_candidate(variable)
        ):
            self.append_issue(
                ReadOnlyNonConstIssue(module_path=path.copy(), variable=variable, role=role, declaration_role=role)
            )
            continue

        if (
            collect_never_read
            and role == DECLARATION_ROLE_LOCAL_VARIABLE
            and usage.written
            and not usage.read
            and not consumed_out_of_origin
            and not self.has_ignorable_output_binding(variable)
        ):
            self.append_issue(
                NeverReadIssue(module_path=path.copy(), variable=variable, role=role, declaration_role=role)
            )
            continue

        if (
            collect_write_without_effect
            and role == DECLARATION_ROLE_LOCAL_VARIABLE
            and usage.read
            and usage.written
            and not self.has_output_effect(variable, path)
            and not self.has_procedure_status_binding(variable)
        ):
            self.append_issue(
                WriteWithoutEffectIssue(module_path=path.copy(), variable=variable, role=role, declaration_role=role)
            )


def collect_issues_from_module(
    self: VariablesAnalyzer,
    mod: SingleModule | FrameModule | ModuleTypeInstance,
    path: list[str],
    current_library: str | None = None,
    current_file: str | None = None,
    *,
    resolve_moduletype_def: Callable[..., ModuleTypeDef],
) -> None:
    if not _should_collect_any_issue_kinds(self, _MODULE_VARIABLE_ISSUE_KINDS):
        return

    my_path = [*path, mod.header.name]
    if isinstance(mod, SingleModule):
        _collect_variable_issues(self, mod.moduleparameters, my_path, role=DECLARATION_ROLE_MODULE_PARAMETER)
        _collect_variable_issues(self, mod.localvariables, my_path, role=DECLARATION_ROLE_LOCAL_VARIABLE)
        for child in mod.submodules or []:
            collect_issues_from_module(
                self,
                child,
                my_path,
                current_library=current_library,
                current_file=current_file,
                resolve_moduletype_def=resolve_moduletype_def,
            )
        return

    if isinstance(mod, FrameModule):
        for child in mod.submodules or []:
            collect_issues_from_module(
                self,
                child,
                my_path,
                current_library=current_library,
                current_file=current_file,
                resolve_moduletype_def=resolve_moduletype_def,
            )
        return

    try:
        moduletype = resolve_moduletype_def(
            self.bp,
            mod.moduletype_name,
            current_library=current_library,
            current_file=current_file,
            unavailable_libraries=self.unavailable_libraries,
        )
    except ValueError:
        return

    if not self.is_from_root_origin(
        getattr(moduletype, "origin_file", None),
        getattr(moduletype, "origin_lib", None),
    ):
        return

    if self.limit_to_module_path is None:
        return

    _collect_variable_issues(self, moduletype.moduleparameters, my_path, role=DECLARATION_ROLE_MODULE_PARAMETER)
    _collect_variable_issues(self, moduletype.localvariables, my_path, role=DECLARATION_ROLE_LOCAL_VARIABLE)

    child_library = moduletype.origin_lib or current_library
    child_file = moduletype.origin_file or current_file
    for child in moduletype.submodules or []:
        collect_issues_from_module(
            self,
            child,
            my_path,
            current_library=child_library,
            current_file=child_file,
            resolve_moduletype_def=resolve_moduletype_def,
        )

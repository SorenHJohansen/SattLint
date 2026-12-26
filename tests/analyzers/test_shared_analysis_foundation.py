"""Contracts for the neutral shared analysis foundation and published facts."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, is_dataclass

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    MappingSource,
    ModuleHeader,
    ModuleTypeDef,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
    VarRef,
)

from sattlint.analyzers.shared.dependency_moduletype_usage import DependencyParameterUsage
from sattlint.analyzers.shared.foundation import (
    TypedefParameterUsageSnapshot,
    TypedefUsageKey,
    typedef_usage_key,
)
from sattlint.analyzers.shared.published_facts import DependencyAccessFact, DependencyParameterFacts
from sattlint.analyzers.shared.scope_service import AnalysisScopeService
from sattlint.analyzers.shared.variable_utils import build_local_variable_env
from sattlint.resolution import AccessKind


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


@pytest.mark.parametrize(
    ("record", "field_name"),
    [
        (TypedefUsageKey(library="Lib", name="Worker"), "library"),
        (
            TypedefParameterUsageSnapshot(
                name="Input",
                read=True,
                ui_read=False,
                non_ui_read=True,
                written=False,
            ),
            "read",
        ),
        (DependencyAccessFact(field_path="Input", kind=AccessKind.READ, ui_read=False), "field_path"),
        (DependencyParameterFacts(accesses=()), "accesses"),
        (DependencyParameterUsage(reads=frozenset({"input"}), writes=frozenset()), "reads"),
    ],
)
def test_published_analysis_fact_records_are_immutable(record: object, field_name: str) -> None:
    assert is_dataclass(record)
    with pytest.raises(FrozenInstanceError):
        setattr(record, field_name, None)


def test_typedef_usage_key_includes_library_name_and_file_identity() -> None:
    moduletype = ModuleTypeDef(
        name="Worker",
        origin_lib="ProjectLib",
        origin_file="ProjectFile.x",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )

    key = typedef_usage_key(moduletype)

    assert key == TypedefUsageKey(library="PROJECTLIB", name="WORKER", file="PROJECTFILE.X")


def test_scope_service_uses_parser_concrete_instance_resolution() -> None:
    root_variable = Variable(name="Outer", datatype=ScalarDatatype.INTEGER)
    child_variable = Variable(name="Local", datatype=ScalarDatatype.INTEGER)
    picture = BasePicture(
        header=_header("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[root_variable],
        submodules=[
            SingleModule(
                header=_header("Child"),
                moduleparameters=[],
                localvariables=[child_variable],
                submodules=[],
                moduledef=None,
                modulecode=None,
                parametermappings=[],
            )
        ],
        modulecode=None,
        moduledef=None,
    )
    service = AnalysisScopeService(picture)

    assert service.instance_scopes() is service.context_builder.session.instance_scopes()
    root_resolution = service.resolve_instance_variable(["Root"], "Outer")
    child_resolution = service.resolve_instance_variable(["Root", "Child"], "Local")

    assert root_resolution.resolved
    assert root_resolution.declaration is not None
    assert root_resolution.declaration.declaration is root_variable
    assert child_resolution.resolved
    assert child_resolution.declaration is not None
    assert child_resolution.declaration.declaration is child_variable


def test_scope_service_parameter_mappings_preserve_global_fields() -> None:
    outer = Variable(name="Record", datatype="RecordType")
    picture = BasePicture(
        header=_header("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[outer],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    service = AnalysisScopeService(picture)
    context = service.build_root()
    mapping = ParameterMapping(
        target=VarRef(name="Input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=VarRef(name="Record.Field"),
    )

    resolved = service.parameter_mappings([mapping], context)

    source_var, field_prefix, decl_path, display_path = resolved["INPUT"]
    assert source_var is outer
    assert field_prefix == "Field"
    assert decl_path == ["Root"]
    assert display_path


def test_shared_local_variable_env_merges_parameters_and_locals() -> None:
    parameter = Variable(name="Input", datatype=ScalarDatatype.INTEGER)
    local = Variable(name="Output", datatype=ScalarDatatype.INTEGER)

    env = build_local_variable_env([parameter], [local])

    assert env == {"INPUT": parameter, "OUTPUT": local}

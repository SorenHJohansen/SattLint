# pyright: reportPrivateUsage=false
"""Focused fallback checks for library contract parameter resolution."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    Variable,
)

from sattlint.analyzers.library_contracts import _mappings as mappings_module
from sattlint.analyzers.library_contracts._mappings import ContractResolver
from sattlint.parser_api import ContractQueryError, MappingSourceKind
from sattlint.utils.casefolding import identifier_key


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _resolver() -> ContractResolver:
    return ContractResolver(BasePicture(header=_header("Root")))


def _moduletype() -> ModuleTypeDef:
    return ModuleTypeDef(
        name="DispHeader",
        moduleparameters=[Variable(name="Usage", datatype=ScalarDatatype.IDENTSTRING)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )


def _instance() -> ModuleTypeInstance:
    return ModuleTypeInstance(
        header=_header("Header1"),
        moduletype_name="DispHeader",
        parametermappings=[],
    )


def _contract_mapping(
    *,
    source_kind: MappingSourceKind,
    literal_value: str | None = None,
    source_path: tuple[str, ...] = (),
    source_text: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        target_name="Usage",
        selected=True,
        source_kind=source_kind,
        literal_value=literal_value,
        source_literal=None,
        source_path=source_path,
        source_text=source_text,
    )


def test_contract_mapping_value_handles_literal_and_reference_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver = _resolver()
    moduletype = _moduletype()
    instance = _instance()
    module_path = ["Root", "Header1"]

    def install_mapping(mapping: SimpleNamespace) -> None:
        def fake_contract(*_args: object, **_kwargs: object) -> SimpleNamespace:
            return SimpleNamespace(mappings=(mapping,), formals=())

        monkeypatch.setattr(mappings_module, "module_contract", fake_contract)

    install_mapping(_contract_mapping(source_kind=MappingSourceKind.LITERAL, literal_value="Master"))
    literal = resolver.parameter_value(instance, moduletype, "Usage", module_path=module_path)
    assert (literal.kind, literal.value, literal.display) == ("literal", "master", "Master")

    install_mapping(_contract_mapping(source_kind=MappingSourceKind.VARIABLE, source_path=("ConfiguredUsage",)))
    reference = resolver.parameter_value(instance, moduletype, "Usage", module_path=module_path)
    assert (reference.kind, reference.value, reference.display) == (
        "reference",
        identifier_key("ConfiguredUsage"),
        "ConfiguredUsage",
    )

    install_mapping(_contract_mapping(source_kind=MappingSourceKind.GLOBAL, source_text="GlobalUsage"))
    global_reference = resolver.parameter_value(instance, moduletype, "Usage", module_path=module_path)
    assert (global_reference.kind, global_reference.value, global_reference.display) == (
        "reference",
        identifier_key("GlobalUsage"),
        "GLOBAL GlobalUsage",
    )


def test_contract_parameter_lookup_returns_none_when_contract_query_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolver = _resolver()
    moduletype = _moduletype()
    instance = _instance()

    def failing_contract(*_args: object, **_kwargs: object) -> object:
        raise ContractQueryError("Header1 is not in the loaded project")

    monkeypatch.setattr(mappings_module, "module_contract", failing_contract)

    value = resolver.parameter_value(instance, moduletype, "Usage", module_path=["Root", "Header1"])

    assert (value.kind, value.value, value.display) == ("unknown", None, "Usage is not configured")

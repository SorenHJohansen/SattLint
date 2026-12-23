# pyright: reportPrivateUsage=false
"""Parser-contract parameter lookup shared by analyzer checks.

The parser's ``module_contract`` owns module parameter resolution: selected
mappings, resolved literals and references, formal defaults, and parameter
binding facts over the loaded project. This adapter maps an analyzer module path
to the matching parser instance contract and extracts the requested parameter.
It never reads parameter mappings from the AST or reproduces parser resolution
rules.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from sattlint.parser_api import (
    BasePicture,
    ContractMapping,
    ContractQueryError,
    MappingSourceKind,
    ModuleContract,
    module_contract,
)

from ...resolution import SemanticSession
from ...utils.casefolding import identifier_key
from .instance_paths import _rewrite_typedef_path, collect_instance_paths, is_typedef_segment

type ContractParameterKind = Literal["mapping", "default", "missing", "not_configured"]
type ContractMappingValueKind = Literal["literal", "reference", "empty_literal", "missing_reference"]


@dataclass(frozen=True, slots=True)
class ContractParameter:
    """One parameter selected from a parser module contract."""

    kind: ContractParameterKind
    mapping: ContractMapping | None = None
    initializer: object = None


@dataclass(frozen=True, slots=True)
class ContractMappingValue:
    """The normalized source of one selected contract mapping."""

    kind: ContractMappingValueKind
    literal: object = None
    reference: str = ""
    is_global: bool = False


class ContractParameterLookup:
    """Resolve analyzer parameter names through parser module contracts.

    Contracts are cached per parser instance path for the lifetime of one
    analyzer or resolver run. A synthetic ``TypeDef:`` module path is mapped to
    the parser's concrete invocation path through the same instance-path map the
    report normalization uses; a path without a concrete invocation has no
    contract instead of falling back to AST rules.
    """

    def __init__(self, base_picture: BasePicture, session: SemanticSession) -> None:
        self._base_picture = base_picture
        self._session = session
        self._instance_index: dict[str, list[list[str]]] | None = None
        self._contracts: dict[tuple[str, ...], ModuleContract | None] = {}

    def parameter(
        self,
        parameter_name: str,
        *,
        module_path: Sequence[str] | None,
    ) -> ContractParameter | None:
        """Resolve one formal parameter, or ``None`` when no contract applies."""
        contract = self.contract(module_path)
        if contract is None:
            return None
        wanted = identifier_key(parameter_name)
        mapping = next(
            (item for item in contract.mappings if item.selected and identifier_key(item.target_name) == wanted),
            None,
        )
        if mapping is not None:
            return ContractParameter(kind="mapping", mapping=mapping)
        formal = next(
            (item for item in contract.formals if identifier_key(item.name) == wanted),
            None,
        )
        if formal is None:
            return ContractParameter(kind="missing")
        if formal.initializer is None:
            return ContractParameter(kind="not_configured")
        return ContractParameter(kind="default", initializer=formal.initializer)

    def contract(self, module_path: Sequence[str] | None) -> ModuleContract | None:
        """The parser contract for the instance at *module_path*, if any."""
        index = self._session.index
        if index is None or module_path is None:
            return None
        instance_path = self._instance_path(module_path)
        if instance_path is None:
            return None
        if instance_path in self._contracts:
            return self._contracts[instance_path]
        try:
            contract = module_contract(index, unit=self._session.unit_name, instance_path=instance_path)
        except ContractQueryError:
            contract = None
        self._contracts[instance_path] = contract
        return contract

    def _instance_path(self, module_path: Sequence[str]) -> tuple[str, ...] | None:
        concrete = self._concrete_path(module_path)
        if concrete is None:
            return None
        return self._session.module_tree_path(concrete)

    def _concrete_path(self, module_path: Sequence[str]) -> list[str] | None:
        path = [str(segment) for segment in module_path]
        if not any(is_typedef_segment(segment) for segment in path):
            return path
        if self._instance_index is None:
            self._instance_index = collect_instance_paths(self._base_picture)
        rewritten = _rewrite_typedef_path(list[object](path), self._instance_index)
        if any(is_typedef_segment(segment) for segment in rewritten):
            return None
        return rewritten


def contract_mapping_value(mapping: ContractMapping) -> ContractMappingValue:
    """The literal or reference source described by one selected contract mapping."""
    if mapping.source_kind is MappingSourceKind.LITERAL:
        literal = mapping.literal_value if mapping.literal_value is not None else mapping.source_literal
        if literal is None:
            return ContractMappingValue(kind="empty_literal")
        return ContractMappingValue(kind="literal", literal=literal)
    full_reference = ".".join(mapping.source_path) if mapping.source_path else (mapping.source_text or "")
    if not full_reference:
        return ContractMappingValue(kind="missing_reference")
    return ContractMappingValue(
        kind="reference",
        reference=full_reference,
        is_global=mapping.source_kind is MappingSourceKind.GLOBAL,
    )


__all__ = [
    "ContractMappingValue",
    "ContractMappingValueKind",
    "ContractParameter",
    "ContractParameterKind",
    "ContractParameterLookup",
    "contract_mapping_value",
]

"""Module type resolution and parameter value normalization for library contracts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from sattlint.parser_api import (
    BasePicture,
    ContractMapping,
    ContractQueryError,
    MappingSource,
    MappingSourceKind,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    Variable,
    module_contract,
)

from ...models.project_graph import ProjectGraph
from ...resolution import SemanticSession, varname_base, varname_full
from ...utils.casefolding import identifier_key

type ParameterValueKind = Literal["literal", "reference", "default", "unknown"]


@dataclass(frozen=True)
class ParameterValue:
    """One resolved module parameter value.

    ``value`` is normalized for comparison: a stripped, casefolded string for a
    literal or a default, the language identity key for a variable reference,
    and ``None`` when nothing is configured. ``display`` keeps the spelling a
    finding should show.
    """

    kind: ParameterValueKind
    value: str | None = None
    display: str = ""

    @property
    def is_literal(self) -> bool:
        return self.kind == "literal" and self.value is not None


class ContractResolver:
    """Resolve library module types and their parameter values.

    The index starts from the parsed target and gains every type the project
    graph knows, so a hardware instance imported from a library resolves even
    when the target unit does not declare the type itself.
    """

    def __init__(
        self,
        base_picture: BasePicture,
        graph: ProjectGraph | None = None,
        unavailable_libraries: set[str] | None = None,
    ) -> None:
        self._base_picture = base_picture
        self._unavailable_libraries = set(unavailable_libraries or ())
        self._semantic = SemanticSession(base_picture, graph=graph)

    def resolve_moduletype(
        self,
        instance: ModuleTypeInstance,
        current_library: str | None = None,
    ) -> ModuleTypeDef | None:
        """The instance's module type, or ``None`` when it is unknown."""
        return self._semantic.resolve_moduletype(
            instance.moduletype_name,
            current_library=current_library,
            current_file=self._base_picture.origin_file,
        ).moduletype

    def parameter_value(
        self,
        instance: ModuleTypeInstance,
        moduletype: ModuleTypeDef,
        parameter_name: str,
        *,
        module_path: Sequence[str] | None = None,
    ) -> ParameterValue:
        """Resolve one parameter from its explicit mapping, contract, or default."""
        mapping = _find_mapping(instance.parametermappings, parameter_name)
        if mapping is not None:
            return _mapping_value(mapping)

        parameter = _find_variable(moduletype.moduleparameters, parameter_name)
        if parameter is not None and parameter.init_value is not None:
            return ParameterValue(
                kind="default", value=_normalized(parameter.init_value), display=repr(parameter.init_value)
            )

        contract_value = self._contract_parameter_value(
            instance,
            moduletype,
            parameter_name,
            module_path=module_path,
        )
        if contract_value is not None:
            return contract_value

        return ParameterValue(kind="unknown", display=f"{parameter_name} is not configured")

    def _contract_parameter_value(
        self,
        instance: ModuleTypeInstance,
        moduletype: ModuleTypeDef,
        parameter_name: str,
        *,
        module_path: Sequence[str] | None = None,
    ) -> ParameterValue | None:
        index = self._semantic.index
        if index is None or module_path is None:
            return None
        try:
            contract = module_contract(
                index,
                unit=self._semantic.unit_name,
                instance_path=self._semantic.module_tree_path(module_path),
            )
        except ContractQueryError:
            return None
        wanted = identifier_key(parameter_name)
        mapping = next(
            (item for item in contract.mappings if item.selected and identifier_key(item.target_name) == wanted),
            None,
        )
        if mapping is not None:
            return _contract_mapping_value(mapping)
        formal = next(
            (item for item in contract.formals if identifier_key(item.name) == wanted),
            None,
        )
        if formal is None:
            return ParameterValue(kind="unknown", display=f"{parameter_name} is not configured")
        if formal.initializer is None:
            return ParameterValue(kind="unknown", display=f"{parameter_name} is not configured")
        return ParameterValue(
            kind="default",
            value=_normalized(formal.initializer),
            display=repr(formal.initializer),
        )


def _find_mapping(
    mappings: list[ParameterMapping] | None,
    parameter_name: str,
) -> ParameterMapping | None:
    wanted = identifier_key(parameter_name)
    for mapping in mappings or ():
        target_name = varname_base(mapping.target)
        if target_name is not None and target_name == wanted:
            return mapping
    return None


def _mapping_value(mapping: ParameterMapping) -> ParameterValue:
    if mapping.source_type == MappingSource.VALUE:
        if mapping.source_literal is None:
            return ParameterValue(kind="unknown", display="empty literal mapping")
        return ParameterValue(
            kind="literal",
            value=_normalized(mapping.source_literal),
            display=_display_literal(mapping.source_literal),
        )

    full_reference = varname_full(mapping.source)
    if not full_reference:
        return ParameterValue(kind="unknown", display="unmapped variable reference")
    normalized = identifier_key(full_reference.strip())
    if mapping.is_source_global:
        return ParameterValue(kind="reference", value=normalized, display=f"GLOBAL {full_reference}")
    return ParameterValue(kind="reference", value=normalized, display=full_reference)


def _contract_mapping_value(mapping: ContractMapping) -> ParameterValue:
    if mapping.source_kind is MappingSourceKind.LITERAL:
        value = mapping.literal_value if mapping.literal_value is not None else mapping.source_literal
        if value is None:
            return ParameterValue(kind="unknown", display="empty literal mapping")
        return ParameterValue(
            kind="literal",
            value=_normalized(value),
            display=_display_literal(value),
        )
    full_reference = ".".join(mapping.source_path) if mapping.source_path else (mapping.source_text or "")
    if not full_reference:
        return ParameterValue(kind="unknown", display="unmapped variable reference")
    normalized = identifier_key(full_reference.strip())
    if mapping.source_kind is MappingSourceKind.GLOBAL:
        return ParameterValue(kind="reference", value=normalized, display=f"GLOBAL {full_reference}")
    return ParameterValue(kind="reference", value=normalized, display=full_reference)


def _find_variable(variables: list[Variable] | None, wanted_name: str) -> Variable | None:
    wanted = identifier_key(wanted_name)
    for variable in variables or ():
        if identifier_key(variable.name) == wanted:
            return variable
    return None


def _normalized(value: object) -> str:
    if isinstance(value, str):
        return value.strip().casefold()
    return repr(value)


def _display_literal(value: object) -> str:
    return value if isinstance(value, str) else repr(value)


__all__ = ["ContractResolver", "ParameterValue", "ParameterValueKind"]

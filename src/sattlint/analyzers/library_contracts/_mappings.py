"""Module type resolution and parameter value normalization for library contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sattlint.parser_api import (
    BasePicture,
    MappingSource,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    Variable,
)

from ...models.project_graph import ProjectGraph
from ...resolution.common import resolve_moduletype_def_strict, varname_base, varname_full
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
        self._moduletype_index: dict[str, list[ModuleTypeDef]] = {}
        for moduletype in base_picture.moduletype_defs or ():
            self._moduletype_index.setdefault(identifier_key(moduletype.name), []).append(moduletype)
        if graph is not None:
            for moduletype in graph.moduletype_defs.values():
                self._moduletype_index.setdefault(identifier_key(moduletype.name), []).append(moduletype)
        self._library_dependencies = graph.library_dependencies if graph is not None else None
        self._source_dependencies = graph.source_dependencies if graph is not None else None

    def resolve_moduletype(
        self,
        instance: ModuleTypeInstance,
        current_library: str | None = None,
    ) -> ModuleTypeDef | None:
        """The instance's module type, or ``None`` when it is unknown or ambiguous."""
        try:
            return resolve_moduletype_def_strict(
                self._base_picture,
                instance.moduletype_name,
                current_library=current_library,
                unavailable_libraries=self._unavailable_libraries,
                moduletype_index=self._moduletype_index,
                library_dependencies=self._library_dependencies,
                source_dependencies=self._source_dependencies,
            )
        except ValueError:
            return None

    def parameter_value(
        self,
        instance: ModuleTypeInstance,
        moduletype: ModuleTypeDef,
        parameter_name: str,
    ) -> ParameterValue:
        """Resolve one parameter: explicit mapping first, then its default."""
        mapping = _find_mapping(instance.parametermappings, parameter_name)
        if mapping is not None:
            return _mapping_value(mapping)

        parameter = _find_variable(moduletype.moduleparameters, parameter_name)
        if parameter is None or parameter.init_value is None:
            return ParameterValue(kind="unknown", display=f"{parameter_name} is not configured")
        return ParameterValue(
            kind="default", value=_normalized(parameter.init_value), display=repr(parameter.init_value)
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

"""Module type resolution and parameter value normalization for library contracts."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from sattlint.parser_api import (
    BasePicture,
    ModuleTypeDef,
    ModuleTypeInstance,
)

from ...models.project_graph import ProjectGraph
from ...resolution import SemanticSession
from ...utils.casefolding import identifier_key
from ..shared._contract_parameters import (
    ContractMappingSource,
    ContractParameterLookup,
    contract_mapping_value,
)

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
    when the target unit does not declare the type itself. Parameter values come
    only from the parser's concrete instance scopes for the analyzed instances.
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
        self._parameters = ContractParameterLookup(base_picture, self._semantic)

    def prefetch_parameters(self, module_paths: Iterable[Sequence[str]]) -> None:
        """Resolve contracts later through one shared targeted parser scope."""
        self._parameters.prefetch(module_paths)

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
        """Resolve one parameter from the parser contract for the instance.

        The instance and module type stay in the call shape for the identity
        checker, but the parser contract is the only source of parameter facts;
        an unresolved contract or formal is reported as unconfigured.
        """
        del instance, moduletype
        parameter = self._parameters.parameter(parameter_name, module_path=module_path)
        if parameter is not None and parameter.kind == "mapping" and parameter.mapping is not None:
            return _contract_mapping_value(parameter.mapping)
        if parameter is not None and parameter.kind == "default":
            return ParameterValue(
                kind="default",
                value=_normalized(parameter.initializer),
                display=repr(parameter.initializer),
            )
        return ParameterValue(kind="unknown", display=f"{parameter_name} is not configured")


def _contract_mapping_value(mapping: ContractMappingSource) -> ParameterValue:
    value = contract_mapping_value(mapping)
    if value.kind == "literal":
        return ParameterValue(
            kind="literal",
            value=_normalized(value.literal),
            display=_display_literal(value.literal),
        )
    if value.kind == "empty_literal":
        return ParameterValue(kind="unknown", display="empty literal mapping")
    if value.kind == "missing_reference":
        return ParameterValue(kind="unknown", display="unmapped variable reference")
    normalized = identifier_key(value.reference.strip())
    if value.is_global:
        return ParameterValue(kind="reference", value=normalized, display=f"GLOBAL {value.reference}")
    return ParameterValue(kind="reference", value=normalized, display=value.reference)


def _normalized(value: object) -> str:
    if isinstance(value, str):
        return value.strip().casefold()
    return repr(value)


def _display_literal(value: object) -> str:
    return value if isinstance(value, str) else repr(value)


__all__ = ["ContractResolver", "ParameterValue", "ParameterValueKind"]

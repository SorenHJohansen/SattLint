# pyright: reportPrivateUsage=false
"""Parser-contract parameter lookup shared by analyzer checks.

The parser's concrete instance scopes own module parameter resolution: selected
mappings, resolved literals and references, and formal defaults. This adapter
maps an analyzer module path to the matching parser instance scope and extracts
the requested parameter. It never reads parameter mappings from the AST or
reproduces parser resolution rules.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from sattlint.parser_api import (
    BasePicture,
    ConcreteInstanceScopes,
    InstanceBindingResolution,
    MappingSourceKind,
    OutcomeReason,
    StorageExpansionScope,
)

from ...resolution import SemanticSession
from .instance_paths import _rewrite_typedef_path, collect_instance_paths, is_typedef_segment

type ContractParameterKind = Literal["mapping", "default", "missing", "not_configured"]
type ContractMappingValueKind = Literal["literal", "reference", "empty_literal", "missing_reference"]


class ContractMappingSource(Protocol):
    """The mapping fields needed to read one parameter source."""

    @property
    def source_kind(self) -> MappingSourceKind: ...

    @property
    def source_path(self) -> tuple[str, ...]: ...

    @property
    def source_literal(self) -> object | None: ...

    @property
    def literal_value(self) -> object | None: ...

    @property
    def source_text(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class ContractParameterMapping:
    """The parser scope mapping facts needed by analyzer contract checks."""

    source_kind: MappingSourceKind
    source_path: tuple[str, ...]
    source_literal: object | None
    literal_value: object | None
    source_text: str | None


@dataclass(frozen=True, slots=True)
class ContractParameter:
    """One parameter selected from a parser concrete instance scope."""

    kind: ContractParameterKind
    mapping: ContractMappingSource | None = None
    initializer: object = None


@dataclass(frozen=True, slots=True)
class ContractMappingValue:
    """The normalized source of one selected contract mapping."""

    kind: ContractMappingValueKind
    literal: object = None
    reference: str = ""
    is_global: bool = False


class ContractParameterLookup:
    """Resolve analyzer parameter names through parser concrete instance scopes.

    A synthetic ``TypeDef:`` module path is mapped to the parser's concrete
    invocation path through the same instance-path map the report normalization
    uses; a path without a concrete invocation has no contract instead of
    falling back to AST rules.
    """

    def __init__(self, base_picture: BasePicture, session: SemanticSession) -> None:
        self._base_picture = base_picture
        self._session = session
        self._instance_index: dict[str, list[list[str]]] | None = None
        self._prefetched_paths: frozenset[tuple[str, ...]] = frozenset()
        self._prefetched_scopes: ConcreteInstanceScopes | None = None

    def prefetch(self, module_paths: Iterable[Sequence[str]]) -> None:
        """Build one targeted parser scope for all concrete *module_paths*.

        The scoped view belongs to the parser project index cache, so all
        callers of this session share it. A path without a concrete invocation
        adds no target because it resolves to no contract.
        """
        if self._session.index is None:
            return
        paths: set[tuple[str, ...]] = set(self._prefetched_paths)
        for module_path in module_paths:
            instance_path = self._instance_path(module_path)
            if instance_path is not None:
                paths.add(instance_path)
        if not paths or frozenset(paths) == self._prefetched_paths:
            return
        self._prefetched_scopes = self._session.instance_scopes(
            scope=StorageExpansionScope(paths=tuple(sorted(paths))),
        )
        self._prefetched_paths = frozenset(paths)

    def parameter(
        self,
        parameter_name: str,
        *,
        module_path: Sequence[str] | None,
    ) -> ContractParameter | None:
        """Resolve one formal parameter, or ``None`` when no instance scope applies."""
        if self._session.index is None or module_path is None:
            return None
        instance_path = self._instance_path(module_path)
        if instance_path is None:
            return None
        scopes = self._prefetched_scopes
        if scopes is not None and instance_path in self._prefetched_paths:
            scope = scopes.scope_at(instance_path).scope
            resolution = (
                scope.resolve_mapping(parameter_name)
                if scope is not None
                else self._targeted_resolution(instance_path, parameter_name)
            )
        else:
            resolution = self._targeted_resolution(instance_path, parameter_name)
        return self._parameter_from_resolution(resolution)

    def _targeted_resolution(
        self,
        instance_path: tuple[str, ...],
        parameter_name: str,
    ) -> InstanceBindingResolution:
        return self._session.instance_scopes(
            scope=StorageExpansionScope(paths=(instance_path,)),
        ).resolve_mapping(instance_path, parameter_name)

    @staticmethod
    def _parameter_from_resolution(resolution: InstanceBindingResolution) -> ContractParameter | None:
        mapping = resolution.mapping
        if mapping is not None and mapping.selected:
            return ContractParameter(
                kind="mapping",
                mapping=ContractParameterMapping(
                    source_kind=mapping.source_kind,
                    source_path=mapping.source_path,
                    source_literal=mapping.source_literal,
                    literal_value=resolution.literal_value,
                    source_text=resolution.mapping_text,
                ),
            )
        if resolution.outcome.reason is OutcomeReason.SCOPE_MISSING and resolution.mapping is None:
            return None
        formal = resolution.formal
        if formal is None or not formal.parameter:
            return ContractParameter(kind="missing")
        declaration = formal.declaration
        initializer = None if declaration is None else declaration.init_value
        if initializer is None:
            return ContractParameter(kind="not_configured")
        return ContractParameter(kind="default", initializer=initializer)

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


def contract_mapping_value(mapping: ContractMappingSource) -> ContractMappingValue:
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
    "ContractMappingSource",
    "ContractMappingValue",
    "ContractMappingValueKind",
    "ContractParameter",
    "ContractParameterKind",
    "ContractParameterLookup",
    "ContractParameterMapping",
    "contract_mapping_value",
]

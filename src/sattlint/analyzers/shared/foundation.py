"""Neutral shared analysis foundation for one analyzer target.

The foundation holds the parser record graph and the read-only lookup tables
several analyzers share. It is built once per target from parser-owned semantic
data and never carries analyzer policy.
"""

from __future__ import annotations

from dataclasses import dataclass

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    RecordGraph,
    SingleModule,
    Variable,
)

from ...models.project_graph import ProjectGraph
from ...resolution import SemanticSession
from ...utils.casefolding import identifier_key


@dataclass(frozen=True, slots=True)
class TypedefUsageKey:
    """Per-file identity for a module type's usage facts.

    A module type name is only unique inside its library, and one library can
    hold several files that declare the same name. The library and the file
    therefore both participate, so usage facts never merge across definitions.
    Root-owned types carry no library and share the empty string; a definition
    without a source file shares the empty file.
    """

    library: str
    name: str
    file: str = ""


@dataclass(frozen=True, slots=True)
class TypedefParameterUsageSnapshot:
    """One module parameter's usage flags at a typedef walk boundary."""

    name: str
    read: bool
    ui_read: bool
    non_ui_read: bool
    written: bool


def typedef_usage_key(moduletype: ModuleTypeDef) -> TypedefUsageKey:
    return TypedefUsageKey(
        library=identifier_key(moduletype.origin_lib or ""),
        name=identifier_key(moduletype.name),
        file=identifier_key(moduletype.origin_file or ""),
    )


@dataclass(frozen=True, slots=True)
class VariableAnalysisArtifacts:
    record_graph: RecordGraph
    dependency_library_display_names: dict[str, str]
    root_env: dict[str, Variable]
    any_var_index: dict[str, tuple[Variable, ...]]

    @property
    def type_graph(self) -> RecordGraph:
        """Compatibility name for the parser record graph."""
        return self.record_graph


def _collect_module_vars_for_artifacts(module: object, any_var_index: dict[str, list[Variable]]) -> None:
    if isinstance(module, SingleModule):
        for variable in module.moduleparameters or []:
            any_var_index.setdefault(identifier_key(variable.name), []).append(variable)
        for variable in module.localvariables or []:
            any_var_index.setdefault(identifier_key(variable.name), []).append(variable)
        for child in module.submodules or []:
            _collect_module_vars_for_artifacts(child, any_var_index)
        return
    if isinstance(module, FrameModule):
        for child in module.submodules or []:
            _collect_module_vars_for_artifacts(child, any_var_index)
        return
    if isinstance(module, ModuleTypeInstance):
        return


def build_variable_analysis_artifacts(
    base_picture: BasePicture,
    *,
    graph: ProjectGraph | None = None,
) -> VariableAnalysisArtifacts:
    """Build the neutral per-target foundation from parser semantic data."""
    dependency_library_display_names: dict[str, str] = {}

    root_origin_lib = getattr(base_picture, "origin_lib", None)
    if root_origin_lib:
        dependency_library_display_names[identifier_key(root_origin_lib)] = root_origin_lib

    session = SemanticSession(base_picture, graph=graph)

    for moduletype in base_picture.moduletype_defs or []:
        if moduletype.origin_lib:
            dependency_library_display_names.setdefault(identifier_key(moduletype.origin_lib), moduletype.origin_lib)

    for datatype in base_picture.datatype_defs or []:
        origin_lib = getattr(datatype, "origin_lib", None)
        if origin_lib:
            dependency_library_display_names.setdefault(identifier_key(origin_lib), origin_lib)

    root_parameters = base_picture.moduleparameters or []
    root_locals = base_picture.localvariables or []
    root_env = {identifier_key(variable.name): variable for variable in (*root_parameters, *root_locals)}
    any_var_index: dict[str, list[Variable]] = {}
    for variable in (*root_parameters, *root_locals):
        any_var_index.setdefault(identifier_key(variable.name), []).append(variable)
    for module in base_picture.submodules or []:
        _collect_module_vars_for_artifacts(module, any_var_index)
    for moduletype in base_picture.moduletype_defs or []:
        for variable in moduletype.moduleparameters or []:
            any_var_index.setdefault(identifier_key(variable.name), []).append(variable)
        for variable in moduletype.localvariables or []:
            any_var_index.setdefault(identifier_key(variable.name), []).append(variable)

    return VariableAnalysisArtifacts(
        record_graph=session.record_graph,
        dependency_library_display_names=dict(dependency_library_display_names),
        root_env=dict(root_env),
        any_var_index={key: tuple(values) for key, values in any_var_index.items()},
    )


__all__ = [
    "TypedefParameterUsageSnapshot",
    "TypedefUsageKey",
    "VariableAnalysisArtifacts",
    "build_variable_analysis_artifacts",
    "typedef_usage_key",
]

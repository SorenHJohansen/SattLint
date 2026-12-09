"""Shape of a SattLine module tree and the slot keys its references resolve to.

The exact string inference engine and the string checks share this module so a
solved value, a declared variable, and a call site all agree on the same module
path and slot identity.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    SLExpression,
    Variable,
)

from ...resolution.common import varname_full
from ...resolution.scope import ScopeContext
from ...utils.casefolding import identifier_key, unit_equal, unit_key
from .models import StringSlot, StringSlotKey


def same_origin_file_stem(origin_file: str | None, root_origin: str | None) -> bool:
    if not origin_file:
        return True
    if not root_origin:
        return False
    try:
        return unit_equal(Path(origin_file).stem, Path(root_origin).stem)
    except (TypeError, ValueError):
        return unit_equal(origin_file.rsplit(".", 1)[0], root_origin.rsplit(".", 1)[0])


def matches_root_origin(
    origin_file: str | None,
    root_origin: str | None,
    *,
    analyzed_target_is_library: bool = False,
    origin_lib: str | None = None,
    root_origin_lib: str | None = None,
) -> bool:
    if root_origin_lib and origin_lib and not origin_file:
        # Merged dependency ASTs can drop origin_file while still preserving origin_lib.
        # Treat foreign-library definitions as out of scope for both program and library targets.
        return unit_equal(origin_lib, root_origin_lib)

    if analyzed_target_is_library and root_origin_lib and origin_lib:
        try:
            root_stem = unit_key(Path(root_origin).stem) if root_origin else None
        except (TypeError, ValueError):
            root_stem = unit_key(root_origin.rsplit(".", 1)[0]) if root_origin else None

        # Only treat the library name as authoritative when it identifies the root file itself.
        if root_stem and unit_key(root_origin_lib) == root_stem:
            return unit_equal(origin_lib, root_origin_lib)

    if not origin_file:
        return True
    return same_origin_file_stem(origin_file, root_origin)


@dataclass(frozen=True, slots=True)
class LiteralBinding:
    """A parameter mapping whose source is a literal rather than a variable."""

    target_ref: str
    source_literal: object
    source_kind: str


@dataclass(slots=True)
class StringModuleContext:
    """One module scope plus the literal bindings its mappings introduce."""

    path: tuple[str, ...]
    scope: ScopeContext
    node: BasePicture | SingleModule | FrameModule | ModuleTypeDef | ModuleTypeInstance
    literal_bindings: tuple[LiteralBinding, ...]
    nested: tuple[StringModuleContext, ...] = ()
    #: The file and library that own this module's declarations. Inline modules
    #: inherit their parent's origin; an instance takes the origin of the module
    #: type it expands, so a dependency type stays out of the analyzed unit.
    origin_file: str | None = None
    origin_lib: str | None = None


@dataclass(frozen=True, slots=True)
class AnalysisOriginScope:
    """The unit a run analyzes, as the file and library that own its code."""

    origin_file: str | None
    origin_lib: str | None
    analyzed_target_is_library: bool = False

    def includes(self, origin_file: str | None, origin_lib: str | None) -> bool:
        return matches_root_origin(
            origin_file,
            self.origin_file,
            analyzed_target_is_library=self.analyzed_target_is_library,
            origin_lib=origin_lib,
            root_origin_lib=self.origin_lib,
        )


def is_in_analyzed_origin(
    context: StringModuleContext,
    base_picture: BasePicture,
    *,
    analyzed_target_is_library: bool = False,
) -> bool:
    """Whether *context* declares code in the unit being analyzed."""
    return matches_root_origin(
        context.origin_file,
        getattr(base_picture, "origin_file", None),
        analyzed_target_is_library=analyzed_target_is_library,
        origin_lib=context.origin_lib,
        root_origin_lib=getattr(base_picture, "origin_lib", None),
    )


def module_code(
    node: BasePicture | SingleModule | FrameModule | ModuleTypeDef | ModuleTypeInstance,
) -> ModuleCode | None:
    if isinstance(node, BasePicture | SingleModule | FrameModule | ModuleTypeDef):
        return node.modulecode
    return None


def declared_variables(
    node: BasePicture | SingleModule | FrameModule | ModuleTypeDef | ModuleTypeInstance,
) -> tuple[Variable, ...]:
    if isinstance(node, BasePicture):
        return tuple(node.localvariables or ())
    if isinstance(node, SingleModule | FrameModule | ModuleTypeDef):
        return (*(node.moduleparameters or ()), *(node.localvariables or ()))
    return ()


def resolve_string_slot(scope: ScopeContext, ref_name: str) -> StringSlot | None:
    """Resolve a reference to the declaration slot that stores its value."""
    variable, field_path, decl_path, _decl_display = scope.resolve_variable(ref_name)
    if variable is None:
        return None
    slot_key = StringSlotKey(
        module_path=tuple(identifier_key(segment) for segment in decl_path),
        variable_name=identifier_key(variable.name),
        field_path=identifier_key(field_path),
    )
    display_name = variable.name if not field_path else f"{variable.name}.{field_path}"
    return StringSlot(key=slot_key, display_name=display_name, decl_module_path=tuple(decl_path), variable=variable)


def resolve_string_target(scope: ScopeContext, arg: SLExpression | str) -> StringSlot | None:
    """Resolve a call argument or assignment target to its declaration slot."""
    ref_name = varname_full(arg)
    if not ref_name:
        return None
    return resolve_string_slot(scope, ref_name)


__all__ = [
    "AnalysisOriginScope",
    "LiteralBinding",
    "StringModuleContext",
    "declared_variables",
    "is_in_analyzed_origin",
    "module_code",
    "resolve_string_slot",
    "resolve_string_target",
]

# pyright: reportPrivateUsage=false
from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Protocol

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
    SourceSpan,
    Variable,
    parse_identifier_segments,
)

from ..resolution import CanonicalPath, ContextBuilder, decorate_segment
from ..resolution.scope import ScopeContext
from ..utils.casefolding import identifier_key
from ._semantic_helpers import SourceFileKey, reference_file_key, try_resolve_instance_typedef
from ._semantic_snapshot import ReferenceOccurrence, SymbolReference
from .ast_tools import iter_call_sites, iter_variable_refs
from .call_signatures import CallSignatureOccurrence, resolve_call_signature


class SemanticIndexHost(Protocol):
    """The builder state the reference-support mixin operates on."""

    base_picture: BasePicture
    build_reference_index: bool
    collect_references: bool
    collect_call_signatures: bool
    context_builder: ContextBuilder
    unavailable_libraries: set[str]
    _references_by_source: dict[SourceFileKey, list[ReferenceOccurrence]]
    _references_by_definition_key: dict[tuple[str, ...], list[SymbolReference]]
    _call_signatures: list[CallSignatureOccurrence]
    _moduletype_index: dict[str, list[ModuleTypeDef]]
    _known_typedef_ids: set[int]

    def _record_variables(
        self,
        variables: list[Variable],
        *,
        module_path: tuple[str, ...],
        display_module_path: tuple[str, ...],
        kind: str,
        origin_file: str | None,
        origin_library: str | None,
    ) -> None: ...

    def _record_scope_references(
        self,
        node: object,
        *,
        context: ScopeContext,
        source_file: str | None,
        source_library: str | None,
        variable_filter: Callable[[Variable], bool] | None = None,
    ) -> None: ...

    def _record_call_signatures(
        self,
        node: object,
        *,
        module_path: tuple[str, ...],
        source_file: str | None,
        source_library: str | None,
    ) -> None: ...

    def _walk_submodules(
        self,
        modules: list[SingleModule | FrameModule | ModuleTypeInstance],
        *,
        parent_context: ScopeContext,
        module_path: tuple[str, ...],
        display_module_path: tuple[str, ...],
        current_origin_file: str | None,
        current_origin_library: str | None,
        record_frame_code: bool = True,
    ) -> None: ...

    def _walk_moduletype_defs(
        self,
        moduletype_defs: list[ModuleTypeDef],
        *,
        parent_context: ScopeContext,
    ) -> None: ...

    def _symbol_kind_parameter(self) -> str: ...

    def _symbol_kind_local(self) -> str: ...

    def _is_root_origin(self, origin_file: str | None, origin_lib: str | None) -> bool: ...

    def _synthetic_module_header(self, name: str) -> ModuleHeader: ...


def _is_frame_variable(env: dict[str, Variable], variable: Variable) -> bool:
    return identifier_key(variable.name) in env


class SemanticIndexReferenceSupportMixin:
    def _record_scope_references(
        self: SemanticIndexHost,
        node: object,
        *,
        context: ScopeContext,
        source_file: str | None,
        source_library: str | None,
        variable_filter: Callable[[Variable], bool] | None = None,
    ) -> None:
        if not self.collect_references:
            return
        file_key = reference_file_key(source_file, source_library)
        if file_key is None or node is None:
            return

        source_file_name = Path(str(source_file)).name if source_file is not None else None

        for ref in iter_variable_refs(node):
            full_name = ref.name
            span = ref.span
            if not full_name or not isinstance(span, SourceSpan):
                continue

            resolved_var, field_path, declaration_path, _ = context.resolve_variable(full_name)
            if resolved_var is None:
                continue
            if variable_filter is not None and not variable_filter(resolved_var):
                continue

            reference_segments = tuple(
                segment.spelling for segment in parse_identifier_segments(full_name) if segment.spelling
            )
            if not reference_segments:
                continue

            resolved_segments = (
                [segment.spelling for segment in parse_identifier_segments(field_path) if segment.spelling]
                if field_path
                else []
            )
            definition_keys = [CanonicalPath((*declaration_path, resolved_var.name)).key()]
            for index in range(1, min(len(reference_segments), len(resolved_segments) + 1)):
                definition_keys.append(
                    CanonicalPath((*declaration_path, resolved_var.name, *resolved_segments[:index])).key()
                )
            if len(definition_keys) < len(reference_segments):
                definition_keys.extend([definition_keys[-1]] * (len(reference_segments) - len(definition_keys)))

            state = ref.state
            text = full_name if not state else f"{full_name}:{state}"
            occurrence = ReferenceOccurrence(
                line=span.line,
                column=span.column,
                text=text,
                source_file=source_file_name,
                source_library=source_library,
                segment_texts=reference_segments,
                definition_keys=tuple(definition_keys),
            )
            self._references_by_source.setdefault(file_key, []).append(occurrence)

            if not self.build_reference_index:
                continue
            recorded_keys: set[tuple[str, ...]] = set()
            for definition_key in occurrence.definition_keys:
                if definition_key in recorded_keys:
                    continue
                recorded_keys.add(definition_key)
                symbol_reference = occurrence.reference_for_definition_key(definition_key)
                if symbol_reference is None:  # pragma: no cover - keys come from the same occurrence
                    continue
                self._references_by_definition_key.setdefault(definition_key, []).append(symbol_reference)

    def _record_call_signatures(
        self: SemanticIndexHost,
        node: object,
        *,
        module_path: tuple[str, ...],
        source_file: str | None,
        source_library: str | None,
    ) -> None:
        if not self.collect_call_signatures:
            return
        source_file_name = Path(str(source_file)).name if source_file is not None else None
        for site in iter_call_sites(node):
            signature = resolve_call_signature(site.name)
            if signature is None:
                continue
            self._call_signatures.append(
                CallSignatureOccurrence(
                    name=site.name,
                    call_kind=site.kind,
                    module_path=module_path,
                    source_file=source_file_name,
                    source_library=source_library,
                    signature=signature,
                )
            )

    def _walk_submodules(
        self: SemanticIndexHost,
        modules: list[SingleModule | FrameModule | ModuleTypeInstance],
        *,
        parent_context: ScopeContext,
        module_path: tuple[str, ...],
        display_module_path: tuple[str, ...],
        current_origin_file: str | None,
        current_origin_library: str | None,
        record_frame_code: bool = True,
    ) -> None:
        for module in modules:
            if isinstance(module, SingleModule):
                child_module_path = (*module_path, module.header.name)
                child_display_path = (*display_module_path, decorate_segment(module.header.name, "SM"))
                child_context = self.context_builder.build_for_single(
                    module,
                    parent_context,
                    module_path=list(child_module_path),
                    display_module_path=list(child_display_path),
                )
                self._record_variables(
                    list(module.moduleparameters or []),
                    module_path=child_module_path,
                    display_module_path=child_display_path,
                    kind=self._symbol_kind_parameter(),
                    origin_file=current_origin_file,
                    origin_library=current_origin_library,
                )
                self._record_variables(
                    list(module.localvariables or []),
                    module_path=child_module_path,
                    display_module_path=child_display_path,
                    kind=self._symbol_kind_local(),
                    origin_file=current_origin_file,
                    origin_library=current_origin_library,
                )
                self._record_scope_references(
                    module.moduledef,
                    context=child_context,
                    source_file=current_origin_file,
                    source_library=current_origin_library,
                )
                self._record_call_signatures(
                    module.moduledef,
                    module_path=child_module_path,
                    source_file=current_origin_file,
                    source_library=current_origin_library,
                )
                self._record_scope_references(
                    module.modulecode,
                    context=child_context,
                    source_file=current_origin_file,
                    source_library=current_origin_library,
                )
                self._record_call_signatures(
                    module.modulecode,
                    module_path=child_module_path,
                    source_file=current_origin_file,
                    source_library=current_origin_library,
                )
                self._walk_submodules(
                    module.submodules or [],
                    parent_context=child_context,
                    module_path=child_module_path,
                    display_module_path=child_display_path,
                    current_origin_file=current_origin_file,
                    current_origin_library=current_origin_library,
                    record_frame_code=record_frame_code,
                )
                continue

            if isinstance(module, FrameModule):
                child_module_path = (*module_path, module.header.name)
                child_display_path = (*display_module_path, decorate_segment(module.header.name, "FM"))
                frame_context = self.context_builder.build_for_frame(
                    module,
                    parent_context=parent_context,
                    module_path=list(child_module_path),
                    display_module_path=list(child_display_path),
                )
                frame_variable_filter = partial(_is_frame_variable, frame_context.env)
                self._record_variables(
                    list(module.moduleparameters or []),
                    module_path=child_module_path,
                    display_module_path=child_display_path,
                    kind=self._symbol_kind_parameter(),
                    origin_file=current_origin_file,
                    origin_library=current_origin_library,
                )
                self._record_variables(
                    list(module.localvariables or []),
                    module_path=child_module_path,
                    display_module_path=child_display_path,
                    kind=self._symbol_kind_local(),
                    origin_file=current_origin_file,
                    origin_library=current_origin_library,
                )
                if record_frame_code:
                    self._record_scope_references(
                        module.moduledef,
                        context=frame_context,
                        source_file=current_origin_file,
                        source_library=current_origin_library,
                    )
                    self._record_call_signatures(
                        module.moduledef,
                        module_path=child_module_path,
                        source_file=current_origin_file,
                        source_library=current_origin_library,
                    )
                    self._record_scope_references(
                        module.modulecode,
                        context=frame_context,
                        source_file=current_origin_file,
                        source_library=current_origin_library,
                    )
                    self._record_call_signatures(
                        module.modulecode,
                        module_path=child_module_path,
                        source_file=current_origin_file,
                        source_library=current_origin_library,
                    )
                else:
                    self._record_scope_references(
                        module.moduledef,
                        context=frame_context,
                        source_file=current_origin_file,
                        source_library=current_origin_library,
                        variable_filter=frame_variable_filter,
                    )
                    self._record_scope_references(
                        module.modulecode,
                        context=frame_context,
                        source_file=current_origin_file,
                        source_library=current_origin_library,
                        variable_filter=frame_variable_filter,
                    )
                self._walk_submodules(
                    module.submodules or [],
                    parent_context=frame_context,
                    module_path=child_module_path,
                    display_module_path=child_display_path,
                    current_origin_file=current_origin_file,
                    current_origin_library=current_origin_library,
                    record_frame_code=record_frame_code,
                )
                continue

            child_module_path = (*module_path, module.header.name)
            child_display_path = (
                *display_module_path,
                decorate_segment(module.header.name, "MT", module.moduletype_name),
            )
            moduletype = try_resolve_instance_typedef(
                self.base_picture,
                module,
                self._moduletype_index,
                self.unavailable_libraries,
                current_library=parent_context.current_library,
            )
            if moduletype is None:
                continue
            if not self._is_root_origin(moduletype.origin_file, moduletype.origin_lib):
                continue
            typedef_context = self.context_builder.build_for_typedef(
                moduletype,
                module,
                parent_context=parent_context,
                module_path=list(child_module_path),
                display_module_path=list(child_display_path),
            )
            self._record_variables(
                list(moduletype.moduleparameters or []),
                module_path=child_module_path,
                display_module_path=child_display_path,
                kind=self._symbol_kind_parameter(),
                origin_file=moduletype.origin_file,
                origin_library=moduletype.origin_lib,
            )
            self._record_variables(
                list(moduletype.localvariables or []),
                module_path=child_module_path,
                display_module_path=child_display_path,
                kind=self._symbol_kind_local(),
                origin_file=moduletype.origin_file,
                origin_library=moduletype.origin_lib,
            )
            self._record_scope_references(
                moduletype.moduledef,
                context=typedef_context,
                source_file=moduletype.origin_file,
                source_library=moduletype.origin_lib,
            )
            self._record_call_signatures(
                moduletype.moduledef,
                module_path=child_module_path,
                source_file=moduletype.origin_file,
                source_library=moduletype.origin_lib,
            )
            self._record_scope_references(
                moduletype.modulecode,
                context=typedef_context,
                source_file=moduletype.origin_file,
                source_library=moduletype.origin_lib,
            )
            self._record_call_signatures(
                moduletype.modulecode,
                module_path=child_module_path,
                source_file=moduletype.origin_file,
                source_library=moduletype.origin_lib,
            )
            self._walk_submodules(
                moduletype.submodules or [],
                parent_context=typedef_context,
                module_path=child_module_path,
                display_module_path=child_display_path,
                current_origin_file=moduletype.origin_file,
                current_origin_library=moduletype.origin_lib,
                record_frame_code=id(moduletype) not in self._known_typedef_ids,
            )

    def _walk_moduletype_defs(
        self: SemanticIndexHost,
        moduletype_defs: list[ModuleTypeDef],
        *,
        parent_context: ScopeContext,
    ) -> None:
        for moduletype in moduletype_defs:
            if not self._is_root_origin(moduletype.origin_file, moduletype.origin_lib):
                continue
            module_path = (moduletype.name,)
            display_module_path = (decorate_segment(moduletype.name, "MT"),)
            synthetic_instance = ModuleTypeInstance(
                header=self._synthetic_module_header(moduletype.name),
                moduletype_name=moduletype.name,
            )
            typedef_context = self.context_builder.build_for_typedef(
                moduletype,
                synthetic_instance,
                parent_context=parent_context,
                module_path=list(module_path),
                display_module_path=list(display_module_path),
            )
            self._record_variables(
                list(moduletype.moduleparameters or []),
                module_path=module_path,
                display_module_path=display_module_path,
                kind=self._symbol_kind_parameter(),
                origin_file=moduletype.origin_file,
                origin_library=moduletype.origin_lib,
            )
            self._record_variables(
                list(moduletype.localvariables or []),
                module_path=module_path,
                display_module_path=display_module_path,
                kind=self._symbol_kind_local(),
                origin_file=moduletype.origin_file,
                origin_library=moduletype.origin_lib,
            )
            self._record_scope_references(
                moduletype.moduledef,
                context=typedef_context,
                source_file=moduletype.origin_file,
                source_library=moduletype.origin_lib,
            )
            self._record_call_signatures(
                moduletype.moduledef,
                module_path=module_path,
                source_file=moduletype.origin_file,
                source_library=moduletype.origin_lib,
            )
            self._record_scope_references(
                moduletype.modulecode,
                context=typedef_context,
                source_file=moduletype.origin_file,
                source_library=moduletype.origin_lib,
            )
            self._record_call_signatures(
                moduletype.modulecode,
                module_path=module_path,
                source_file=moduletype.origin_file,
                source_library=moduletype.origin_lib,
            )
            self._walk_submodules(
                moduletype.submodules or [],
                parent_context=typedef_context,
                module_path=module_path,
                display_module_path=display_module_path,
                current_origin_file=moduletype.origin_file,
                current_origin_library=moduletype.origin_lib,
            )


__all__ = ["SemanticIndexReferenceSupportMixin"]

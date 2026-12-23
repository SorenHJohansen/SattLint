from __future__ import annotations

from collections.abc import Sequence as SequenceABC
from collections.abc import Set
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    Sequence,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SingleModule,
    Tail,
    Variable,
    VarRef,
)

from ..resolution import AccessKind, ScopeContext, decorate_segment
from ..resolution.paths import CanonicalPath
from ..utils.casefolding import identifier_key
from .framework import (
    AnalysisContext,
    AnalysisSharedArtifacts,
    Issue,
    empty_issues,
    format_report_header,
)
from .sfc._sfc_guard_logic import conflict_rep, paths_conflict
from .shared.dependency_moduletype_usage import (
    DependencyParameterUsage,
    DependencyUsageKey,
    dependency_mapping_accesses,
    dependency_parameter_usage,
)
from .shared.instance_paths import typedefs_to_walk_from_root
from .variables import VariablesAnalyzer
from .variables._variables_picture_display_support import build_typedef_root_context

if TYPE_CHECKING:
    from ..models.project_graph import ProjectGraph

_SAME_CYCLE_PARALLEL_READ_WRITE_KIND = "same_cycle_parallel_read_write_hazard"
_SAME_CYCLE_PARALLEL_WRITE_KIND = "sfc_parallel_write_race"


type ParallelKey = tuple[tuple[str, ...], str, int]


@dataclass(frozen=True, slots=True)
class _CycleEvent:
    kind: AccessKind
    canonical_path: CanonicalPath
    state_access: str | None = None


@dataclass(frozen=True, slots=True)
class _ParallelMeta:
    module_path: list[str]
    sequence_name: str
    parallel_id: int


@dataclass
class SameCycleReport:
    name: str
    issues: list[Issue] = field(default_factory=empty_issues)

    def summary(self) -> str:
        if not self.issues:
            lines = format_report_header("Same-cycle hazards", self.name, status="ok")
            lines.append("No same-cycle hazards found.")
            return "\n".join(lines)

        lines = format_report_header("Same-cycle hazards", self.name, status="issues")
        lines.append(f"Issues: {len(self.issues)}")
        lines.append("")
        lines.append("Findings:")
        for issue in self.issues:
            location = ".".join(issue.module_path or [self.name])
            lines.append(f"  - [{location}] {issue.message}")
        return "\n".join(lines)


class SameCycleAnalyzer(VariablesAnalyzer):
    def __init__(
        self,
        base_picture: BasePicture,
        *,
        debug: bool = False,
        unavailable_libraries: set[str] | None = None,
        analyzed_target_is_library: bool = False,
        selected_issue_kinds: Set[str] | None = None,
        shared_artifacts: AnalysisSharedArtifacts | None = None,
        graph: ProjectGraph | None = None,
    ) -> None:
        super().__init__(
            base_picture,
            debug=debug,
            fail_loudly=False,
            unavailable_libraries=unavailable_libraries,
            analyzed_target_is_library=analyzed_target_is_library,
            include_dependency_moduletype_usage=analyzed_target_is_library,
            shared_artifacts=shared_artifacts,
            graph=graph,
            library_dependencies=None if graph is None else graph.view.library_dependencies(),
            source_dependencies=None if graph is None else graph.view.source_dependencies(),
        )
        self._selected_same_cycle_issue_kinds = (
            None if selected_issue_kinds is None else frozenset(selected_issue_kinds)
        )
        self._report_issues: list[Issue] = []
        self._parallel_events: dict[ParallelKey, dict[int, list[_CycleEvent]]] = {}
        self._parallel_meta: dict[ParallelKey, _ParallelMeta] = {}
        self._parallel_stack: list[tuple[ParallelKey, int]] = []
        self._parallel_counter = 0
        self._current_seq_name = "<unnamed>"
        self._active_typedefs: set[str] = set()
        self._dependency_param_usage_cache: dict[DependencyUsageKey, DependencyParameterUsage] = {}

    # pyright: ignore[reportIncompatibleMethodOverride]
    def run(  # type: ignore[override]
        self,
        apply_alias_back_propagation: bool = True,
        limit_to_module_path: list[str] | None = None,
    ) -> SameCycleReport:
        root_context = self.context_builder.build_for_basepicture()
        root_path = [self.bp.header.name]
        self._contexts_by_module_path[tuple(root_path)] = root_context
        self._walk_module_code(self.bp.modulecode, root_context, root_path)
        self._walk_modules(self.bp.submodules or [], root_context, root_path)

        # A moduletype the picture invokes was already walked where it runs, so
        # its own parallel nodes are recorded once. Types that only reference
        # each other's bodies have no invocation; one member of each such group
        # is walked from a synthetic root so the group is not skipped entirely.
        root_typedefs = [
            moduletype
            for moduletype in self.bp.moduletype_defs or []
            if self._is_from_root_origin(
                getattr(moduletype, "origin_file", None),
                getattr(moduletype, "origin_lib", None),
            )
        ]
        for moduletype in typedefs_to_walk_from_root(self.bp, root_typedefs):
            path = [self.bp.header.name, f"TypeDef:{moduletype.name}"]
            context = build_typedef_root_context(self, moduletype, path)
            self._walk_root_typedef(moduletype, context, path)

        self._collect_parallel_branch_hazards()
        self._report_issues.sort(
            key=lambda issue: (
                issue.kind,
                tuple(issue.module_path or ()),
                issue.message,
            )
        )
        return SameCycleReport(name=self.bp.header.name, issues=self._report_issues)

    def _record_assignment_effect_flow(self, target_ref: str, expr: object, context: ScopeContext) -> None:
        del target_ref, expr, context

    def _record_function_call_effect_flow(
        self,
        fn_name: str | None,
        args: SequenceABC[Tail],
        context: ScopeContext,
    ) -> None:
        del fn_name, args, context

    def _mark_var_by_basename(
        self,
        base_name: str | None,
        env: dict[str, Variable],
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        del env
        if not base_name:
            return
        context = self._contexts_by_module_path.get(tuple(path))
        if context is None:  # pragma: no cover - every walked path is registered first
            return
        self._mark_ref_access(base_name, context, path, AccessKind.READ, is_ui_read=is_ui_read)

    def _mark_ref_access(
        self,
        full_ref: str,
        context: ScopeContext,
        path: list[str],
        kind: AccessKind,
        *,
        is_ui_read: bool = False,
        state_access: str | None = None,
    ) -> None:
        del is_ui_read
        variable, field_path, decl_module_path, _decl_display = context.resolve_variable(full_ref)
        if variable is None:
            return

        canonical = CanonicalPath(
            (
                *decl_module_path,
                variable.name,
                *(part for part in field_path.split(".") if part),
            )
        )
        event = _CycleEvent(
            kind=kind,
            canonical_path=canonical,
            state_access=state_access,
        )

        for parallel_key, branch_index in self._parallel_stack:
            branch_events = self._parallel_events.setdefault(parallel_key, {})
            branch_events.setdefault(branch_index, []).append(event)

    def _walk_stmt_or_expr(
        self,
        obj: object,
        context: ScopeContext,
        path: list[str],
        *,
        is_ui_read: bool = False,
    ) -> None:
        # The base walker keeps only the reference name. A scan-start ``:Old``
        # read is not a hazard against a write in another parallel branch, so
        # the state qualifier has to survive into the cycle event.
        if isinstance(obj, VarRef):
            if obj.name:
                self._mark_ref_access(
                    obj.name,
                    context,
                    path,
                    AccessKind.READ,
                    state_access=obj.state,
                )
            return
        super()._walk_stmt_or_expr(obj, context, path, is_ui_read=is_ui_read)

    def _should_collect_issue_kind(self, *issue_kinds: str) -> bool:
        if self._selected_same_cycle_issue_kinds is None:
            return True
        return any(issue_kind in self._selected_same_cycle_issue_kinds for issue_kind in issue_kinds)

    def _child_display_path(
        self,
        child: SingleModule | FrameModule | ModuleTypeInstance,
        parent_context: ScopeContext,
    ) -> list[str]:
        child_name = child.header.name
        if isinstance(child, SingleModule):
            return [*parent_context.display_module_path, decorate_segment(child_name, "SM")]
        if isinstance(child, FrameModule):
            return [*parent_context.display_module_path, decorate_segment(child_name, "FM")]
        return [
            *parent_context.display_module_path,
            decorate_segment(child_name, "MT", moduletype_name=child.moduletype_name),
        ]

    def _walk_modules(
        self,
        children: list[SingleModule | FrameModule | ModuleTypeInstance],
        parent_context: ScopeContext,
        parent_path: list[str],
    ) -> None:
        for child in children:
            child_path = [*parent_path, child.header.name]
            child_display_path = self._child_display_path(child, parent_context)
            if isinstance(child, SingleModule):
                child_context = self.context_builder.build_for_single(
                    child,
                    parent_context,
                    module_path=child_path,
                    display_module_path=child_display_path,
                )
                self._contexts_by_module_path[tuple(child_path)] = child_context
                self._walk_module_code(child.modulecode, child_context, child_path)
                self._walk_modules(child.submodules or [], child_context, child_path)
                continue

            if isinstance(child, FrameModule):
                frame_context = self.context_builder.build_for_frame(
                    child,
                    parent_context,
                    module_path=child_path,
                    display_module_path=child_display_path,
                )
                self._contexts_by_module_path[tuple(child_path)] = frame_context
                self._walk_module_code(child.modulecode, frame_context, child_path)
                self._walk_modules(child.submodules or [], frame_context, child_path)
                continue

            self._walk_moduletype_instance(child, parent_context, child_path, child_display_path)

    def _walk_root_typedef(
        self,
        moduletype: ModuleTypeDef,
        context: ScopeContext,
        module_path: list[str],
    ) -> None:
        typedef_key = identifier_key(moduletype.name)
        if typedef_key in self._active_typedefs:  # pragma: no cover - root typedefs are unique
            return
        self._active_typedefs.add(typedef_key)
        try:
            self._walk_module_code(moduletype.modulecode, context, module_path)
            self._walk_modules(moduletype.submodules or [], context, module_path)
        finally:
            self._active_typedefs.discard(typedef_key)

    def _walk_moduletype_instance(
        self,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext,
        child_path: list[str],
        child_display_path: list[str],
    ) -> None:
        moduletype = self.context_builder.resolve_moduletype(
            instance.moduletype_name,
            current_library=parent_context.current_library,
            current_file=getattr(parent_context, "current_file", None),
        )
        if moduletype is None:
            return

        if not self._is_from_root_origin(
            getattr(moduletype, "origin_file", None),
            getattr(moduletype, "origin_lib", None),
        ):
            self._record_dependency_mapping_accesses(instance, moduletype, parent_context, child_path)
            return

        typedef_key = identifier_key(moduletype.name)
        if typedef_key in self._active_typedefs:
            return

        context = self.context_builder.build_for_typedef(
            moduletype,
            instance,
            parent_context,
            module_path=child_path,
            display_module_path=child_display_path,
        )
        self._contexts_by_module_path[tuple(child_path)] = context
        self._active_typedefs.add(typedef_key)
        try:
            self._walk_module_code(moduletype.modulecode, context, child_path)
            self._walk_modules(moduletype.submodules or [], context, child_path)
        finally:
            self._active_typedefs.discard(typedef_key)

    def _record_dependency_mapping_accesses(
        self,
        instance: ModuleTypeInstance,
        moduletype: ModuleTypeDef,
        parent_context: ScopeContext,
        child_path: list[str],
    ) -> None:
        if not self._parallel_stack:
            return
        usage = self._dependency_parameter_usage(moduletype)
        for access in dependency_mapping_accesses(instance, usage):
            kind = AccessKind.WRITE if access.is_write else AccessKind.READ
            self._mark_ref_access(access.source_ref, parent_context, child_path, kind)

    def _dependency_parameter_usage(self, moduletype: ModuleTypeDef) -> DependencyParameterUsage:
        return dependency_parameter_usage(
            self.bp,
            moduletype,
            cache=self._dependency_param_usage_cache,
            shared_artifacts=self._shared_artifacts,
            unavailable_libraries=self.unavailable_libraries,
            analyzed_target_is_library=self.analyzed_target_is_library,
            debug=self.debug,
            session=self.context_builder.session,
        )

    def _walk_module_code(
        self,
        modulecode: ModuleCode | None,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        if modulecode is None:
            return

        for sequence in modulecode.sequences or []:
            label = f"SQ:{getattr(sequence, 'name', '<unnamed>')}"
            self._push_site(label)
            try:
                self._walk_sequence(sequence, context, path)
            finally:
                self._pop_site()

    def _walk_sequence(self, sequence: Sequence, context: ScopeContext, path: list[str]) -> None:
        previous_seq_name = self._current_seq_name
        self._current_seq_name = getattr(sequence, "name", "<unnamed>")
        try:
            self._walk_sequence_nodes(sequence.code or [], context, path)
        finally:
            self._current_seq_name = previous_seq_name

    def _walk_sequence_nodes(
        self,
        nodes: SequenceABC[SFCBodyItem],
        context: ScopeContext,
        path: list[str],
    ) -> None:
        for node in nodes:
            if isinstance(node, SFCStep):
                self._walk_step(node, context, path)
                continue

            if isinstance(node, SFCTransition):
                if self._parallel_stack:
                    self._push_site(f"TRANS:{node.name or '<unnamed>'}")
                    try:
                        self._walk_stmt_or_expr(node.condition, context, path)
                    finally:
                        self._pop_site()
                continue

            if isinstance(node, SFCAlternative):
                for branch_index, branch in enumerate(node.branches or []):
                    self._push_site(f"ALT:BRANCH:{branch_index}")
                    try:
                        self._walk_sequence_nodes(branch or [], context, path)
                    finally:
                        self._pop_site()
                continue

            if isinstance(node, SFCParallel):
                self._walk_parallel(node, context, path)
                continue

            if isinstance(node, SFCSubsequence):
                self._push_site(f"SUBSEQ:{getattr(node, 'name', '<unnamed>')}")
                try:
                    self._walk_sequence_nodes(node.body or [], context, path)
                finally:
                    self._pop_site()
                continue

            if isinstance(node, SFCTransitionSub):
                self._push_site(f"TRANS-SUB:{getattr(node, 'name', '<unnamed>')}")
                try:
                    self._walk_sequence_nodes(node.body or [], context, path)
                finally:
                    self._pop_site()
                continue

    def _walk_step(
        self,
        step: SFCStep,
        context: ScopeContext,
        path: list[str],
    ) -> None:
        if not self._parallel_stack:
            return
        base = f"STEP:{step.name}"
        for phase, statements in (
            ("ENTER", step.code.enter or []),
            ("ACTIVE", step.code.active or []),
            ("EXIT", step.code.exit or []),
        ):
            self._push_site(f"{base}:{phase}")
            try:
                for statement in statements:
                    self._walk_stmt_or_expr(statement, context, path)
            finally:
                self._pop_site()

    def _walk_parallel(self, node: SFCParallel, context: ScopeContext, path: list[str]) -> None:
        self._parallel_counter += 1
        parallel_id = self._parallel_counter
        parallel_key: ParallelKey = (tuple(path), self._current_seq_name, parallel_id)
        self._parallel_meta.setdefault(
            parallel_key,
            _ParallelMeta(
                module_path=path.copy(),
                sequence_name=self._current_seq_name,
                parallel_id=parallel_id,
            ),
        )

        for branch_index, branch in enumerate(node.branches or []):
            self._push_site(f"PAR:BLOCK:{parallel_id}")
            self._push_site(f"PAR:BRANCH:{branch_index}")
            self._parallel_stack.append((parallel_key, branch_index))
            try:
                self._walk_sequence_nodes(branch or [], context, path)
            finally:
                self._parallel_stack.pop()
                self._pop_site()
                self._pop_site()

    def _collect_parallel_branch_hazards(self) -> None:
        for parallel_key, branch_events in self._parallel_events.items():
            write_conflicts: dict[tuple[str, ...], CanonicalPath] = {}
            read_write_conflicts: dict[tuple[str, ...], CanonicalPath] = {}
            branch_ids = sorted(branch_events)
            for index, left_branch in enumerate(branch_ids):
                for right_branch in branch_ids[index + 1 :]:
                    for left_event in branch_events[left_branch]:
                        for right_event in branch_events[right_branch]:
                            if not paths_conflict(left_event.canonical_path, right_event.canonical_path):
                                continue
                            if _is_scan_start_read(left_event) or _is_scan_start_read(right_event):
                                continue
                            representative = conflict_rep(left_event.canonical_path, right_event.canonical_path)
                            if left_event.kind is AccessKind.WRITE and right_event.kind is AccessKind.WRITE:
                                write_conflicts.setdefault(representative.key(), representative)
                                continue
                            if AccessKind.WRITE in {left_event.kind, right_event.kind}:
                                read_write_conflicts.setdefault(representative.key(), representative)

            for conflict_key in tuple(write_conflicts):
                read_write_conflicts.pop(conflict_key, None)

            meta = self._parallel_meta.get(parallel_key)
            sequence_name = meta.sequence_name if meta is not None else "<unnamed>"
            module_path = meta.module_path if meta is not None else list(parallel_key[0])
            parallel_id = meta.parallel_id if meta is not None else None

            if read_write_conflicts and self._should_collect_issue_kind(_SAME_CYCLE_PARALLEL_READ_WRITE_KIND):
                conflict_list = sorted(str(path) for path in read_write_conflicts.values())
                preview = self._preview_list(conflict_list)
                self._report_issues.append(
                    Issue(
                        kind=_SAME_CYCLE_PARALLEL_READ_WRITE_KIND,
                        message=(
                            f"Parallel branches in sequence {sequence_name!r} both read and write the same variable(s): {preview}"
                        ),
                        module_path=module_path,
                        data={
                            "sequence": sequence_name,
                            "parallel_id": parallel_id,
                            "conflicts": conflict_list,
                            "site": f"SQ:{sequence_name} > PAR:BLOCK:{parallel_id}",
                            "context": preview,
                        },
                    )
                )

            if write_conflicts and self._should_collect_issue_kind(_SAME_CYCLE_PARALLEL_WRITE_KIND):
                conflict_list = sorted(str(path) for path in write_conflicts.values())
                preview = self._preview_list(conflict_list)
                self._report_issues.append(
                    Issue(
                        kind=_SAME_CYCLE_PARALLEL_WRITE_KIND,
                        message=(
                            f"Parallel branches in sequence {sequence_name!r} write to the same variable(s): {preview}"
                        ),
                        module_path=module_path,
                        data={
                            "sequence": sequence_name,
                            "parallel_id": parallel_id,
                            "conflicts": conflict_list,
                            "site": f"SQ:{sequence_name} > PAR:BLOCK:{parallel_id}",
                            "context": preview,
                        },
                    )
                )

    def _preview_list(self, values: list[str]) -> str:
        preview = ", ".join(values[:6])
        if len(values) <= 6:
            return preview
        return f"{preview}, ... (+{len(values) - 6} more)"


def _is_scan_start_read(event: _CycleEvent) -> bool:
    """Whether the event reads the value the scanner had at the start of the scan.

    ``:Old`` is captured before any branch runs, so a write in another parallel
    branch cannot affect the value this read observes.
    """
    return event.kind is AccessKind.READ and event.state_access == "old"


def analyze_same_cycle(
    base_picture: BasePicture,
    analysis_context: AnalysisContext | None = None,
    debug: bool = False,
    unavailable_libraries: set[str] | None = None,
    analyzed_target_is_library: bool = False,
    selected_issue_kinds: Set[str] | None = None,
    graph: ProjectGraph | None = None,
) -> SameCycleReport:
    effective_graph = graph
    if effective_graph is None and analysis_context is not None:
        effective_graph = analysis_context.graph
    analyzer = SameCycleAnalyzer(
        base_picture,
        debug=debug,
        unavailable_libraries=unavailable_libraries,
        analyzed_target_is_library=analyzed_target_is_library,
        selected_issue_kinds=selected_issue_kinds,
        shared_artifacts=(analysis_context.shared_artifacts if analysis_context is not None else None),
        graph=effective_graph,
    )
    return analyzer.run()


__all__ = [
    "SameCycleAnalyzer",
    "SameCycleReport",
    "analyze_same_cycle",
]


def run(context: AnalysisContext) -> SameCycleReport:
    """Run the analyzer from the registry's single context contract."""
    return analyze_same_cycle(
        context.base_picture,
        analysis_context=context,
        debug=context.debug,
        unavailable_libraries=context.unavailable_libraries,
        analyzed_target_is_library=context.target_is_library,
    )

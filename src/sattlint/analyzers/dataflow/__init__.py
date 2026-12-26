from __future__ import annotations

from collections.abc import Mapping
from functools import cached_property
from typing import cast

from sattlint.parser_api import (
    BasePicture,
    CodeItem,
    FloatLiteral,
    FrameModule,
    IntLiteral,
    ModuleTypeDef,
    ModuleTypeInstance,
    RecordGraph,
    RecordType,
    SFCFork,
    SingleModule,
    SLExpression,
    Variable,
    VarRef,
    format_expr,
)

from ...core.call_signatures import resolve_call_signature
from ...models.project_graph import ProjectGraph
from ...resolution import ContextBuilder, ScopeContext, build_record_graph, resolve_record_type
from ...utils.casefolding import identifier_key
from ..framework import AnalysisContext, AnalysisSharedArtifacts, AnalyzerLifecycleMixin, Issue, SimpleReport
from ..shared._array_builtins import get_dynamic_array_builtin_spec
from ..shared.variable_utils import matches_root_origin
from ._dataflow_common import (
    INITIALIZED,
    OLD_PREFIX,
    PENDING_PREFIX,
    UNKNOWN,
    ConstantTrace,
    PendingWrite,
    ResolvedRef,
    ScalarValue,
    StateMap,
)
from ._dataflow_conditions import DataflowConditionMixin
from ._dataflow_issue_reporting import DataflowIssueReportingMixin
from ._dataflow_scope_support import resolve_variable_in_scope
from ._dataflow_state import DataflowStateMixin
from ._dataflow_traversal import DataflowTraversalMixin

_format_expr = format_expr


class DataflowAnalyzer(
    AnalyzerLifecycleMixin,
    DataflowIssueReportingMixin,
    DataflowTraversalMixin,
    DataflowConditionMixin,
    DataflowStateMixin,
):
    _analyzed_target_is_library: bool

    def __init__(
        self,
        base_picture: BasePicture,
        unavailable_libraries: set[str] | None = None,
        analyzed_target_is_library: bool = False,
        shared_artifacts: AnalysisSharedArtifacts | None = None,
        graph: ProjectGraph | None = None,
    ) -> None:
        self.bp = base_picture
        self._initialize_lifecycle(trace_namespace="dataflow", status_prefix="Analyzing dataflow")
        self._unavailable_libraries = unavailable_libraries or set()
        self._analyzed_target_is_library = analyzed_target_is_library
        variable_artifacts = shared_artifacts.variable_analysis if shared_artifacts is not None else None
        self.record_graph: RecordGraph = (
            variable_artifacts.record_graph
            if variable_artifacts is not None
            else build_record_graph(base_picture, graph=graph)
        )
        self._type_graph = self.record_graph
        self.context_builder = ContextBuilder(
            base_picture=base_picture,
            type_graph=self.record_graph,
            graph=graph,
        )
        self._issues: list[Issue] = []
        self._final_root_state: StateMap = {}
        self._site_stack: list[str] = []
        self._active_typedefs: set[str] = set()
        self._reported_dead_overwrite: set[tuple[tuple[str, ...], str, str]] = set()
        self._conditional_entry_writes: list[set[PendingWrite]] = []
        self._reported_conflicting_constants: set[tuple[tuple[str, ...], str, str]] = set()
        self._reported_scan_cycle_stale_read: set[tuple[tuple[str, ...], str, str]] = set()
        self._reported_scan_cycle_implicit_new: set[tuple[tuple[str, ...], str, str]] = set()
        self._mutated_symbols: set[tuple[str, ...]] = set()
        self._unmapped_interface_parameter_ids: set[int] = set()
        self._scope_children: dict[
            ScopeContext,
            tuple[SingleModule | FrameModule | ModuleTypeInstance, ...],
        ] = {}
        self._mapped_source_keys_cache: dict[ScopeContext, frozenset[tuple[str, ...]]] = {}
        self._external_scope_keys_cache: dict[ScopeContext, frozenset[tuple[str, ...]]] = {}
        self._external_scan_keys_cache: dict[ScopeContext, frozenset[tuple[str, ...]]] = {}

    @cached_property
    def _resolved_ref_cache(self) -> dict[tuple[ScopeContext, str, str | None], ResolvedRef | None]:
        return {}

    @cached_property
    def _state_flag_cache(self) -> dict[int, tuple[Variable, dict[tuple[str, str | None], bool | None]]]:
        return {}

    @cached_property
    def _record_type_cache(self) -> dict[tuple[str, str | None], RecordType | None]:
        return {}

    @property
    def issues(self) -> list[Issue]:
        return self._issues

    @property
    def unavailable_libraries(self) -> set[str]:
        return self._unavailable_libraries

    def seed_state(
        self,
        state: StateMap,
        module_path: list[str],
        variables: list[Variable],
    ) -> StateMap:
        return self._seed_state(state, module_path, variables)

    def build_single_context(
        self,
        mod: SingleModule,
        parent_context: ScopeContext,
        module_path: list[str],
    ) -> ScopeContext:
        return self._build_single_context(mod, parent_context, module_path)

    def build_typedef_context(
        self,
        moduletype: ModuleTypeDef,
        instance: ModuleTypeInstance,
        parent_context: ScopeContext,
        module_path: list[str],
    ) -> ScopeContext:
        return self._build_typedef_context(moduletype, instance, parent_context, module_path)

    def analyze_block(
        self,
        statements: list[CodeItem],
        context: ScopeContext,
        module_path: list[str],
        state: StateMap,
    ) -> StateMap:
        return self._analyze_block(statements, context, module_path, state)

    def evaluate_condition(
        self,
        condition: SLExpression | None,
        context: ScopeContext,
        module_path: list[str],
        state: StateMap,
    ) -> bool | None:
        return self._evaluate_condition(condition, context, module_path, state)

    def _apply_call_side_effects(
        self,
        function_name: str | None,
        args: list[SLExpression],
        context: ScopeContext,
        state: StateMap,
    ) -> StateMap:
        if not function_name:
            return state

        signature = resolve_call_signature(function_name)
        if signature is None:
            return state

        next_state = state.copy()
        array_spec = get_dynamic_array_builtin_spec(function_name)
        if array_spec is not None and array_spec.dataflow_mutates_array and len(args) > array_spec.array_index:
            resolved_array = self._resolve_ref(args[array_spec.array_index], context)
            if resolved_array is not None and resolved_array.state_access != "old":
                next_state = self._apply_write_target(
                    resolved_array,
                    UNKNOWN,
                    next_state,
                    module_path=context.module_path,
                    treat_as_root_overwrite=True,
                )

        for index, argument in enumerate(args):
            if index >= len(signature.parameters) or not signature.parameters[index].is_output:
                continue
            resolved = self._resolve_ref(argument, context)
            if resolved is None:
                continue
            if resolved.state_access == "old":
                continue
            next_state = self._apply_write_target(
                resolved,
                UNKNOWN,
                next_state,
                module_path=context.module_path,
            )
        return next_state

    def _write_target(
        self,
        target: SLExpression,
        value: ScalarValue | object,
        context: ScopeContext,
        state: StateMap,
    ) -> StateMap:
        resolved = self._resolve_ref(target, context)
        if resolved is None:
            return state

        return self._apply_write_target(
            resolved,
            value,
            state,
            module_path=context.module_path,
        )

    def _read_resolved_value(
        self,
        resolved: ResolvedRef,
        module_path: list[str],
        state: StateMap,
    ) -> ScalarValue | object:
        if resolved.state_access != "old":
            self._consume_pending_reads(state, resolved)
            self._mark_constant_trace_read(state, resolved.symbol_key)
        if resolved.state_access == "old":
            return self._read_old_value(resolved, state)
        value = state.get(resolved.key, UNKNOWN)
        if value is UNKNOWN and resolved.key != resolved.root_key:
            value = state.get(resolved.root_key, UNKNOWN)

        if value is UNKNOWN:
            return UNKNOWN

        if value is INITIALIZED:
            return UNKNOWN

        return value

    def _read_old_value(
        self,
        resolved: ResolvedRef,
        state: StateMap,
    ) -> ScalarValue | object:
        """Return a ``:Old`` value only when the symbol is provably untouched.

        ``:Old`` is the value at the start of the scan. Once the analyzed code
        has written the symbol, or its current value has been invalidated as
        externally writable, the next scan's ``:Old`` is not the declaration
        default and must stay unknown.
        """
        if resolved.symbol_key in self._mutated_symbols or resolved.symbol_root_key in self._mutated_symbols:
            return UNKNOWN
        value = state.get(resolved.key, UNKNOWN)
        if value is UNKNOWN and resolved.key != resolved.root_key:
            value = state.get(resolved.root_key, UNKNOWN)
        if value is UNKNOWN or value is INITIALIZED:
            return UNKNOWN
        return value

    def _resolve_ref(self, expr: SLExpression | str, context: ScopeContext) -> ResolvedRef | None:
        if isinstance(expr, VarRef):
            full_name = expr.name
            raw_state_access = expr.state
            requested_state_access = raw_state_access if isinstance(raw_state_access, str) else None
        elif isinstance(expr, str):
            full_name = expr
            requested_state_access = None
        else:
            return None
        cache_key = (context, full_name, requested_state_access)
        try:
            return self._resolved_ref_cache[cache_key]
        except KeyError:
            pass
        variable, field_path, decl_path, _decl_display_path = resolve_variable_in_scope(context, full_name)
        if variable is None:
            self._resolved_ref_cache[cache_key] = None
            return None
        resolved_state = self._resolve_state_flag(
            variable,
            field_path,
            library=context.current_library,
        )
        display_name = full_name if not requested_state_access else f"{full_name}:{requested_state_access.title()}"
        state_access = requested_state_access
        if requested_state_access and resolved_state is not None and not resolved_state:
            state_access = None
        symbol_key = self._state_key(decl_path, variable.name, field_path)
        symbol_root_key = self._state_key(decl_path, variable.name, "")
        key = symbol_key
        root_key = symbol_root_key
        if state_access == "old":
            key = self._old_state_key(symbol_key)
            root_key = self._old_state_key(symbol_root_key)
        resolved_ref = ResolvedRef(
            key=key,
            root_key=root_key,
            symbol_key=symbol_key,
            symbol_root_key=symbol_root_key,
            display_name=display_name,
            base_display_name=full_name,
            state_access=state_access,
            is_state_variable=bool(resolved_state),
        )
        self._resolved_ref_cache[cache_key] = resolved_ref
        return resolved_ref

    def _resolve_state_flag(
        self,
        variable: Variable,
        field_path: str,
        *,
        library: str | None = None,
    ) -> bool | None:
        """Resolve a field's STATE flag.

        A STATE declaration covers every field reached through it, so the
        declaration's flag is combined with each field's flag instead of being
        replaced by the last field. A field without its own flag therefore
        keeps the declaration's answer.

        ``library`` is the library whose code references the variable; it keeps
        same-named records from different libraries on their own layouts. This
        analyzer has no warning channel, so an undecidable record name leaves
        the flag unresolved instead of guessing a layout. The declaration's own
        flag is still known in that case and is returned unchanged.
        """
        entry = self._state_flag_cache.get(id(variable))
        if entry is None:
            flag_cache: dict[tuple[str, str | None], bool | None] = {}
            self._state_flag_cache[id(variable)] = (variable, flag_cache)
        else:
            flag_cache = entry[1]
        cache_key = (field_path, library)
        if cache_key in flag_cache:
            return flag_cache[cache_key]
        resolved_state = getattr(variable, "state", None)
        current_datatype = getattr(variable, "datatype", None)
        for field_name in (segment for segment in field_path.split(".") if segment):
            if current_datatype is None or not isinstance(current_datatype, str):
                break
            record_graph = getattr(self, "record_graph", None) or getattr(self, "_type_graph", None)
            record_key = (current_datatype, library)
            try:
                record = self._record_type_cache[record_key]
            except KeyError:
                record = cast(RecordType | None, resolve_record_type(record_graph, current_datatype, library=library))
                self._record_type_cache[record_key] = record
            field = record.field(field_name) if record is not None else None
            if record is None or field is None:
                break
            current_datatype = field.datatype
            library = record.owner.library
            resolved_state = bool(resolved_state) or bool(field.state)
        flag_cache[cache_key] = resolved_state
        return resolved_state

    def _compare_values(self, left: ScalarValue, operator: str, right: ScalarValue) -> bool | None:
        try:
            if operator == "==":
                return left == right
            if operator == "<>":
                return left != right
            if operator == "<":
                return left < right  # type: ignore[operator]
            if operator == ">":
                return left > right  # type: ignore[operator]
            if operator == "<=":
                return left <= right  # type: ignore[operator]
            if operator == ">=":
                return left >= right  # type: ignore[operator]
        except TypeError:
            return None
        return None

    def _apply_arithmetic(
        self,
        operator: str,
        left: ScalarValue,
        right: ScalarValue,
    ) -> ScalarValue | object:
        if isinstance(left, bool) or isinstance(right, bool):
            return UNKNOWN
        if not isinstance(left, int | float) or not isinstance(right, int | float):
            return UNKNOWN
        if operator == "+":
            return left + right
        if operator == "-":
            return left - right
        if operator == "*":
            return left * right
        if operator == "/":
            if right == 0:
                return UNKNOWN
            return left / right
        return UNKNOWN

    def _static_literal(self, value: SLExpression | Mapping[str, str | None] | None) -> ScalarValue | object:
        if isinstance(value, IntLiteral):
            return int(value)
        if isinstance(value, FloatLiteral):
            return float(value)
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return value
        if isinstance(value, str):
            return value
        return UNKNOWN

    def _state_key(
        self,
        module_path: list[str],
        variable_name: str,
        field_path: str,
    ) -> tuple[str, ...]:
        segments = [identifier_key(segment) for segment in module_path]
        segments.append(identifier_key(variable_name))
        if field_path:
            segments.extend(identifier_key(segment) for segment in field_path.split(".") if segment)
        return tuple(segments)

    def _old_state_key(self, key: tuple[str, ...]) -> tuple[str, ...]:
        return OLD_PREFIX + key

    def _pending_state_key(self, key: tuple[str, ...]) -> tuple[str, ...]:
        return PENDING_PREFIX + key

    def _is_pending_state_key(self, key: tuple[str, ...]) -> bool:
        return bool(key) and key[0] == PENDING_PREFIX[0]

    def _expr_text(self, expr: SLExpression | None) -> str:
        return str(_format_expr(expr)).replace("\n", " ").strip()

    def _sequence_node_label(self, node: object) -> str:
        node_name = getattr(node, "name", None)
        if node_name:
            return f"{type(node).__name__}:{node_name}"
        if isinstance(node, SFCFork):
            return f"SFCFork:{','.join(node.targets)}"
        return type(node).__name__

    def _is_from_root_origin(
        self,
        origin_file: str | None,
        origin_lib: str | None = None,
    ) -> bool:
        return matches_root_origin(
            origin_file,
            getattr(self.bp, "origin_file", None),
            analyzed_target_is_library=self._analyzed_target_is_library,
            origin_lib=origin_lib,
            root_origin_lib=getattr(self.bp, "origin_lib", None),
        )

    def _site_str(self) -> str:
        return " > ".join(self._site_stack)

    def _push_site(self, label: str) -> None:
        if label:
            self._site_stack.append(label)

    def _pop_site(self) -> None:
        if self._site_stack:
            self._site_stack.pop()

    def _add_issue(
        self,
        *,
        kind: str,
        message: str,
        module_path: list[str],
        data: dict[str, object] | None = None,
    ) -> None:
        issue_data = dict(data or {})
        if "site" not in issue_data:
            site = self._site_str()
            if site:
                issue_data["site"] = site
        self._issues.append(
            Issue(
                kind=kind,
                message=message,
                module_path=module_path.copy(),
                data=issue_data or None,
            )
        )


def analyze_dataflow(
    base_picture: BasePicture,
    *,
    unavailable_libraries: set[str] | None = None,
    analyzed_target_is_library: bool = False,
    shared_artifacts: AnalysisSharedArtifacts | None = None,
    graph: ProjectGraph | None = None,
) -> SimpleReport:
    analyzer = DataflowAnalyzer(
        base_picture,
        unavailable_libraries=unavailable_libraries,
        analyzed_target_is_library=analyzed_target_is_library,
        shared_artifacts=shared_artifacts,
        graph=graph,
    )
    return SimpleReport(name=base_picture.header.name, issues=analyzer.run())


__all__ = [
    "INITIALIZED",
    "OLD_PREFIX",
    "PENDING_PREFIX",
    "UNKNOWN",
    "ConstantTrace",
    "DataflowAnalyzer",
    "DataflowConditionMixin",
    "DataflowIssueReportingMixin",
    "DataflowStateMixin",
    "DataflowTraversalMixin",
    "ResolvedRef",
    "ScalarValue",
    "StateMap",
    "analyze_dataflow",
    "run",
]


def run(context: AnalysisContext) -> SimpleReport:
    """Run the analyzer from the registry's single context contract."""
    return analyze_dataflow(
        context.base_picture,
        unavailable_libraries=context.unavailable_libraries,
        analyzed_target_is_library=context.target_is_library,
        shared_artifacts=context.shared_artifacts,
        graph=context.graph,
    )

"""Exact string inference engine with cursor-aware builtin semantics.

Builds a module-scope context tree and solves exact string candidate values
(plus the cursor positions that drive builtin writes) via fixed-point
iteration. Cursor-aware builtin semantics live in `_string_operations.py`;
the shared value/state models live in `_string_models.py`.
"""

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnnecessaryIsInstance=false, reportPrivateUsage=false

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from sattlint.parser_api import (
    Assignment,
    BasePicture,
    BinOp,
    FrameModule,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    TernaryOp,
    UnaryOp,
    Variable,
    VarRef,
    is_string_simple_type,
)

from ..config.string_capacities import StringCapacities
from ..resolution.common import select_moduletype_def_strict, varname_base, varname_full
from ..resolution.scope import ScopeContext
from ..utils.casefolding import identifier_key
from ._string_models import (
    _MAX_CONTEXT_BUILD_DEPTH,
    _MAX_FIXED_POINT_PASSES,
    StringCandidate,
    StringInferenceResult,
    StringProvenanceSegment,
    StringSlotKey,
    _AbstractState,
    _IntResult,
    _noop_progress,
)
from ._string_operations import (
    _apply_int_operator,
    _concatenate_results,
    _copy_into_target,
    _cut_string_result,
    _extract_string_result,
    _insert_string_result,
    _merge_int_results,
    _merge_state_into,
    _merge_string_results,
    _normalize_int_result,
    _put_blanks_result,
    _read_string_result,
    _result_for_literal,
    _retarget_string_result,
    _set_cursor_positions,
    _transform_string_result,
    _unknown_string_result,
    _with_end_cursor,
)
from .shared._string_capacity import capacity_for_datatype
from .shared.statement_sites import iter_statement_sites
from .string_contexts import (
    AnalysisOriginScope,
    LiteralBinding,
    StringModuleContext,
    declared_variables,
    module_code,
    resolve_string_slot,
    resolve_string_target,
)

if TYPE_CHECKING:
    from ..models.project_graph import ProjectGraph

__all__ = ["ExactStringInferenceEngine", "StringCandidate", "StringInferenceResult", "StringProvenanceSegment"]


log = logging.getLogger("SattLint")

_CLEAR_STRING = identifier_key("clearstring")
_SET_STRING_POS = identifier_key("setstringpos")
_CUT_STRING = identifier_key("cutstring")
_COPY_STRING = identifier_key("copystring")
_COPY_STRING_NO_SORT = identifier_key("copystringnosort")
_CONCATENATE = identifier_key("concatenate")
_INSERT_STRING = identifier_key("insertstring")
_PUT_BLANKS = identifier_key("putblanks")
_EXTRACT_STRING = identifier_key("extractstring")
_NATIONAL_UPPER_CASE = identifier_key("nationaluppercase")
_NATIONAL_LOWER_CASE = identifier_key("nationallowercase")
_STRING_LENGTH = identifier_key("stringlength")
_GET_STRING_POS = identifier_key("getstringpos")
_MAX_STRING_LENGTH = identifier_key("maxstringlength")

_CURSOR_OR_TRIM_BUILTINS = frozenset({_CLEAR_STRING, _SET_STRING_POS, _CUT_STRING})
_COPY_OR_CONCATENATE_BUILTINS = frozenset({_COPY_STRING, _COPY_STRING_NO_SORT, _CONCATENATE})
_LENGTH_TRANSFORM_BUILTINS = frozenset({_INSERT_STRING, _PUT_BLANKS, _EXTRACT_STRING})
_NATIONAL_CASE_BUILTINS = frozenset({_NATIONAL_UPPER_CASE, _NATIONAL_LOWER_CASE})
_COPY_BUILTINS = frozenset({_COPY_STRING, _COPY_STRING_NO_SORT})


class ExactStringInferenceEngine:
    """Infers exact string candidates and cursor positions for module-scoped refs."""

    def __init__(
        self,
        base_picture: BasePicture,
        *,
        capacities: StringCapacities,
        graph: ProjectGraph | None = None,
        origin_scope: AnalysisOriginScope | None = None,
        progress_callback: Callable[[str], None] | None = None,
        debug: bool = False,
    ):
        self.base_picture = base_picture
        self.graph = graph
        self.debug = debug
        self._capacities = capacities
        #: When set, module types outside the analyzed unit are not walked or
        #: expanded. Their instance keeps a scope for name resolution, but no
        #: code, so a dependency's declarations never reach the checks.
        self._origin_scope = origin_scope
        self._context_build_depth = 0
        self._context_build_limit_reported = False
        self._progress_callback: Callable[[str], None] = (
            progress_callback if progress_callback is not None else _noop_progress
        )
        self._moduletype_index = _candidate_moduletype_index(base_picture, graph)
        self._contexts_by_path: dict[tuple[str, ...], StringModuleContext] = {}
        self._execution_contexts: list[StringModuleContext] = []
        # Every module type the tree resolves, keyed by declaration identity.
        self._resolved_typedefs: dict[tuple[str, str, str], ModuleTypeDef] = {}
        if self.debug:
            log.debug(
                "string-inference: building module context tree for root=%s (typedefs=%d)",
                base_picture.header.name,
                len(base_picture.moduletype_defs or []),
            )
        self._root_context = self._build_basepicture_context()
        self._collect_contexts(self._root_context)
        self._build_reachable_typedef_roots()
        if self.debug:
            log.debug(
                "string-inference: context tree built; %d contexts, %d executable, %d instantiated types",
                len(self._contexts_by_path),
                len(self._execution_contexts),
                len(self._resolved_typedefs),
            )
        self._initial_state = self._build_initial_state()
        self._solved_state: _AbstractState | None = None

    def _build_reachable_typedef_roots(self) -> None:
        """Add a declaration-path context for every type the tree instantiates.

        The merged project view carries every module type of every dependency
        library, and a large project has thousands. Expanding all of them used to
        produce hundreds of thousands of contexts for a tree that instantiates a
        few dozen types, and the length analysis then walked all of them on every
        fixpoint pass. A type the analyzed tree never instantiates has no module
        path to report against, so only reachable types get a root. Expanding one
        can reach further types, so this repeats until nothing new appears.
        """
        built: set[tuple[str, str, str]] = set()
        while True:
            pending = [moduletype for identity, moduletype in self._resolved_typedefs.items() if identity not in built]
            if not pending:
                return
            for moduletype in pending:
                built.add(_typedef_identity(moduletype))
                self._collect_contexts(self._build_typedef_root_context(moduletype))

    def infer(self, reference: str, *, module_path: tuple[str, ...] | list[str]) -> StringInferenceResult:
        self._ensure_solved()
        context = self._contexts_by_path.get(tuple(identifier_key(segment) for segment in module_path))
        if context is None:
            return StringInferenceResult()
        resolved = resolve_string_slot(context.scope, reference)
        if resolved is None or self._solved_state is None:
            return StringInferenceResult()
        return self._solved_state.string_values.get(
            resolved.key,
            _unknown_string_result(max_length=capacity_for_datatype(self._capacities, resolved.variable.datatype)),
        )

    def module_contexts(self) -> tuple[StringModuleContext, ...]:
        """Every module scope in the tree, including module type roots."""
        return tuple(self._contexts_by_path.values())

    def execution_contexts(self) -> tuple[StringModuleContext, ...]:
        """The module scopes that carry code, in execution order."""
        return tuple(self._execution_contexts)

    def _ensure_solved(self) -> None:
        if self._solved_state is not None:
            return
        state = self._initial_state.clone()
        precise_state = _precise_state(state)
        for pass_idx in range(_MAX_FIXED_POINT_PASSES):
            self._progress_callback(f"resolving string values: pass {pass_idx + 1}/{_MAX_FIXED_POINT_PASSES}")
            next_state = state.clone()
            written_string_keys: set[StringSlotKey] = set()
            written_int_keys: set[StringSlotKey] = set()
            for context in self._execution_contexts:
                updates = self._execute_module_context(context, state)
                for key, value in updates.string_values.items():
                    if key in written_string_keys:
                        next_state.string_values[key] = _merge_string_results(next_state.string_values[key], value)
                    else:
                        next_state.string_values[key] = value
                        written_string_keys.add(key)
                for key, value in updates.int_values.items():
                    if key in written_int_keys:
                        next_state.int_values[key] = _merge_int_results(next_state.int_values[key], value)
                    else:
                        next_state.int_values[key] = value
                        written_int_keys.add(key)
            if next_state == state:
                self._solved_state = next_state
                return
            next_precise_state = _precise_state(next_state)
            if next_precise_state == precise_state:
                # Only the unknown flags differ, and they are oscillating. Fold
                # both passes into a sound over-approximation and stop instead
                # of replaying every context until the pass cap.
                self._solved_state = _stabilize_unknown_flags(state, next_state)
                return
            precise_state = next_precise_state
            state = next_state
        self._solved_state = state

    def _build_basepicture_context(self) -> StringModuleContext:
        root_scope = ScopeContext(
            env={identifier_key(variable.name): variable for variable in self.base_picture.localvariables or []},
            param_mappings={},
            module_path=[self.base_picture.header.name],
            display_module_path=[self.base_picture.header.name],
            current_library=getattr(self.base_picture, "origin_lib", None),
            parent_context=None,
        )
        root = StringModuleContext(
            path=(self.base_picture.header.name,),
            scope=root_scope,
            node=self.base_picture,
            literal_bindings=(),
            origin_file=getattr(self.base_picture, "origin_file", None),
            origin_lib=getattr(self.base_picture, "origin_lib", None),
        )
        root.nested = tuple(self._build_child_context(root, child) for child in self.base_picture.submodules or [])
        return root

    def _build_typedef_root_context(self, moduletype: ModuleTypeDef) -> StringModuleContext:
        typedef_path = (self.base_picture.header.name, f"TypeDef:{moduletype.name}")
        env = {
            identifier_key(variable.name): variable
            for variable in [*(moduletype.moduleparameters or []), *(moduletype.localvariables or [])]
        }
        param_keys = {identifier_key(variable.name) for variable in moduletype.moduleparameters or []}
        scope = ScopeContext(
            env=env,
            param_mappings={},
            module_path=list(typedef_path),
            display_module_path=list(typedef_path),
            moduleparameter_keys=frozenset(param_keys),
            current_library=moduletype.origin_lib or getattr(self.base_picture, "origin_lib", None),
            parent_context=self._root_context.scope,
        )
        context = StringModuleContext(
            path=typedef_path,
            scope=scope,
            node=moduletype,
            literal_bindings=(),
            origin_file=getattr(moduletype, "origin_file", None),
            origin_lib=getattr(moduletype, "origin_lib", None),
        )
        context.nested = tuple(self._build_child_context(context, child) for child in moduletype.submodules or [])
        return context

    def _build_child_context(
        self,
        parent: StringModuleContext,
        child: SingleModule | FrameModule | ModuleTypeInstance,
    ) -> StringModuleContext:
        child_path = (*parent.path, child.header.name)
        if isinstance(child, SingleModule):
            scope = _build_single_scope(child, parent.scope, child_path)
            context = StringModuleContext(
                path=child_path,
                scope=scope,
                node=child,
                literal_bindings=_literal_bindings_for_mappings(child.parametermappings, "parameter_mapping_literal"),
                origin_file=parent.origin_file,
                origin_lib=parent.origin_lib,
            )
            context.nested = tuple(
                self._build_child_context(context, grandchild) for grandchild in child.submodules or []
            )
            return context

        if isinstance(child, FrameModule):
            frame_env = {
                identifier_key(variable.name): variable
                for variable in [*(child.moduleparameters or []), *(child.localvariables or [])]
            }
            frame_param_keys = {identifier_key(variable.name) for variable in child.moduleparameters or []}
            scope = ScopeContext(
                env=frame_env,
                param_mappings={},
                module_path=list(child_path),
                display_module_path=list(child_path),
                moduleparameter_keys=frozenset(frame_param_keys),
                current_library=parent.scope.current_library,
                parent_context=parent.scope,
            )
            context = StringModuleContext(
                path=child_path,
                scope=scope,
                node=child,
                literal_bindings=(),
                origin_file=parent.origin_file,
                origin_lib=parent.origin_lib,
            )
            context.nested = tuple(
                self._build_child_context(context, grandchild) for grandchild in child.submodules or []
            )
            return context

        resolved_typedef = _resolve_typedef_for_instance(
            self.base_picture,
            child,
            parent.scope.current_library,
            self._moduletype_index,
        )
        if resolved_typedef is None:
            scope = ScopeContext(
                env={},
                param_mappings={},
                module_path=list(child_path),
                display_module_path=list(child_path),
                current_library=parent.scope.current_library,
                parent_context=parent.scope,
            )
            return StringModuleContext(
                path=child_path,
                scope=scope,
                node=child,
                literal_bindings=(),
                origin_file=parent.origin_file,
                origin_lib=parent.origin_lib,
            )

        if self._origin_scope is not None and not self._origin_scope.includes(
            getattr(resolved_typedef, "origin_file", None),
            getattr(resolved_typedef, "origin_lib", None),
        ):
            # Keep the instance's scope so a mapping in the analyzed unit still
            # resolves, but do not walk the foreign body.
            scope = _build_typedef_scope(resolved_typedef, child, parent.scope, child_path)
            return StringModuleContext(
                path=child_path,
                scope=scope,
                node=child,
                literal_bindings=_literal_bindings_for_mappings(child.parametermappings, "parameter_mapping_literal"),
                origin_file=getattr(resolved_typedef, "origin_file", None),
                origin_lib=getattr(resolved_typedef, "origin_lib", None),
            )

        self._resolved_typedefs.setdefault(_typedef_identity(resolved_typedef), resolved_typedef)
        scope = _build_typedef_scope(resolved_typedef, child, parent.scope, child_path)
        self._context_build_depth += 1
        if self.debug:
            log.debug(
                "string-inference: expanding moduletype=%s into %s (depth=%d)",
                resolved_typedef.name,
                ".".join(child_path),
                self._context_build_depth,
            )

        if self._context_build_depth > _MAX_CONTEXT_BUILD_DEPTH:
            if not self._context_build_limit_reported:
                log.warning(
                    "string-inference: typedef expansion deeper than %d at %s; "
                    "possible recursive module-type instantiation (moduletype=%s) - "
                    "stopping expansion",
                    _MAX_CONTEXT_BUILD_DEPTH,
                    ".".join(child_path),
                    resolved_typedef.name,
                )
                self._context_build_limit_reported = True
            self._context_build_depth -= 1
            return StringModuleContext(
                path=child_path,
                scope=scope,
                node=resolved_typedef,
                literal_bindings=_literal_bindings_for_mappings(child.parametermappings, "parameter_mapping_literal"),
                origin_file=getattr(resolved_typedef, "origin_file", None),
                origin_lib=getattr(resolved_typedef, "origin_lib", None),
            )

        context = StringModuleContext(
            path=child_path,
            scope=scope,
            node=resolved_typedef,
            literal_bindings=_literal_bindings_for_mappings(child.parametermappings, "parameter_mapping_literal"),
            origin_file=getattr(resolved_typedef, "origin_file", None),
            origin_lib=getattr(resolved_typedef, "origin_lib", None),
        )
        context.nested = tuple(
            self._build_child_context(context, grandchild) for grandchild in resolved_typedef.submodules or []
        )
        self._context_build_depth -= 1
        return context

    def _collect_contexts(self, context: StringModuleContext) -> None:
        self._contexts_by_path[tuple(identifier_key(segment) for segment in context.path)] = context
        if module_code(context.node) is not None:
            self._execution_contexts.append(context)
        for child in context.nested:
            self._collect_contexts(child)

    def _build_initial_state(self) -> _AbstractState:
        state = _AbstractState()
        for context in self._contexts_by_path.values():
            alias_keys = frozenset(context.scope.param_mappings.keys())
            for variable in declared_variables(context.node):
                if identifier_key(variable.name) in alias_keys:
                    continue
                slot_key = _declaration_slot(context.path, variable.name)
                init_value = getattr(variable, "init_value", None)
                if isinstance(init_value, str) and is_string_simple_type(variable.datatype):
                    state.string_values[slot_key] = _result_for_literal(
                        init_value,
                        source_kind="initializer",
                        source_label=variable.name,
                        source_module_path=context.path,
                        max_length=capacity_for_datatype(self._capacities, variable.datatype),
                    )
                elif isinstance(init_value, int) and variable.datatype is ScalarDatatype.INTEGER:
                    state.int_values[slot_key] = _normalize_int_result(_IntResult((init_value,), False))

            for binding in context.literal_bindings:
                target_key = _local_slot_key(context.path, binding.target_ref)
                if target_key is None:
                    continue
                if isinstance(binding.source_literal, str):
                    target_name = varname_base(binding.target_ref)
                    target_variable = context.scope.env.get(target_name) if target_name is not None else None
                    capacity = (
                        capacity_for_datatype(self._capacities, target_variable.datatype)
                        if target_variable is not None
                        else None
                    )
                    state.string_values[target_key] = _result_for_literal(
                        binding.source_literal,
                        source_kind=binding.source_kind,
                        source_label=repr(binding.source_literal),
                        source_module_path=context.path,
                        max_length=capacity,
                    )
                elif isinstance(binding.source_literal, int):
                    state.int_values[target_key] = _normalize_int_result(_IntResult((binding.source_literal,), False))
        return state

    def _execute_module_context(self, context: StringModuleContext, state: _AbstractState) -> _AbstractState:
        local_state = state.clone()
        code = module_code(context.node)
        if code is not None:
            for event in iter_statement_sites(code):
                local_state = self._execute_statement(event.node, local_state, context.scope)
        changed_strings = {
            key: value for key, value in local_state.string_values.items() if state.string_values.get(key) != value
        }
        changed_ints = {
            key: value for key, value in local_state.int_values.items() if state.int_values.get(key) != value
        }
        return _AbstractState(string_values=changed_strings, int_values=changed_ints)

    def _execute_statement_list(
        self,
        statements: list[object] | tuple[object, ...],
        state: _AbstractState,
        scope: ScopeContext,
    ) -> _AbstractState:
        current = state
        for statement in statements:
            current = self._execute_statement(statement, current, scope)
        return current

    def _execute_statement(self, statement: object, state: _AbstractState, scope: ScopeContext) -> _AbstractState:
        if isinstance(statement, (list, tuple)):
            return self._execute_statement_list(statement, state, scope)
        if isinstance(statement, Assignment):
            return self._execute_assignment(statement.target, statement.value, state, scope)

        if isinstance(statement, FuncCallStmt):
            return self._execute_builtin_call(
                statement.call.name,
                list(statement.call.args),
                state,
                scope,
            )

        if isinstance(statement, IfStmt):
            branch_states: list[_AbstractState] = []
            for _condition, branch_body in statement.branches:
                branch_states.append(self._execute_statement_list(list(branch_body), state.clone(), scope))
            if statement.else_block:
                branch_states.append(self._execute_statement_list(list(statement.else_block), state.clone(), scope))
            if not branch_states:
                return state
            merged = branch_states[0].clone()
            for branch_state in branch_states[1:]:
                _merge_state_into(merged, branch_state)
            return merged

        return state

    def _execute_assignment(
        self,
        target_node: object,
        value_node: object,
        state: _AbstractState,
        scope: ScopeContext,
    ) -> _AbstractState:
        target_ref = varname_full(target_node)
        if not target_ref:
            return state
        target_slot = resolve_string_slot(scope, target_ref)
        if target_slot is None:
            return state
        next_state = state.clone()
        int_result = self._eval_int_expr(value_node, state, scope)
        string_result = self._eval_string_expr(value_node, state, scope)
        target_is_string = is_string_simple_type(target_slot.variable.datatype)
        target_is_integer = target_slot.variable.datatype is ScalarDatatype.INTEGER
        if target_is_string or (
            target_slot.key.field_path
            and (string_result.candidates or string_result.unknown_text)
            and not int_result.values
        ):
            next_state.string_values[target_slot.key] = _with_end_cursor(
                _retarget_string_result(
                    string_result, target_result=_read_string_result(state, target_slot, capacities=self._capacities)
                )
            )
            return next_state
        if int_result.values or (int_result.unknown and target_is_integer):
            next_state.int_values[target_slot.key] = int_result
            return next_state
        if string_result.candidates or string_result.unknown_text:
            next_state.string_values[target_slot.key] = _with_end_cursor(string_result)
            return next_state
        return next_state

    def _execute_builtin_call(
        self,
        raw_name: str,
        args: list[object],
        state: _AbstractState,
        scope: ScopeContext,
    ) -> _AbstractState:
        name = identifier_key(raw_name)
        next_state = state.clone()

        if name in _CURSOR_OR_TRIM_BUILTINS:
            return self._execute_cursor_or_trim_builtin(name, args, state, scope, next_state)
        if name in _COPY_OR_CONCATENATE_BUILTINS:
            return self._execute_copy_or_concatenate_builtin(name, args, state, scope, next_state)
        if name in _LENGTH_TRANSFORM_BUILTINS:
            return self._execute_length_transform_builtin(name, args, state, scope, next_state)
        if name in _NATIONAL_CASE_BUILTINS:
            return self._execute_national_case_builtin(name, args, state, scope, next_state)

        return next_state

    def _execute_cursor_or_trim_builtin(
        self,
        name: str,
        args: list[object],
        state: _AbstractState,
        scope: ScopeContext,
        next_state: _AbstractState,
    ) -> _AbstractState:

        if name == _CLEAR_STRING and len(args) >= 1:
            target_slot = resolve_string_target(scope, args[0])
            if target_slot is not None:
                target_result = _read_string_result(state, target_slot, capacities=self._capacities)
                next_state.string_values[target_slot.key] = StringInferenceResult(
                    candidates=(StringCandidate(text=""),),
                    cursor_positions=(1,),
                    max_length=capacity_for_datatype(self._capacities, target_slot.variable.datatype),
                    overflow_operations=target_result.overflow_operations,
                    overflow_examples=target_result.overflow_examples,
                )
            return next_state

        if name == _SET_STRING_POS and len(args) >= 2:
            target_slot = resolve_string_target(scope, args[0])
            if target_slot is not None:
                target_result = _read_string_result(state, target_slot, capacities=self._capacities)
                positions = self._eval_int_expr(args[1], state, scope)
                next_state.string_values[target_slot.key] = _set_cursor_positions(target_result, positions)
            return next_state

        if name == _CUT_STRING and len(args) >= 2:
            target_slot = resolve_string_target(scope, args[0])
            if target_slot is not None:
                target_result = _read_string_result(state, target_slot, capacities=self._capacities)
                length_result = self._eval_int_expr(args[1], state, scope)
                next_state.string_values[target_slot.key] = _cut_string_result(target_result, length_result)
            return next_state

        return next_state

    def _execute_copy_or_concatenate_builtin(
        self,
        name: str,
        args: list[object],
        state: _AbstractState,
        scope: ScopeContext,
        next_state: _AbstractState,
    ) -> _AbstractState:

        if name in _COPY_BUILTINS and len(args) >= 2:
            target_slot = resolve_string_target(scope, args[1])
            if target_slot is not None:
                source_result = self._eval_string_expr(args[0], state, scope)
                next_state.string_values[target_slot.key] = _copy_into_target(
                    source_result,
                    target_slot.variable.datatype,
                    capacities=self._capacities,
                    operation_name="CopyString" if name == _COPY_STRING else "CopyStringNoSort",
                    target_result=_read_string_result(state, target_slot, capacities=self._capacities),
                )
            return next_state

        if name == _CONCATENATE and len(args) >= 3:
            target_slot = resolve_string_target(scope, args[2])
            if target_slot is not None:
                left = self._eval_string_expr(args[0], state, scope)
                right = self._eval_string_expr(args[1], state, scope)
                target_result = _read_string_result(state, target_slot, capacities=self._capacities)
                next_state.string_values[target_slot.key] = _concatenate_results(
                    left,
                    right,
                    capacities=self._capacities,
                    target_result=target_result,
                    target_datatype=target_slot.variable.datatype,
                )
            return next_state

        return next_state

    def _execute_length_transform_builtin(
        self,
        name: str,
        args: list[object],
        state: _AbstractState,
        scope: ScopeContext,
        next_state: _AbstractState,
    ) -> _AbstractState:
        if name == _INSERT_STRING and len(args) >= 3:
            target_slot = resolve_string_target(scope, args[0])
            if target_slot is not None:
                target_result = _read_string_result(state, target_slot, capacities=self._capacities)
                source_result = self._eval_string_expr(args[1], state, scope)
                length_result = self._eval_int_expr(args[2], state, scope)
                next_state.string_values[target_slot.key] = _insert_string_result(
                    target_result,
                    source_result,
                    length_result,
                    capacities=self._capacities,
                    target_datatype=target_slot.variable.datatype,
                    operation_name="InsertString",
                )
            return next_state

        if name == _PUT_BLANKS and len(args) >= 2:
            target_slot = resolve_string_target(scope, args[0])
            if target_slot is not None:
                target_result = _read_string_result(state, target_slot, capacities=self._capacities)
                length_result = self._eval_int_expr(args[1], state, scope)
                next_state.string_values[target_slot.key] = _put_blanks_result(
                    target_result,
                    length_result,
                    capacities=self._capacities,
                    target_datatype=target_slot.variable.datatype,
                )
            return next_state

        if name == _EXTRACT_STRING and len(args) >= 3:
            target_slot = resolve_string_target(scope, args[0])
            if target_slot is not None:
                target_result = _read_string_result(state, target_slot, capacities=self._capacities)
                source_result = self._eval_string_expr(args[1], state, scope)
                length_result = self._eval_int_expr(args[2], state, scope)
                next_state.string_values[target_slot.key] = _extract_string_result(
                    source_result,
                    length_result,
                    capacities=self._capacities,
                    target_result=target_result,
                    target_datatype=target_slot.variable.datatype,
                    operation_name="ExtractString",
                )
            return next_state

        return next_state

    def _execute_national_case_builtin(
        self,
        name: str,
        args: list[object],
        state: _AbstractState,
        scope: ScopeContext,
        next_state: _AbstractState,
    ) -> _AbstractState:
        if len(args) >= 2:
            target_slot = resolve_string_target(scope, args[1])
            if target_slot is not None:
                source_result = self._eval_string_expr(args[0], state, scope)
                target_capacity = capacity_for_datatype(self._capacities, target_slot.variable.datatype)
                if name == _NATIONAL_UPPER_CASE:
                    next_state.string_values[target_slot.key] = _transform_string_result(
                        source_result,
                        str.upper,
                        target_capacity,
                        operation_name="NationalUpperCase",
                        target_result=_read_string_result(state, target_slot, capacities=self._capacities),
                    )
                else:
                    next_state.string_values[target_slot.key] = _transform_string_result(
                        source_result,
                        str.lower,
                        target_capacity,
                        operation_name="NationalLowerCase",
                        target_result=_read_string_result(state, target_slot, capacities=self._capacities),
                    )
            return next_state

        return next_state

    def _eval_string_expr(self, expr: object, state: _AbstractState, scope: ScopeContext) -> StringInferenceResult:
        if isinstance(expr, str):
            return _result_for_literal(
                expr,
                source_kind="literal",
                source_label=repr(expr),
                source_module_path=tuple(scope.module_path),
                max_length=len(expr),
            )

        if isinstance(expr, VarRef):
            ref_name = varname_full(expr)
            if not ref_name:
                return _unknown_string_result()
            resolved = resolve_string_slot(scope, ref_name)
            if resolved is None:
                return _unknown_string_result()
            return _read_string_result(state, resolved, capacities=self._capacities)

        if isinstance(expr, TernaryOp):
            merged = StringInferenceResult()
            for _condition, branch_expr in expr.branches:
                merged = _merge_string_results(merged, self._eval_string_expr(branch_expr, state, scope))
            if expr.else_expr is not None:
                merged = _merge_string_results(merged, self._eval_string_expr(expr.else_expr, state, scope))
            return merged

        return _unknown_string_result()

    def _eval_int_expr(self, expr: object, state: _AbstractState, scope: ScopeContext) -> _IntResult:
        if isinstance(expr, bool):
            return _IntResult()
        if isinstance(expr, int):
            return _normalize_int_result(_IntResult((expr,), False))

        if isinstance(expr, VarRef):
            ref_name = varname_full(expr)
            if not ref_name:
                return _IntResult(unknown=True)
            resolved = resolve_string_slot(scope, ref_name)
            if resolved is None:
                return _IntResult(unknown=True)
            return state.int_values.get(resolved.key, _IntResult(unknown=True))

        if isinstance(expr, FuncCall):
            name = identifier_key(expr.name)
            args = list(expr.args)
            if name == _STRING_LENGTH and args:
                source = self._eval_string_expr(args[0], state, scope)
                values = tuple(len(candidate.text) for candidate in source.candidates)
                return _normalize_int_result(_IntResult(values, source.unknown_text))
            if name == _GET_STRING_POS and args:
                source = self._eval_string_expr(args[0], state, scope)
                return _normalize_int_result(_IntResult(source.cursor_positions, source.unknown_cursor))
            if name == _MAX_STRING_LENGTH and args:
                source = self._eval_string_expr(args[0], state, scope)
                if source.max_length is None:
                    return _IntResult(unknown=source.unknown_max_length)
                return _normalize_int_result(_IntResult((source.max_length,), source.unknown_max_length))

        if isinstance(expr, BinOp):
            result = self._eval_int_expr(expr.left, state, scope)
            if expr.op == "-":
                tail = self._eval_int_expr(expr.right, state, scope)
                result = _apply_int_operator(result, "-", tail)
            else:
                tail = self._eval_int_expr(expr.right, state, scope)
                result = _apply_int_operator(result, expr.op, tail)
            return result

        if isinstance(expr, UnaryOp):
            if expr.op == "-":
                source = self._eval_int_expr(expr.operand, state, scope)
                return _normalize_int_result(
                    _IntResult(tuple(-value for value in source.values), source.unknown),
                )
            if expr.op == "+":
                return self._eval_int_expr(expr.operand, state, scope)

        if isinstance(expr, TernaryOp):
            merged = _IntResult()
            for _condition, branch_expr in expr.branches:
                merged = _merge_int_results(merged, self._eval_int_expr(branch_expr, state, scope))
            if expr.else_expr is not None:
                merged = _merge_int_results(merged, self._eval_int_expr(expr.else_expr, state, scope))
            return merged

        return _IntResult(unknown=True)


def _precise_state(
    state: _AbstractState,
) -> dict[StringSlotKey, tuple[tuple[StringCandidate, ...], tuple[int, ...], int | None]]:
    """The string values a pass must reproduce to be stable.

    Unknown flags are excluded because a cycle can flip them between passes
    without changing any candidate, cursor position, or declared capacity.
    Integer slots are excluded too: a counter that grows every scan is a
    legitimate SattLine value, and the string values are what this engine
    solves. A growing integer that feeds a string operation keeps that
    operation's result changing, so the string comparison still catches it.
    """
    return {
        key: (value.candidates, value.cursor_positions, value.max_length) for key, value in state.string_values.items()
    }


def _stabilize_unknown_flags(state: _AbstractState, next_state: _AbstractState) -> _AbstractState:
    """Fold two passes that differ only in unknown flags into one sound state.

    A flag that flipped in either direction is kept true, because the two
    passes disagree about whether the value is fully known.
    """
    string_values: dict[StringSlotKey, StringInferenceResult] = {}
    for key, value in next_state.string_values.items():
        previous = state.string_values.get(key)
        if previous is None:
            string_values[key] = value
            continue
        string_values[key] = StringInferenceResult(
            candidates=value.candidates,
            cursor_positions=value.cursor_positions,
            max_length=value.max_length,
            unknown_text=previous.unknown_text or value.unknown_text,
            unknown_cursor=previous.unknown_cursor or value.unknown_cursor,
            unknown_max_length=previous.unknown_max_length or value.unknown_max_length,
            overflow_operations=value.overflow_operations,
            overflow_examples=value.overflow_examples,
        )
    int_values: dict[StringSlotKey, _IntResult] = {}
    for key, value in next_state.int_values.items():
        previous = state.int_values.get(key)
        int_values[key] = _IntResult(
            values=value.values,
            unknown=value.unknown or (previous.unknown if previous is not None else False),
        )
    return _AbstractState(string_values=string_values, int_values=int_values)


def _candidate_moduletype_index(
    base_picture: BasePicture,
    graph: ProjectGraph | None,
) -> dict[str, tuple[ModuleTypeDef, ...]]:
    index: dict[str, list[ModuleTypeDef]] = {}
    seen: set[tuple[str, str, str]] = set()
    candidates = [*(base_picture.moduletype_defs or [])]
    if graph is not None:
        candidates.extend(graph.moduletype_defs.values())
    for moduletype in candidates:
        identity = (
            identifier_key(moduletype.name),
            identifier_key(moduletype.origin_lib or ""),
            identifier_key(moduletype.origin_file or ""),
        )
        if identity in seen:
            continue
        seen.add(identity)
        index.setdefault(identifier_key(moduletype.name), []).append(moduletype)
    return {key: tuple(value) for key, value in index.items()}


def _typedef_identity(moduletype: ModuleTypeDef) -> tuple[str, str, str]:
    return (
        identifier_key(moduletype.name),
        identifier_key(moduletype.origin_lib or ""),
        identifier_key(moduletype.origin_file or ""),
    )


def _resolve_typedef_for_instance(
    base_picture: BasePicture,
    instance: ModuleTypeInstance,
    current_library: str | None,
    moduletype_index: dict[str, tuple[ModuleTypeDef, ...]],
) -> ModuleTypeDef | None:
    matches = list(moduletype_index.get(identifier_key(instance.moduletype_name), ()))
    if not matches:
        return None
    try:
        return select_moduletype_def_strict(
            base_picture,
            instance.moduletype_name,
            matches,
            current_library=current_library,
            current_file=None,
        )
    except ValueError:
        return None


def _build_single_scope(mod: SingleModule, parent_scope: ScopeContext, module_path: tuple[str, ...]) -> ScopeContext:
    env = {
        identifier_key(variable.name): variable
        for variable in [*(mod.moduleparameters or []), *(mod.localvariables or [])]
    }
    param_keys = {identifier_key(variable.name) for variable in mod.moduleparameters or []}
    param_mappings = _field_aware_param_mappings(mod.parametermappings, parent_scope, param_keys)
    return ScopeContext(
        env=env,
        param_mappings=param_mappings,
        module_path=list(module_path),
        display_module_path=list(module_path),
        moduleparameter_keys=frozenset(param_keys),
        current_library=parent_scope.current_library,
        parent_context=parent_scope,
    )


def _build_typedef_scope(
    moduletype: ModuleTypeDef,
    instance: ModuleTypeInstance,
    parent_scope: ScopeContext,
    module_path: tuple[str, ...],
) -> ScopeContext:
    env = {
        identifier_key(variable.name): variable
        for variable in [*(moduletype.moduleparameters or []), *(moduletype.localvariables or [])]
    }
    param_keys = {identifier_key(variable.name) for variable in moduletype.moduleparameters or []}
    param_mappings = _field_aware_param_mappings(instance.parametermappings, parent_scope, param_keys)
    return ScopeContext(
        env=env,
        param_mappings=param_mappings,
        module_path=list(module_path),
        display_module_path=list(module_path),
        moduleparameter_keys=frozenset(param_keys),
        current_library=moduletype.origin_lib or parent_scope.current_library,
        parent_context=parent_scope,
    )


def _field_aware_param_mappings(
    mappings: list[ParameterMapping] | None,
    parent_scope: ScopeContext,
    param_keys: set[str],
) -> dict[str, tuple[Variable, str, list[str], list[str]]]:
    resolved: dict[str, tuple[Variable, str, list[str], list[str]]] = {}
    for parameter_mapping in mappings or []:
        target_name = varname_base(parameter_mapping.target)
        if not target_name or parameter_mapping.is_source_global:
            continue
        target_key = identifier_key(target_name)
        if target_key not in param_keys:
            continue
        full_source = varname_full(parameter_mapping.source)
        if not full_source:
            continue
        source_var, source_field_prefix, source_decl_path, source_decl_display_path = parent_scope.resolve_variable(
            full_source
        )
        if source_var is None:
            continue
        resolved[target_key] = (source_var, source_field_prefix, source_decl_path, source_decl_display_path)
    return resolved


def _literal_bindings_for_mappings(
    mappings: list[ParameterMapping] | None,
    source_kind: str,
) -> tuple[LiteralBinding, ...]:
    literal_bindings: list[LiteralBinding] = []
    for mapping in mappings or []:
        target_ref = varname_full(mapping.target)
        if not target_ref or mapping.source_literal is None:
            continue
        literal_bindings.append(
            LiteralBinding(
                target_ref=target_ref,
                source_literal=mapping.source_literal,
                source_kind=source_kind,
            )
        )
    return tuple(literal_bindings)


def _declaration_slot(module_path: tuple[str, ...], variable_name: str) -> StringSlotKey:
    return StringSlotKey(
        module_path=tuple(identifier_key(segment) for segment in module_path),
        variable_name=identifier_key(variable_name),
        field_path="",
    )


def _local_slot_key(module_path: tuple[str, ...], ref_name: str) -> StringSlotKey | None:
    if not ref_name:
        return None
    base_name, _, field_path = ref_name.partition(".")
    return StringSlotKey(
        module_path=tuple(identifier_key(segment) for segment in module_path),
        variable_name=identifier_key(base_name),
        field_path=identifier_key(field_path),
    )

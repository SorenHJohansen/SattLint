from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from sattlint.parser_api import (
    BasePicture,
    ContractMapping,
    ContractQueryError,
    FrameModule,
    MappingSource,
    MappingSourceKind,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    SingleModule,
    Variable,
    module_contract,
)

from ..resolution import (
    SemanticSession,
    varname_base,
    varname_full,
)
from ..resolution import (
    moduletype_label as format_moduletype_label,
)
from ..utils.casefolding import casefold_key, identifier_equal, identifier_key
from . import _alarm_path_traversal as _alarm_path_traversal_module
from ._alarm_composite_tags import (
    CompositeReferenceKind,
    CompositeTagCandidate,
    CompositeTagPart,
    composite_tag_display,
    composite_tag_fingerprint,
    composite_tag_issue_labels,
    composite_tag_rule,
    emit_composite_tag_issues,
    literal_signature,
)
from .framework import AnalysisContext, Issue, format_report_header
from .shared._walk_utils import walk_nested_modules_with_state
from .shared.variable_utils import matches_root_origin, merge_variable_env

_BOOLEAN_TYPE_KEY = identifier_key("boolean")

_TAG_PARAMETER_NAMES: tuple[str, ...] = tuple(identifier_key(name) for name in ("tag", "alarmtag", "eventtag"))
_PRIORITY_PARAMETER_NAMES: tuple[str, ...] = tuple(identifier_key(name) for name in ("priority", "severity"))
_CONDITION_PARAMETER_NAMES: tuple[str, ...] = tuple(
    identifier_key(name) for name in ("condition", "alarmcondition", "enablemodule", "enable", "active", "trigger")
)
_ISSUE_LABELS = {
    "alarm.duplicate_tag": "Duplicate alarm tags",
    **composite_tag_issue_labels(),
    "alarm.duplicate_condition": "Duplicate alarm conditions",
    "alarm.never_cleared": "Never-cleared alarm writes",
}

_ALARM_SOURCE_MODULETYPE_NAMES: frozenset[str] = frozenset(
    identifier_key(name)
    for name in {
        "event1",
        "event2",
        "event1advanced",
        "event2advanced",
        "eventdetector1",
        "eventdetector2",
    }
)


def _default_resolve_moduletype_def_strict(
    base_picture: BasePicture,
    moduletype_name: str,
    *,
    current_library: str | None = None,
    current_file: str | None = None,
    unavailable_libraries: set[str] | None = None,
    moduletype_index: object | None = None,
    library_dependencies: object | None = None,
    source_dependencies: object | None = None,
    respect_privacy: bool = True,
) -> ModuleTypeDef:
    del unavailable_libraries, moduletype_index, library_dependencies, source_dependencies, respect_privacy
    result = SemanticSession(base_picture).resolve_moduletype(
        moduletype_name,
        current_library=current_library,
        current_file=current_file,
    )
    if result.moduletype is None:
        raise ValueError(result.outcome.detail or f"Unknown moduletype {moduletype_name!r}")
    return result.moduletype


resolve_moduletype_def_strict = _default_resolve_moduletype_def_strict


_AlarmBooleanWriteSummary = _alarm_path_traversal_module.AlarmBooleanWriteSummary
_as_bool_literal = _alarm_path_traversal_module.as_bool_literal
_collect_alarm_boolean_writes = _alarm_path_traversal_module.collect_alarm_boolean_writes
_collect_boolean_literal_writes = _alarm_path_traversal_module.collect_boolean_literal_writes
_collect_boolean_writes = _alarm_path_traversal_module.collect_boolean_writes
_iter_modulecode_statements = _alarm_path_traversal_module.iter_modulecode_statements
_iter_sequence_node_statements = _alarm_path_traversal_module.iter_sequence_node_statements
_iter_sequence_statements = _alarm_path_traversal_module.iter_sequence_statements
_looks_like_alarm_reference = _alarm_path_traversal_module.looks_like_alarm_reference
_record_boolean_write = _alarm_path_traversal_module.record_boolean_write


@dataclass(frozen=True)
class _ParameterValue:
    status: str
    value: object | None = None
    source: str | None = None
    signature: str | None = None
    reference_kind: CompositeReferenceKind | None = None


@dataclass(frozen=True)
class _AlarmCandidate:
    module_path: list[str]
    instance_name: str
    moduletype_label: str
    tag_key: str | None
    tag_display: str | None
    priority_key: str | None
    priority_display: str | None
    condition_key: str | None
    condition_display: str | None


@dataclass
class AlarmIntegrityReport:
    basepicture_name: str
    issues: list[Issue]

    @property
    def name(self) -> str:
        return self.basepicture_name

    def summary(self) -> str:
        if not self.issues:
            lines = format_report_header("Alarm integrity", self.basepicture_name, status="ok")
            lines.append("No alarm integrity issues found.")
            return "\n".join(lines)

        counts = Counter(issue.kind for issue in self.issues)
        lines = format_report_header("Alarm integrity", self.basepicture_name, status="issues")
        lines.append(f"Issues: {len(self.issues)}")
        lines.append("")
        lines.append("Kinds:")
        for kind, label in _ISSUE_LABELS.items():
            count = counts.get(kind, 0)
            if count:
                lines.append(f"  - {label}: {count}")

        lines.append("")
        lines.append("Findings:")
        for issue in sorted(
            self.issues,
            key=lambda item: (
                item.kind,
                item.module_path or [],
                item.message,
            ),
        ):
            location = ".".join(issue.module_path or [self.basepicture_name])
            lines.append(f"  - [{location}] {issue.message}")
        return "\n".join(lines)


class AlarmIntegrityAnalyzer:
    def __init__(
        self,
        base_picture: BasePicture,
        unavailable_libraries: set[str] | None = None,
        *,
        analyzed_target_is_library: bool = False,
    ) -> None:
        self.bp = base_picture
        self._semantic = SemanticSession(base_picture)
        self._unavailable_libraries = unavailable_libraries or set()
        self._analyzed_target_is_library = analyzed_target_is_library
        self._issues: list[Issue] = []
        self._candidates: list[_AlarmCandidate] = []
        self._composite_tag_candidates: list[CompositeTagCandidate] = []
        self._module_writes: list[tuple[list[str], dict[str, Variable], dict[str, _AlarmBooleanWriteSummary]]] = []

    @property
    def issues(self) -> list[Issue]:
        return self._issues

    def run(self) -> list[Issue]:
        root_path = [self.bp.header.name]
        base_env = self._merge_env({}, self.bp.localvariables)

        self._check_module_code(
            self.bp.modulecode,
            root_path,
            base_env,
            self.bp.submodules or [],
            self.bp.origin_lib,
        )
        self._walk_modules(
            self.bp.submodules or [],
            parent_path=root_path,
            env=base_env,
            current_library=self.bp.origin_lib,
        )

        for moduletype in self.bp.moduletype_defs or []:
            if not self._is_from_root_origin(
                getattr(moduletype, "origin_file", None),
                getattr(moduletype, "origin_lib", None),
            ):
                continue
            self._walk_moduletype_def(moduletype, root_path, base_env)

        self._emit_duplicate_tag_issues()
        self._emit_duplicate_composite_tag_issues()
        self._emit_duplicate_condition_issues()
        self._emit_never_cleared_issues()
        return self._issues

    def _is_from_root_origin(self, origin_file: str | None, origin_lib: str | None = None) -> bool:
        return matches_root_origin(
            origin_file,
            getattr(self.bp, "origin_file", None),
            analyzed_target_is_library=self._analyzed_target_is_library,
            origin_lib=origin_lib,
            root_origin_lib=getattr(self.bp, "origin_lib", None),
        )

    def _merge_env(
        self,
        parent_env: dict[str, Variable],
        variables: list[Variable] | None,
    ) -> dict[str, Variable]:
        return merge_variable_env(parent_env, variables)

    def _walk_moduletype_def(
        self,
        moduletype: ModuleTypeDef,
        root_path: list[str],
        base_env: dict[str, Variable],
    ) -> None:
        path = [*root_path, f"TypeDef:{moduletype.name}"]
        env = self._merge_env(base_env, moduletype.moduleparameters)
        env = self._merge_env(env, moduletype.localvariables)
        self._check_module_code(
            moduletype.modulecode,
            path,
            env,
            moduletype.submodules or [],
            moduletype.origin_lib or self.bp.origin_lib,
        )
        self._walk_modules(
            moduletype.submodules or [],
            parent_path=path,
            env=env,
            current_library=moduletype.origin_lib or self.bp.origin_lib,
        )

    def _walk_modules(
        self,
        children: list[SingleModule | FrameModule | ModuleTypeInstance],
        parent_path: list[str],
        env: dict[str, Variable],
        current_library: str | None,
    ) -> None:
        def _build_single_state(
            child: SingleModule,
            _child_path: list[str],
            state: tuple[dict[str, Variable], str | None],
        ) -> tuple[dict[str, Variable], str | None]:
            child_env = self._merge_env(state[0], child.moduleparameters)
            child_env = self._merge_env(child_env, child.localvariables)
            return child_env, state[1]

        def _visit_single(
            child: SingleModule,
            child_path: list[str],
            state: tuple[dict[str, Variable], str | None],
        ) -> None:
            self._check_module_code(
                child.modulecode,
                child_path,
                state[0],
                child.submodules or [],
                state[1],
            )

        def _build_frame_state(
            child: FrameModule,
            _child_path: list[str],
            state: tuple[dict[str, Variable], str | None],
        ) -> tuple[dict[str, Variable], str | None]:
            frame_env = self._merge_env(state[0], child.moduleparameters)
            frame_env = self._merge_env(frame_env, child.localvariables)
            return frame_env, state[1]

        def _visit_frame(
            child: FrameModule,
            child_path: list[str],
            state: tuple[dict[str, Variable], str | None],
        ) -> None:
            self._check_module_code(
                child.modulecode,
                child_path,
                state[0],
                child.submodules or [],
                state[1],
            )

        def _visit_instance(
            child: ModuleTypeInstance,
            child_path: list[str],
            state: tuple[dict[str, Variable], str | None],
        ) -> None:
            candidate = self._collect_alarm_candidate(
                child,
                module_path=child_path,
                env=state[0],
                current_library=state[1],
            )
            if candidate is not None:
                self._candidates.append(candidate)
            self._collect_composite_tag_candidates(
                child,
                module_path=child_path,
                scope_key=tuple(child_path[:-1]),
                env=state[0],
                current_library=state[1],
            )

        walk_nested_modules_with_state(
            children,
            parent_path=parent_path,
            state=(env, current_library),
            build_single_state=_build_single_state,
            build_frame_state=_build_frame_state,
            visit_single=_visit_single,
            visit_frame=_visit_frame,
            visit_instance=_visit_instance,
        )

    def _collect_alarm_candidate(
        self,
        inst: ModuleTypeInstance,
        module_path: list[str],
        env: dict[str, Variable],
        current_library: str | None,
    ) -> _AlarmCandidate | None:
        mt_def = self._resolve_moduletype(inst, current_library)
        if mt_def is None or identifier_key(mt_def.name) not in _ALARM_SOURCE_MODULETYPE_NAMES:
            return None
        parameter_names = self._parameter_names(inst, mt_def)
        if not any(name in parameter_names for name in _TAG_PARAMETER_NAMES):
            return None
        if not any(name in parameter_names for name in _PRIORITY_PARAMETER_NAMES + _CONDITION_PARAMETER_NAMES):
            return None

        tag_name = self._pick_parameter_name(parameter_names, _TAG_PARAMETER_NAMES)
        priority_name = self._pick_parameter_name(parameter_names, _PRIORITY_PARAMETER_NAMES)
        condition_name = self._pick_parameter_name(parameter_names, _CONDITION_PARAMETER_NAMES)

        tag_value = (
            self._get_parameter_value(inst, mt_def, env, tag_name, module_path=module_path)
            if tag_name
            else _ParameterValue("unknown")
        )
        priority_value = (
            self._get_parameter_value(inst, mt_def, env, priority_name, module_path=module_path)
            if priority_name
            else _ParameterValue("unknown")
        )
        condition_value = (
            self._get_parameter_value(inst, mt_def, env, condition_name, module_path=module_path)
            if condition_name
            else _ParameterValue("unknown")
        )

        tag_key = self._tag_key(tag_value)
        priority_key = self._priority_key(priority_value)
        condition_key = self._condition_key(condition_value)

        if tag_key is None and priority_key is None and condition_key is None:
            return None

        moduletype_label = format_moduletype_label(mt_def)
        return _AlarmCandidate(
            module_path=module_path.copy(),
            instance_name=inst.header.name,
            moduletype_label=moduletype_label,
            tag_key=tag_key,
            tag_display=self._tag_display(tag_value),
            priority_key=priority_key,
            priority_display=self._value_display(priority_value),
            condition_key=condition_key,
            condition_display=self._condition_display(condition_value),
        )

    def _collect_composite_tag_candidates(
        self,
        inst: ModuleTypeInstance,
        module_path: list[str],
        scope_key: tuple[str, ...],
        env: dict[str, Variable],
        current_library: str | None,
    ) -> None:
        rule = composite_tag_rule(inst.moduletype_name)
        if rule is None:
            return
        mt_def = self._resolve_moduletype(inst, current_library)
        if mt_def is None:
            return
        parameter_names = self._parameter_names(inst, mt_def)
        for group in rule.groups:
            if not all(identifier_key(name) in parameter_names for name in group):
                continue
            values = [self._get_parameter_value(inst, mt_def, env, name, module_path=module_path) for name in group]
            parts = [
                CompositeTagPart(
                    status=value.status,
                    value=value.value,
                    display=self._tag_display(value),
                    signature=value.signature,
                    reference_kind=value.reference_kind,
                )
                for value in values
            ]
            fingerprint = composite_tag_fingerprint(parts)
            if fingerprint is None:
                continue
            all_literal = all(part.status == "resolved" and isinstance(part.value, str) for part in parts)
            self._composite_tag_candidates.append(
                CompositeTagCandidate(
                    module_path=tuple(module_path),
                    instance_name=inst.header.name,
                    scope_key=scope_key,
                    rule=rule,
                    fingerprint=fingerprint,
                    display=composite_tag_display(parts, rule, all_literal=all_literal),
                    all_literal=all_literal,
                )
            )

    def _resolve_moduletype(
        self,
        inst: ModuleTypeInstance,
        current_library: str | None,
    ) -> ModuleTypeDef | None:
        if resolve_moduletype_def_strict is not _default_resolve_moduletype_def_strict:
            try:
                return resolve_moduletype_def_strict(
                    self.bp,
                    inst.moduletype_name,
                    current_library=current_library,
                    unavailable_libraries=self._unavailable_libraries,
                )
            except ValueError:
                return None
        return self._semantic.resolve_moduletype(
            inst.moduletype_name,
            current_library=current_library,
        ).moduletype

    def _parameter_names(
        self,
        inst: ModuleTypeInstance,
        mt_def: ModuleTypeDef | None,
    ) -> set[str]:
        names: set[str] = set()
        if mt_def is not None:
            names = {identifier_key(variable.name) for variable in (mt_def.moduleparameters or [])}
        for mapping in inst.parametermappings or []:
            target_name = varname_base(mapping.target)
            if target_name:
                names.add(identifier_key(target_name))
        return names

    def _pick_parameter_name(
        self,
        available: set[str],
        wanted_names: tuple[str, ...],
    ) -> str | None:
        for name in wanted_names:
            if name in available:
                return name
        return None

    def _get_parameter_value(
        self,
        inst: ModuleTypeInstance,
        mt_def: ModuleTypeDef | None,
        env: dict[str, Variable],
        parameter_name: str,
        *,
        module_path: list[str] | None = None,
    ) -> _ParameterValue:
        contract_value = self._contract_parameter_value(
            inst,
            mt_def,
            env,
            parameter_name,
            module_path=module_path,
        )
        if contract_value is not None:
            return contract_value
        mapping = self._find_parameter_mapping(inst.parametermappings, parameter_name)
        if mapping is not None:
            resolved = self._resolve_mapping_value(mapping, env)
            if resolved is not None:
                return resolved
            return _ParameterValue(status="unresolved_mapping")

        if mt_def is None:
            return _ParameterValue(status="unknown")

        param = self._find_variable(mt_def.moduleparameters, parameter_name)
        if param is None:
            return _ParameterValue(status="unknown")
        if param.init_value is not None:
            return _ParameterValue(
                status="resolved",
                value=param.init_value,
                source=f"default parameter value on {format_moduletype_label(mt_def)}",
                signature=self._literal_signature(param.init_value),
            )
        return _ParameterValue(status="not_configured")

    def _contract_parameter_value(
        self,
        inst: ModuleTypeInstance,
        mt_def: ModuleTypeDef | None,
        env: dict[str, Variable],
        parameter_name: str,
        *,
        module_path: list[str] | None,
    ) -> _ParameterValue | None:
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
            return self._contract_mapping_value(mapping, env)
        if mt_def is None:
            return _ParameterValue(status="unknown")
        formal = next(
            (item for item in contract.formals if identifier_key(item.name) == wanted),
            None,
        )
        if formal is None:
            return _ParameterValue(status="unknown")
        if formal.initializer is not None:
            return _ParameterValue(
                status="resolved",
                value=formal.initializer,
                source=f"default parameter value on {format_moduletype_label(mt_def)}",
                signature=self._literal_signature(formal.initializer),
            )
        return _ParameterValue(status="not_configured")

    def _contract_mapping_value(
        self,
        mapping: ContractMapping,
        env: dict[str, Variable],
    ) -> _ParameterValue:
        if mapping.source_kind is MappingSourceKind.LITERAL:
            value = mapping.literal_value if mapping.literal_value is not None else mapping.source_literal
            if value is None:
                return _ParameterValue(status="unresolved_mapping")
            return _ParameterValue(
                status="resolved",
                value=value,
                source="literal parameter mapping",
                signature=self._literal_signature(value),
            )
        full_ref = ".".join(mapping.source_path) if mapping.source_path else (mapping.source_text or "")
        if not full_ref:
            return _ParameterValue(status="unresolved_mapping")
        signature = identifier_key(full_ref)
        if mapping.source_kind is MappingSourceKind.GLOBAL:
            return _ParameterValue(
                status="reference",
                source=f"GLOBAL {full_ref}",
                signature=signature,
                reference_kind="global",
            )
        if "." not in full_ref and ":" not in full_ref:
            variable = env.get(identifier_key(full_ref))
            if variable is not None and variable.init_value is not None:
                return _ParameterValue(
                    status="resolved",
                    value=variable.init_value,
                    source=f"init value of variable {variable.name}",
                    signature=signature,
                    reference_kind="local",
                )
        return _ParameterValue(
            status="reference",
            source=f"mapped variable reference {full_ref}",
            signature=signature,
            reference_kind="local",
        )

    def _find_parameter_mapping(
        self,
        mappings: list[ParameterMapping] | None,
        parameter_name: str,
    ) -> ParameterMapping | None:
        wanted = identifier_key(parameter_name)
        for mapping in mappings or []:
            target_name = varname_base(mapping.target)
            if target_name is not None and target_name == wanted:
                return mapping
        return None

    def _resolve_mapping_value(
        self,
        mapping: ParameterMapping,
        env: dict[str, Variable],
    ) -> _ParameterValue | None:
        if mapping.source_type == MappingSource.VALUE:
            return _ParameterValue(
                status="resolved",
                value=mapping.source_literal,
                source="literal parameter mapping",
                signature=self._literal_signature(mapping.source_literal),
            )

        full_ref = varname_full(mapping.source)
        if not full_ref:
            return None

        signature = identifier_key(full_ref)
        if mapping.is_source_global:
            return _ParameterValue(
                status="reference",
                source=f"GLOBAL {full_ref}",
                signature=signature,
                reference_kind="global",
            )

        if "." not in full_ref and ":" not in full_ref:
            variable = env.get(identifier_key(full_ref))
            if variable is not None and variable.init_value is not None:
                return _ParameterValue(
                    status="resolved",
                    value=variable.init_value,
                    source=f"init value of variable {variable.name}",
                    signature=signature,
                    reference_kind="local",
                )

        return _ParameterValue(
            status="reference",
            source=f"mapped variable reference {full_ref}",
            signature=signature,
            reference_kind="local",
        )

    def _find_variable(
        self,
        variables: list[Variable] | None,
        wanted_name: str,
    ) -> Variable | None:
        for variable in variables or []:
            if identifier_equal(variable.name, wanted_name):
                return variable
        return None

    def _tag_key(self, value: _ParameterValue) -> str | None:
        if isinstance(value.value, str) and value.value.strip():
            return f"tag:{casefold_key(value.value.strip())}"
        if value.signature:
            return f"ref:{value.signature}"
        return None

    def _tag_display(self, value: _ParameterValue) -> str | None:
        if isinstance(value.value, str) and value.value.strip():
            return value.value.strip()
        if value.source:
            return value.source
        return value.signature

    def _priority_key(self, value: _ParameterValue) -> str | None:
        if value.value is not None:
            return self._literal_signature(value.value)
        return None

    def _condition_key(self, value: _ParameterValue) -> str | None:
        if value.signature is None:
            return None
        if value.signature in {"literal:true", "literal:false", "literal:none"}:
            return None
        return value.signature

    def _condition_display(self, value: _ParameterValue) -> str | None:
        if value.source:
            return value.source
        return value.signature

    def _value_display(self, value: _ParameterValue) -> str | None:
        if value.value is not None:
            return repr(value.value)
        return value.source or value.signature

    def _literal_signature(self, value: object | None) -> str:
        return literal_signature(value)

    def _emit_duplicate_tag_issues(self) -> None:
        by_tag: dict[str, list[_AlarmCandidate]] = defaultdict(list)
        for candidate in self._candidates:
            if candidate.tag_key is not None:
                by_tag[candidate.tag_key].append(candidate)

        for candidates in by_tag.values():
            if len(candidates) < 2:
                continue
            tag_label = candidates[0].tag_display or "<unresolved tag>"
            locations = self._location_list(candidates)
            for candidate in candidates:
                self._issues.append(
                    Issue(
                        kind="alarm.duplicate_tag",
                        message=(
                            f"Alarm tag {tag_label!r} is configured more than once across alarm sources: {locations}."
                        ),
                        module_path=candidate.module_path.copy(),
                        data={
                            "tag": tag_label,
                            "locations": locations,
                            "site": ".".join(candidate.module_path),
                            "context": tag_label,
                        },
                    )
                )

    def _emit_duplicate_composite_tag_issues(self) -> None:
        self._issues.extend(
            emit_composite_tag_issues(
                self._composite_tag_candidates,
                basepicture_name=self.bp.header.name,
            )
        )

    def _emit_duplicate_condition_issues(self) -> None:
        by_condition: dict[str, list[_AlarmCandidate]] = defaultdict(list)
        for candidate in self._candidates:
            if candidate.condition_key is not None:
                by_condition[candidate.condition_key].append(candidate)

        for candidates in by_condition.values():
            if len(candidates) < 2:
                continue
            condition_label = candidates[0].condition_display or "<unresolved condition>"
            locations = self._location_list(candidates)
            for candidate in candidates:
                self._issues.append(
                    Issue(
                        kind="alarm.duplicate_condition",
                        message=(
                            f"Alarm condition {condition_label!r} is reused by multiple alarm sources: {locations}."
                        ),
                        module_path=candidate.module_path.copy(),
                        data={
                            "condition": condition_label,
                            "locations": locations,
                            "site": ".".join(candidate.module_path),
                            "context": condition_label,
                        },
                    )
                )

    def _check_module_code(
        self,
        modulecode: ModuleCode | None,
        module_path: list[str],
        env: dict[str, Variable],
        submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
        current_library: str | None = None,
    ) -> None:
        if modulecode is None:
            return

        writes = _collect_boolean_literal_writes(modulecode, env)
        self._record_submodule_clears(writes, submodules or [], env, current_library)
        self._module_writes.append((module_path.copy(), env, writes))

    def _emit_never_cleared_issues(self) -> None:
        """Report boolean alarm conditions that are only ever set to True.

        A variable is an alarm condition when an alarm source maps it as a
        condition parameter. The name-based fallback was both too broad (a
        command flag named ``AlarmReset``) and too narrow (``TempHigh`` mapped
        to an alarm source), so membership is structural now. Root globals are
        merged across modules so a clear in a sibling module counts.
        """
        condition_names: set[str] = set()
        for candidate in self._candidates:
            if candidate.condition_key:
                condition_names.add(identifier_key(candidate.condition_key))
            if candidate.condition_display:
                condition_names.add(identifier_key(candidate.condition_display))
        if not condition_names:
            return

        root_variables = {identifier_key(variable.name): variable for variable in self.bp.localvariables or []}
        root_values: dict[str, set[bool]] = {}
        root_first: dict[str, tuple[list[str], _AlarmBooleanWriteSummary]] = {}
        local_candidates: list[tuple[list[str], _AlarmBooleanWriteSummary]] = []
        for module_path, env, writes in self._module_writes:
            for entry in writes.values():
                display_key = identifier_key(entry.display)
                base_key = display_key.split(".", 1)[0]
                # A child local can shadow a root global. Compare the variable
                # object the write resolves through, not the name alone.
                written_variable = env.get(base_key)
                is_root_global = written_variable is not None and written_variable is root_variables.get(base_key)
                if is_root_global:
                    root_values.setdefault(display_key, set()).update(entry.values)
                    if True in entry.values:
                        root_first.setdefault(display_key, (module_path, entry))
                elif display_key in condition_names or base_key in condition_names:
                    local_candidates.append((module_path, entry))

        for display_key, values in sorted(root_values.items()):
            if True not in values or False in values:
                continue
            module_path, entry = root_first[display_key]
            self._append_never_cleared(module_path, entry)

        for module_path, entry in local_candidates:
            values = entry.values
            if True not in values or False in values:
                continue
            self._append_never_cleared(module_path, entry)

    def _append_never_cleared(self, module_path: list[str], entry: _AlarmBooleanWriteSummary) -> None:
        self._issues.append(
            Issue(
                kind="alarm.never_cleared",
                message=(
                    f"Alarm condition {entry.display!r} is only written with True and is never "
                    "explicitly cleared to False in this scope."
                ),
                module_path=module_path.copy(),
                data={
                    "variable": entry.display,
                    "site": ".".join(module_path),
                    "context": f"{entry.display} = TRUE",
                },
            )
        )

    def _record_submodule_clears(
        self,
        writes: dict[str, _AlarmBooleanWriteSummary],
        submodules: list[SingleModule | FrameModule | ModuleTypeInstance],
        env: dict[str, Variable],
        current_library: str | None,
    ) -> None:
        """Count a boundary variable as cleared when a child writes its parameter to False."""
        for child in submodules:
            if not isinstance(child, ModuleTypeInstance):
                continue
            mt_def = self._resolve_moduletype(child, current_library)
            if mt_def is None:
                continue
            false_parameters = self._parameters_written_false(mt_def)
            if not false_parameters:
                continue
            for mapping in child.parametermappings or []:
                target_name = varname_base(mapping.target)
                if target_name is None or target_name not in false_parameters:
                    continue
                if mapping.source_type == MappingSource.VALUE or mapping.is_source_global:
                    continue
                source_ref = varname_full(mapping.source)
                if not source_ref or not _looks_like_alarm_reference(source_ref, env):
                    continue
                entry = writes.setdefault(
                    identifier_key(source_ref),
                    _AlarmBooleanWriteSummary(display=source_ref),
                )
                entry.values.add(False)

    def _parameters_written_false(self, mt_def: ModuleTypeDef) -> set[str]:
        boolean_parameters = {
            identifier_key(variable.name)
            for variable in mt_def.moduleparameters or []
            if identifier_key(variable.datatype_text) == _BOOLEAN_TYPE_KEY
        }
        if not boolean_parameters:
            return set()
        mt_env = self._merge_env({}, mt_def.moduleparameters)
        mt_env = self._merge_env(mt_env, mt_def.localvariables)
        false_writes = _collect_boolean_literal_writes(mt_def.modulecode, mt_env)
        return {name for name in boolean_parameters if name in false_writes and False in false_writes[name].values}

    def _location_list(self, candidates: list[_AlarmCandidate]) -> list[str]:
        return sorted({".".join(candidate.module_path) for candidate in candidates})


def analyze_alarm_integrity(
    base_picture: BasePicture,
    debug: bool = False,
    unavailable_libraries: set[str] | None = None,
    analyzed_target_is_library: bool = False,
) -> AlarmIntegrityReport:
    _ = debug
    analyzer = AlarmIntegrityAnalyzer(
        base_picture,
        unavailable_libraries=unavailable_libraries,
        analyzed_target_is_library=analyzed_target_is_library,
    )
    analyzer.run()
    return AlarmIntegrityReport(
        basepicture_name=base_picture.header.name,
        issues=analyzer.issues,
    )


def run(context: AnalysisContext) -> AlarmIntegrityReport:
    """Run the analyzer from the registry's single context contract."""
    return analyze_alarm_integrity(
        context.base_picture,
        debug=context.debug,
        unavailable_libraries=context.unavailable_libraries,
        analyzed_target_is_library=context.target_is_library,
    )

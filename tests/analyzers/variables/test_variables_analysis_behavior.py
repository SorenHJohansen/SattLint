# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
"""Behavioral coverage for variable analysis caches, resolution, and secure scans."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    BoolOp,
    DataType,
    Equation,
    FrameModule,
    FuncCall,
    FuncCallStmt,
    IntLiteral,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    Sequence,
    SFCCodeBlocks,
    SFCStep,
    SFCTransition,
    SingleModule,
    SLExpression,
    Variable,
)

import sattlint.resolution.adapter as adapter_module
from sattlint.analyzers.framework import AnalysisContext
from sattlint.analyzers.shared.foundation import typedef_usage_key
from sattlint.analyzers.shared.instance_paths import rewrite_typedef_paths
from sattlint.analyzers.variables import IssueKind, VariablesAnalyzer, analyze_variables
from sattlint.analyzers.variables import _variables_access as access_module
from sattlint.analyzers.variables import _variables_contracts as contracts_module
from sattlint.analyzers.variables import _variables_effect_flow as effect_flow_module
from sattlint.analyzers.variables import _variables_execution as execution_module
from sattlint.analyzers.variables import _variables_submodules as submodules_module
from sattlint.analyzers.variables._variables_contracts import (
    moduletype_resolution_key,
)
from sattlint.analyzers.variables._variables_dependency_usage import (
    walk_dependency_typedef_secure_only,
)
from sattlint.analyzers.variables._variables_effect_flow import MappingPropagation
from sattlint.analyzers.variables._variables_mapping_refs import (
    AliasLinks,
    resolve_mapping_entry,
)
from sattlint.analyzers.variables._variables_read_before_write import _has_write_prefix
from sattlint.application.findings import build_source_index, extract_report_findings, locate_findings
from sattlint.application.inspect import load_inspect_target
from sattlint.models.usage import AccessKind as ModelAccessKind
from sattlint.models.usage import VariableUsage
from sattlint.parser_api import CodeItem, fold_identifier
from sattlint.resolution import AccessKind, CanonicalPath, ContextBuilder, ScopeContext
from sattlint.utils.casefolding import identifier_key, unit_key
from tests.helpers.equivalence_harness import (
    FindingInventory,
    SyntheticProject,
    assert_findings_equivalent,
    capture_findings,
    capture_variables_for_issue_kinds,
    config_for_project,
    filter_findings,
    write_equivalence_project,
)
from tests.helpers.variable_test_support import hdr as _hdr
from tests.helpers.variable_test_support import varref as _varref


def _h(name: str) -> ModuleHeader:
    return _hdr(name)


def _assign(target: str, value: SLExpression) -> Assignment:
    return Assignment(target=_varref(target), value=value)


def _call(name: str, *args: SLExpression) -> FuncCallStmt:
    return FuncCallStmt(call=FuncCall(name=name, args=args))


def _sequence(name: str, step_name: str, step_code: list[CodeItem], transition_name: str, read: str) -> Sequence:
    step = SFCStep(
        kind="step",
        name=step_name,
        code=SFCCodeBlocks(enter=step_code),
    )
    transition = SFCTransition(
        name=transition_name,
        condition=BoolOp(op="AND", operands=(_varref(read),)),
    )
    return Sequence(
        name=name,
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[step, transition],
    )


def _mapping(
    target: str, source: str | None, *, is_global: bool = False, literal: int | None = None
) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source_type=MappingSource.VARIABLE if source is not None else MappingSource.VALUE,
        is_duration=False,
        is_source_global=is_global,
        source=_varref(source) if source is not None else None,
        source_literal=literal,
    )


def _secure_dependency_picture() -> tuple[BasePicture, ModuleTypeDef, ModuleTypeDef]:
    inner = ModuleTypeDef(
        name="InnerDep",
        moduleparameters=[Variable(name="InnerInput", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="InnerCandidate", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    "InnerSeq",
                    "InnerStep",
                    [_assign("InnerCandidate", IntLiteral(1))],
                    "InnerGate",
                    "InnerCandidate",
                )
            ]
        ),
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    single = SingleModule(
        header=_h("NestedSingle"),
        localvariables=[Variable(name="SingleCandidate", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    "SingleSeq",
                    "SingleStep",
                    [_assign("SingleCandidate", IntLiteral(1))],
                    "SingleGate",
                    "SingleCandidate",
                )
            ]
        ),
        submodules=[],
        parametermappings=[],
    )
    frame = FrameModule(
        header=_h("NestedFrame"),
        localvariables=[Variable(name="FrameCandidate", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    "FrameSeq",
                    "FrameStep",
                    [_assign("FrameCandidate", IntLiteral(2))],
                    "FrameGate",
                    "FrameCandidate",
                )
            ]
        ),
        submodules=[],
    )
    dep = ModuleTypeDef(
        name="DepSfc",
        moduleparameters=[Variable(name="DepInput", datatype=ScalarDatatype.INTEGER)],
        localvariables=[
            Variable(name="Candidate", datatype=ScalarDatatype.INTEGER),
            Variable(name="Unconditional", datatype=ScalarDatatype.INTEGER),
            Variable(name="Other", datatype=ScalarDatatype.INTEGER),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
            Variable(name="ArrayVar", datatype=ScalarDatatype.INTEGER),
            Variable(name="RecordVar", datatype="ExternalRec"),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="ResetEq",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[_assign("Unconditional", IntLiteral(0))],
                )
            ],
            sequences=[
                _sequence(
                    "MainSeq",
                    "MainStep",
                    [
                        _assign("Candidate", IntLiteral(1)),
                        _assign("Unconditional", IntLiteral(2)),
                        _call("CopyVariable", _varref("Candidate"), _varref("Other"), _varref("Status")),
                        _call("CopyVariable", _varref("RecordVar"), _varref("Other"), _varref("Status")),
                        _call("InitVariable", _varref("Candidate"), _varref("Other")),
                        _call(
                            "CreateArray",
                            _varref("ArrayVar"),
                            IntLiteral(1),
                            IntLiteral(2),
                            _varref("Candidate"),
                            _varref("Status"),
                        ),
                        _call("ABS", _varref("Candidate")),
                        _call("UnknownFn", _varref("Candidate")),
                    ],
                    "MainGate",
                    "Candidate",
                )
            ],
        ),
        submodules=[
            single,
            frame,
            ModuleTypeInstance(
                header=_h("InnerInstance"),
                moduletype_name="InnerDep",
                parametermappings=[_mapping("InnerInput", "DepInput")],
            ),
            ModuleTypeInstance(
                header=_h("MissingInstance"),
                moduletype_name="MissingDep",
                parametermappings=[],
            ),
        ],
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    root_type = ModuleTypeDef(
        name="RootType",
        moduleparameters=[Variable(name="RootInput", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="RootLocal", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="RootEq",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[_assign("RootLocal", _varref("RootInput"))],
                )
            ]
        ),
        origin_file="RootLib.s",
    )
    root_record = DataType(
        name="RootRec",
        description=None,
        datecode=None,
        var_list=[Variable(name="Leaf", datatype=ScalarDatatype.INTEGER)],
        origin_file="RootLib.s",
    )
    bp = BasePicture(
        header=_h("RootLib"),
        datatype_defs=[root_record],
        moduletype_defs=[root_type, dep, inner],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
        origin_file="RootLib.s",
    )
    return bp, dep, inner


def test_non_consumer_sequence_dependency_is_secure_only_scanned_and_preserves_facts() -> None:
    bp, _dep, _inner = _secure_dependency_picture()
    updates: list[str] = []
    analyzer = VariablesAnalyzer(bp, analyzed_target_is_library=True, status_update_fn=updates.append)

    issues = analyzer.run()

    names = {issue.variable.name for issue in issues if issue.kind is IssueKind.SECURE_CANDIDATE}
    assert {"Candidate", "SingleCandidate", "InnerCandidate"} <= names
    assert "Unconditional" not in names
    assert not any(
        issue.kind is IssueKind.SECURE_CANDIDATE and issue.variable.name in {"DepInput", "Other", "RecordVar"}
        for issue in issues
    )
    assert identifier_key("RootType") in {key.name for key in analyzer.param_reads_by_typedef}
    assert identifier_key("RootInput") in analyzer.param_reads_by_typedef[typedef_usage_key(bp.moduletype_defs[0])]
    assert any("scanning dependency typedef" in update for update in updates)


def test_secure_only_walk_reuses_cached_contexts_and_skips_analyzed_types() -> None:
    bp, dep, inner = _secure_dependency_picture()
    analyzer = VariablesAnalyzer(bp, analyzed_target_is_library=True, include_dependency_moduletype_usage=True)
    first = walk_dependency_typedef_secure_only(analyzer, dep, ["RootLib", "TypeDef:DepSfc"])
    second = walk_dependency_typedef_secure_only(analyzer, dep, ["RootLib", "TypeDef:DepSfc"])
    assert second is first

    inner_key = typedef_usage_key(inner)
    analyzer._secure_dependency_contexts.pop(inner_key, None)
    analyzer._analyzed_dependency_typedefs.add(inner_key)
    analyzer._dependency_declaration_contexts[inner_key] = first
    assert walk_dependency_typedef_secure_only(analyzer, inner, ["RootLib", "TypeDef:InnerDep"]) is first


def test_non_consumer_sequence_dependency_walks_nested_dependency_instance_secure_only() -> None:
    bp, _dep, _inner = _secure_dependency_picture()
    analyzer = VariablesAnalyzer(bp, analyzed_target_is_library=True, include_dependency_moduletype_usage=True)
    issues = analyzer.run()
    names = {issue.variable.name for issue in issues if issue.kind is IssueKind.SECURE_CANDIDATE}
    assert "InnerCandidate" in names
    assert typedef_usage_key(_inner) in analyzer._secure_dependency_contexts


def test_secure_only_nested_root_owned_moduletype_uses_secure_typedef_walk() -> None:
    internal = ModuleTypeDef(
        name="InternalType",
        moduleparameters=[],
        localvariables=[Variable(name="InternalCandidate", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    "IntSeq",
                    "IntStep",
                    [_assign("InternalCandidate", IntLiteral(1))],
                    "IntGate",
                    "InternalCandidate",
                )
            ]
        ),
        origin_file="Root.s",
    )
    child = ModuleTypeInstance(header=_h("InternalInstance"), moduletype_name="InternalType", parametermappings=[])
    bp = BasePicture(
        header=_h("Root"),
        datatype_defs=[],
        moduletype_defs=[internal],
        localvariables=[],
        submodules=[child],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    context = ContextBuilder(bp).build_for_basepicture()
    analyzer = VariablesAnalyzer(bp, analyzed_target_is_library=True)
    analyzer.moduletype_resolution_cache[
        moduletype_resolution_key("InternalType", context.current_library, context.current_file)
    ] = internal
    analyzer._secure_only_dependency_depth = 1
    try:
        submodules_module._walk_submodules(
            analyzer,
            [child],
            context,
            ["Root"],
        )
    finally:
        analyzer._secure_only_dependency_depth = 0
    assert ("Root", "InternalInstance") in analyzer.contexts_by_module_path
    facts = analyzer._secure_candidate_facts
    assert facts is not None
    issues = facts.build_issues(analyzer.contexts_by_module_path, root_library=None)
    assert any(issue.variable is internal.localvariables[0] for issue in issues)


def test_mapping_entry_resolution_covers_context_and_fallback_paths() -> None:
    variable = Variable(name="Value", datatype=ScalarDatatype.INTEGER)
    child_env = {identifier_key("Value"): variable}

    class _Context:
        def __init__(
            self,
            global_var: Variable | None = None,
            var: Variable | None = None,
            env: dict[str, Variable] | None = None,
        ) -> None:
            self.global_var = global_var
            self.var = var
            self.env = child_env if env is None else env
            self.global_calls = 0
            self.variable_calls = 0

        def resolve_global_name(self, _name: str) -> tuple[Variable | None, list[str], list[str]]:
            self.global_calls += 1
            return self.global_var, ["Root", "Global"], ["Root", "Global"]

        def resolve_variable(self, _name: str) -> tuple[Variable | None, str, list[str], list[str]]:
            self.variable_calls += 1
            if self.var is None:
                return None, "", [], []
            return self.var, "Field", ["Root", "Mapped"], ["Root", "Mapped"]

    missing = resolve_mapping_entry(
        _mapping("Target", None),
        parent_env={},
        parent_path=["Root"],
        parent_context=None,
        lookup_global_variable=None,
    )
    assert missing.full_source_name is None
    assert missing.target_name == identifier_key("Target")

    global_fallback = Variable(name="GlobalFallback", datatype=ScalarDatatype.INTEGER)
    global_missing_context = resolve_mapping_entry(
        _mapping("Target", "GlobalFallback", is_global=True),
        parent_env={},
        parent_path=["Root"],
        parent_context=None,
        lookup_global_variable=lambda name: global_fallback if name == "GlobalFallback" else None,
    )
    assert global_missing_context.source_variable is global_fallback

    absent_global = resolve_mapping_entry(
        _mapping("Target", "AbsentGlobal", is_global=True),
        parent_env={},
        parent_path=["Root"],
        parent_context=None,
        lookup_global_variable=lambda _name: None,
    )
    assert absent_global.context_resolved_variable is None
    assert absent_global.effect_decl_path is None

    context = _Context(
        global_var=global_fallback,
        env={identifier_key("GlobalFallback"): global_fallback},
    )
    global_with_context = resolve_mapping_entry(
        _mapping("Target", "GlobalFallback.Field", is_global=True),
        parent_env={},
        parent_path=["Root"],
        parent_context=cast(ScopeContext, context),
        lookup_global_variable=None,
    )
    assert context.global_calls == 1
    assert global_with_context.context_resolved_variable is global_fallback

    context_no_local = _Context(global_var=global_fallback, env={})
    global_without_local = resolve_mapping_entry(
        _mapping("Target", "GlobalFallback.Field", is_global=True),
        parent_env={},
        parent_path=["Root"],
        parent_context=cast(ScopeContext, context_no_local),
        lookup_global_variable=None,
    )
    assert global_without_local.effect_variable is global_fallback

    context_with_env = _Context(global_var=None, var=variable)
    global_env = resolve_mapping_entry(
        _mapping("Target", "Value", is_global=True),
        parent_env=child_env,
        parent_path=["Root"],
        parent_context=None,
        lookup_global_variable=None,
    )
    assert global_env.source_variable is variable

    local_env = resolve_mapping_entry(
        _mapping("Target", "Value.Field"),
        parent_env=child_env,
        parent_path=["Root"],
        parent_context=cast(ScopeContext, context_with_env),
        lookup_global_variable=None,
    )
    assert local_env.source_variable is variable
    assert local_env.effect_local_context is context_with_env

    local_env_without_context_env = resolve_mapping_entry(
        _mapping("Target", "Value.Field"),
        parent_env=child_env,
        parent_path=["Root"],
        parent_context=cast(ScopeContext, _Context(env={})),
        lookup_global_variable=None,
    )
    assert local_env_without_context_env.source_variable is variable
    assert local_env_without_context_env.effect_variable is None
    assert local_env_without_context_env.effect_decl_path is None

    context_var = _Context(var=variable)
    local_mapped = resolve_mapping_entry(
        _mapping("Target", "Mapped.Field"),
        parent_env={},
        parent_path=["Root"],
        parent_context=cast(ScopeContext, context_var),
        lookup_global_variable=None,
    )
    assert local_mapped.source_variable is variable
    assert local_mapped.effect_variable is variable

    lookup_var = Variable(name="Lookup", datatype=ScalarDatatype.INTEGER)
    local_lookup = resolve_mapping_entry(
        _mapping("Target", "Lookup"),
        parent_env={},
        parent_path=["Root"],
        parent_context=cast(ScopeContext, _Context()),
        lookup_global_variable=lambda name: lookup_var if name == "Lookup" else None,
    )
    assert local_lookup.source_variable is lookup_var

    local_none = resolve_mapping_entry(
        _mapping("Target", "Absent"),
        parent_env={},
        parent_path=["Root"],
        parent_context=cast(ScopeContext, _Context()),
        lookup_global_variable=None,
    )
    assert local_none.source_variable is None
    assert local_none.effect_variable is None

    local_without_context = resolve_mapping_entry(
        _mapping("Target", "Lookup"),
        parent_env={},
        parent_path=["Root"],
        parent_context=None,
        lookup_global_variable=lambda name: lookup_var if name == "Lookup" else None,
    )
    assert local_without_context.source_variable is lookup_var
    assert local_without_context.effect_variable is lookup_var
    assert local_without_context.effect_decl_path == (identifier_key("Lookup"),)


def test_effect_flow_resolution_helpers_cover_missing_and_external_keys() -> None:
    variable = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    tracker = effect_flow_module.EffectFlowTracker(
        effect_flow_edges={},
        effect_flow_display_names={},
        external_effect_sinks=set(),
        effective_output_keys=set(),
        lookup_global_variable_fn=lambda _name: None,
        get_usage_fn=lambda _var: None,
        canonical_path_fn=lambda _path, _var, _field: None,
        record_access_fn=lambda _kind, _path, _ctx, _ref: None,
    )
    resolution = resolve_mapping_entry(
        _mapping("Target", None, is_global=True),
        parent_env={},
        parent_path=["Root"],
        parent_context=None,
        lookup_global_variable=None,
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=_mapping("Target", None, is_global=True),
            child_used_reads=None,
            child_ui_reads=None,
            child_non_ui_reads=None,
            child_used_writes=None,
            parent_env={},
            parent_path=["Root"],
            external_typename=None,
            source_resolution=resolution,
        )
    )
    assert tracker.source_effect_key_from_resolution(resolution) is None
    assert tracker.source_effect_key_from_resolution(resolution, external=True, parent_context=None) is None
    assert variable is not None


def test_alias_links_skip_self_links_and_cache_membership_and_ordered_links() -> None:
    variable = Variable(name="Value", datatype=ScalarDatatype.INTEGER)
    links = AliasLinks()
    links.append((variable, variable, ""))
    links.append((variable, variable, "alias"))
    assert list(links) == []

    child = VariableUsage()
    child.mark_field_read("Field", ["Root", "Panel"], ui=True)
    child.mark_field_read("Field", ["Root", "Logic"])
    child.mark_ui_read(["Root", "Display"])
    parent = VariableUsage()
    parent.merge_alias_usage(child, "Alias")
    assert child.ui_read_location_keys() == {("Root", "Panel"), ("Root", "Display")}
    child.mark_ui_read(["Root", "Added"])
    assert child.ui_read_location_keys() == {
        ("Root", "Panel"),
        ("Root", "Display"),
        ("Root", "Added"),
    }
    assert parent.ui_read is True
    assert parent.non_ui_read is True


def test_status_helpers_skip_disabled_sink_and_forward_callable_sink() -> None:
    messages: list[str] = []
    enabled = SimpleNamespace(_update_status=messages.append, _status_update_fn=object())
    disabled = SimpleNamespace(_update_status=messages.append, _status_update_fn=None)
    missing = SimpleNamespace(_update_status=messages.append)

    assert execution_module.status_updates_enabled(enabled) is True
    assert execution_module.status_updates_enabled(disabled) is False
    assert execution_module.status_updates_enabled(missing) is True
    execution_module._maybe_update_status(disabled, "ignored")
    execution_module._maybe_update_status(enabled, "sent")
    assert messages == ["sent"]

    assert submodules_module._status_updates_enabled(disabled) is False
    assert submodules_module._status_updates_enabled(enabled) is True
    submodules_module._maybe_update_status(enabled, "walking")
    assert messages == ["sent", "walking"]


def test_canonical_path_cache_and_effect_key_cache_reuse() -> None:
    variable = Variable(name="Value", datatype=ScalarDatatype.INTEGER)
    analyzer: object = SimpleNamespace(_canonical_path_cache={})
    path = ["Root", "Panel"]
    first = execution_module_canonical(analyzer, path, variable, "Field")
    second = execution_module_canonical(analyzer, list(path), variable, "Field")
    assert first is second
    assert execution_module_canonical(analyzer, path, variable, None).segments == ("Root", "Panel", "Value")
    uncached = execution_module_canonical(SimpleNamespace(), path, variable, "Field")
    assert uncached.segments == ("Root", "Panel", "Value", "Field")
    uncached_whole = execution_module_canonical(SimpleNamespace(), path, variable, None)
    assert uncached_whole.segments == ("Root", "Panel", "Value")

    tracker = effect_flow_module.EffectFlowTracker(
        effect_flow_edges={},
        effect_flow_display_names={},
        external_effect_sinks=set(),
        effective_output_keys=set(),
        lookup_global_variable_fn=lambda _name: None,
        get_usage_fn=lambda _var: None,
        canonical_path_fn=lambda _path, _var, _field: None,
        record_access_fn=lambda _kind, _path, _ctx, _ref: None,
    )
    key1 = tracker.effect_key_for_variable(variable, path)
    key2 = tracker.effect_key_for_variable(variable, list(path))
    assert key1 == key2 == ("ROOT", "PANEL", "VALUE")
    tracker.reset_effective_output_cache()
    assert tracker._variable_effect_key_cache == {}


def execution_module_canonical(
    analyzer: object,
    module_path: list[str],
    variable: Variable,
    field_path: str | None,
) -> CanonicalPath:
    return access_module._canonical_path(cast(VariablesAnalyzer, analyzer), module_path, variable, field_path)


def test_record_wide_builtin_secure_only_marks_scalar_and_skips_non_scalar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    variable = Variable(name="Value", datatype=ScalarDatatype.INTEGER)
    record = Variable(name="Rec", datatype="RootRec")

    def _resolve(name: str) -> tuple[Variable, str, list[str], list[str]]:
        return (variable if name == "Value" else record), "", [], []

    context = SimpleNamespace(resolve_variable=_resolve)
    calls: list[str] = []

    helper = SimpleNamespace(
        _secure_only_dependency_depth=1,
        _canonical_path_cache={},
        effect_flow_tracker=SimpleNamespace(),
        usage_tracker=SimpleNamespace(),
        _get_usage=lambda _var: None,
    )

    def _record_mark(_self: object, full_ref: str, *_args: object, **_kwargs: object) -> None:
        calls.append(full_ref)

    monkeypatch.setattr(access_module, "_mark_ref_access", _record_mark)
    access_module._mark_record_wide_builtin_access(
        cast(VariablesAnalyzer, helper),
        "Value",
        kind=AccessKind.READ,
        fn_name="CopyVariable",
        context=cast(ScopeContext, context),
        path=["Root"],
    )
    access_module._mark_record_wide_builtin_access(
        cast(VariablesAnalyzer, helper),
        "Rec",
        kind=AccessKind.READ,
        fn_name="CopyVariable",
        context=cast(ScopeContext, context),
        path=["Root"],
    )
    assert calls == ["Value"]

    helper._secure_candidate_facts = None

    def _resolve_missing(_name: str) -> tuple[None, str, list[str], list[str]]:
        return None, "", [], []

    missing_context = SimpleNamespace(resolve_variable=_resolve_missing)
    access_module._mark_ref_access(
        cast(VariablesAnalyzer, helper),
        "Missing",
        cast(ScopeContext, missing_context),
        ["Root"],
        AccessKind.READ,
    )


def test_contracts_validation_uses_cached_moduletype_resolution() -> None:
    moduletype = ModuleTypeDef(
        name="CachedType",
        moduleparameters=[],
        localvariables=[],
        modulecode=None,
    )
    inst = ModuleTypeInstance(header=_h("Instance"), moduletype_name="CachedType", parametermappings=[])

    def _fail(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("module type should come from the resolution cache")

    parent_context = SimpleNamespace(current_library="ParentLib", current_file="root.s")
    helper = SimpleNamespace(
        _suppress_param_mapping_validation_depth=0,
        _selected_issue_kinds=None,
        moduletype_resolution_cache={
            moduletype_resolution_key("CachedType", "ParentLib", "root.s"): moduletype,
        },
        context_builder=SimpleNamespace(resolve_moduletype=_fail),
        bp=SimpleNamespace(),
        unavailable_libraries=set(),
    )
    contracts_module._check_param_mappings_for_type_instance(
        cast(VariablesAnalyzer, helper),
        inst,
        {},
        cast(ScopeContext, parent_context),
        ["Root"],
        current_library="OtherLib",
    )

    missing_helper = SimpleNamespace(
        _suppress_param_mapping_validation_depth=0,
        _selected_issue_kinds=None,
        moduletype_resolution_cache={
            moduletype_resolution_key("CachedType", "ParentLib", "root.s"): None,
        },
        context_builder=SimpleNamespace(resolve_moduletype=_fail),
        bp=SimpleNamespace(),
        unavailable_libraries=set(),
    )
    contracts_module._check_param_mappings_for_type_instance(
        cast(VariablesAnalyzer, missing_helper),
        inst,
        {},
        cast(ScopeContext, parent_context),
        ["Root"],
        current_library="ParentLib",
    )

    def _resolve_none(*_args: object, **_kwargs: object) -> ModuleTypeDef | None:
        return None

    def _resolve_moduletype(*_args: object, **_kwargs: object) -> ModuleTypeDef | None:
        return moduletype

    fallback_helper = SimpleNamespace(
        _suppress_param_mapping_validation_depth=0,
        _selected_issue_kinds=None,
        moduletype_resolution_cache={},
        context_builder=SimpleNamespace(resolve_moduletype=_resolve_none),
        bp=SimpleNamespace(),
        unavailable_libraries=set(),
    )
    contracts_module._check_param_mappings_for_type_instance(
        cast(VariablesAnalyzer, fallback_helper),
        inst,
        {},
        cast(ScopeContext, parent_context),
        ["Root"],
        current_library="ParentLib",
    )

    resolved_fallback_helper = SimpleNamespace(
        _suppress_param_mapping_validation_depth=0,
        _selected_issue_kinds=None,
        moduletype_resolution_cache={},
        context_builder=SimpleNamespace(resolve_moduletype=_resolve_moduletype),
        bp=SimpleNamespace(),
        unavailable_libraries=set(),
    )
    contracts_module._check_param_mappings_for_type_instance(
        cast(VariablesAnalyzer, resolved_fallback_helper),
        inst,
        {},
        cast(ScopeContext, parent_context),
        ["Root"],
        current_library="ParentLib",
    )


def test_ordered_alias_cache_is_reused_and_mixin_delegate_works() -> None:
    parent_var = Variable(name="Parent", datatype=ScalarDatatype.INTEGER)
    child_var = Variable(name="Child", datatype=ScalarDatatype.INTEGER)
    calls: list[str] = []

    class _Usage:
        def __init__(self) -> None:
            self.read = True
            self.written = False
            self.ui_read = False
            self.non_ui_read = False
            self.field_reads: dict[str, list[object]] = {}
            self.field_writes: dict[str, list[object]] = {}
            self.usage_locations: list[object] = []
            self.ui_usage_locations: list[object] = []

        def merge_alias_usage(self, _child: object, prefix: str) -> None:
            calls.append(prefix)

    usages = {id(parent_var): _Usage(), id(child_var): _Usage()}

    def _get_usage(variable: Variable) -> _Usage:
        return usages[id(variable)]

    helper = SimpleNamespace(
        _alias_links=[(parent_var, child_var, "Alias")],
        _get_usage=_get_usage,
    )
    execution_module._apply_alias_back_propagation(cast(VariablesAnalyzer, helper))
    execution_module._apply_alias_back_propagation(cast(VariablesAnalyzer, helper))
    assert calls == ["Alias", "Alias"]
    assert helper._ordered_alias_link_cache is not None

    base = BasePicture(
        header=_h("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    analyzer = VariablesAnalyzer(base)
    parent_context = ContextBuilder(base).build_for_basepicture()
    result = analyzer._resolved_mapping_entries(
        [],
        parent_context,
        ["Root"],
    )
    assert result == []


def test_effect_flow_mapping_resolution_external_key_branch_and_usage_type_helpers() -> None:
    child = VariableUsage()
    child.mark_field_read("Field", ["Root", "Panel"], ui=True)
    child.mark_ui_read(["Root", "Display"])
    parent = VariableUsage()
    parent.merge_alias_usage(child, "Alias")
    assert parent.ui_read_location_keys() == {
        ("Root", "Panel"),
        ("Root", "Display"),
    }
    parent.mark_ui_read(["Root", "Added"])
    assert parent.ui_read_location_keys() == {
        ("Root", "Panel"),
        ("Root", "Display"),
        ("Root", "Added"),
    }
    child.mark_field_read("Field2", ["Root", "Logic"])
    parent.merge_alias_usage(child, "")
    assert parent.ui_read_location_keys()
    assert child.field_reads["Field2"] == [["Root", "Logic"]]


def test_usage_stub_merge_records_field_and_whole_locations_with_ui_modes() -> None:
    mixed = VariableUsage()
    mixed.mark_field_read("Ui", ["Root", "Display"], ui=True)
    mixed.mark_field_read("Logic", ["Root", "Logic"])
    mixed.mark_ui_read(["Root", "WholeUi"])
    mixed.mark_written(["Root", "Writer"])
    merged = VariableUsage()
    merged.merge_alias_usage(mixed, "Alias")
    assert merged.ui_read is True
    assert merged.non_ui_read is True
    assert merged.ui_usage_locations == [["Root", "Display"], ["Root", "WholeUi"]]

    mixed_with_whole = VariableUsage()
    mixed_with_whole.mark_field_read("Ui", ["Root", "Display"], ui=True)
    mixed_with_whole.mark_field_read("Logic", ["Root", "Logic"])
    mixed_with_whole.mark_ui_read(["Root", "WholeUi"])
    mixed_with_whole.mark_read(["Root", "WholeLogic"])
    mixed_with_whole.mark_written(["Root", "WholeWrite"])
    no_locations = VariableUsage(record_locations=False)
    no_locations.merge_alias_usage(mixed_with_whole, "Alias")
    assert no_locations.read is True
    assert no_locations.non_ui_read is True
    assert no_locations.ui_usage_locations == []
    assert no_locations.usage_locations == []

    no_locations_direct = VariableUsage(record_locations=False)
    no_locations_direct.merge_alias_usage(mixed_with_whole, "")
    assert no_locations_direct.usage_locations == []
    assert no_locations_direct.ui_usage_locations == []

    non_ui_only = VariableUsage()
    non_ui_only.mark_read(["Root", "Logic"])
    non_ui_no_locations = VariableUsage(record_locations=False)
    non_ui_no_locations.merge_alias_usage(non_ui_only, "")
    assert non_ui_no_locations.read is True
    assert non_ui_no_locations.non_ui_read is True
    assert non_ui_no_locations.usage_locations == []

    all_ui = VariableUsage()
    all_ui.mark_field_read("Value", ["Root", "Display"], ui=True)
    all_ui.mark_ui_read(["Root", "Whole"])
    all_ui_parent = VariableUsage()
    all_ui_parent.merge_alias_usage(all_ui, "")
    assert all_ui_parent.ui_read is True
    assert all_ui_parent.non_ui_read is False
    assert all_ui_parent.field_reads["Value"] == [["Root", "Display"]]
    assert all_ui_parent.usage_locations == [(["Root", "Whole"], ModelAccessKind.READ)]

    all_logic = VariableUsage()
    all_logic.mark_field_read("Value", ["Root", "Logic"])
    all_logic.mark_read(["Root", "Whole"])
    all_logic_parent = VariableUsage()
    all_logic_parent.merge_alias_usage(all_logic, "Alias")
    assert all_logic_parent.non_ui_read is True
    assert all_logic_parent.ui_read is False


def test_read_before_write_prefix_helper_handles_enclosing_and_unrelated_writes() -> None:
    assert _has_write_prefix({("ROOT", "UNIT")}, ("ROOT", "UNIT", "VALUE"))
    assert not _has_write_prefix({("ROOT", "OTHER")}, ("ROOT", "UNIT", "VALUE"))
    assert _has_write_prefix({("ROOT", "UNIT", "VALUE")}, ("ROOT", "UNIT", "VALUE"))


def test_casefolding_uses_parser_fold_directly() -> None:
    assert identifier_key is fold_identifier
    assert unit_key is fold_identifier


def test_scope_context_folded_module_path_is_cached() -> None:
    base = BasePicture(
        header=_h("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    context = ContextBuilder(base).build_for_basepicture()
    calls: list[str] = []
    real_key = adapter_module.identifier_key

    def counting_key(value: str) -> str:
        calls.append(value)
        return real_key(value)

    adapter_module.identifier_key = counting_key
    try:
        assert context.folded_module_path == (identifier_key("Root"),)
        assert context.folded_module_path == (identifier_key("Root"),)
    finally:
        adapter_module.identifier_key = real_key
    assert calls == ["Root"]


def test_resolved_external_mapping_keeps_old_global_effect_sink_parity() -> None:
    global_var = Variable(name="GlobalSource", datatype=ScalarDatatype.INTEGER)
    lexical_var = Variable(name="LexicalSource", datatype=ScalarDatatype.INTEGER)
    local_var = Variable(name="LocalSource", datatype=ScalarDatatype.INTEGER)

    class _ExternalContext:
        def __init__(
            self,
            *,
            env: dict[str, Variable],
            global_var: Variable | None,
            lexical_var: Variable | None,
        ) -> None:
            self.env = env
            self.global_var = global_var
            self.lexical_var = lexical_var
            self.module_path = ["Root", "Parent"]
            self.folded_module_path = ("ROOT", "PARENT")
            self.parent_context = None

        def resolve_global_name(self, _name: str) -> tuple[Variable | None, list[str], list[str]]:
            return self.global_var, ["Root", "Global"], ["Root", "Global"]

        def resolve_variable(self, _name: str) -> tuple[Variable | None, str, list[str], list[str]]:
            if self.lexical_var is None:
                return None, "", [], []
            return self.lexical_var, "", ["Root", "Lexical"], ["Root", "Lexical"]

        def with_path(self, _module_path: list[str], _display_path: list[str]) -> _ExternalContext:
            return self

    def _run(context: _ExternalContext, *, resolved: bool) -> set[tuple[str, ...]]:
        sinks: set[tuple[str, ...]] = set()
        tracker = effect_flow_module.EffectFlowTracker(
            effect_flow_edges={},
            effect_flow_display_names={},
            external_effect_sinks=sinks,
            effective_output_keys=set(),
            lookup_global_variable_fn=lambda _name: None,
            get_usage_fn=lambda _var: None,
            canonical_path_fn=lambda _path, _var, _field: None,
            record_access_fn=lambda _kind, _path, _ctx, _ref: None,
        )
        mapping = _mapping("Input", "OutsideGlobal", is_global=True)
        source_resolution = (
            resolve_mapping_entry(
                mapping,
                parent_env={},
                parent_path=["Root", "Parent"],
                parent_context=cast(ScopeContext, context),
                lookup_global_variable=None,
            )
            if resolved
            else None
        )
        tracker.propagate_mapping_to_parent(
            MappingPropagation(
                mapping=mapping,
                child_used_reads=None,
                child_ui_reads=None,
                child_non_ui_reads=None,
                child_used_writes=None,
                parent_env={},
                parent_path=["Root", "Parent"],
                external_typename="ExternalType",
                parent_context=cast(ScopeContext, context),
                source_resolution=source_resolution,
            )
        )
        return sinks

    no_local = _ExternalContext(env={}, global_var=global_var, lexical_var=None)
    assert _run(no_local, resolved=False) == set()
    assert _run(no_local, resolved=True) == set()

    lexical = _ExternalContext(env={}, global_var=global_var, lexical_var=lexical_var)
    old_lexical = _run(lexical, resolved=False)
    new_lexical = _run(lexical, resolved=True)
    assert old_lexical == new_lexical == {("ROOT", "LEXICAL", "LEXICALSOURCE")}

    local = _ExternalContext(
        env={identifier_key("OutsideGlobal"): local_var},
        global_var=global_var,
        lexical_var=lexical_var,
    )
    old_local = _run(local, resolved=False)
    new_local = _run(local, resolved=True)
    assert old_local == new_local == {("ROOT", "PARENT", "LOCALSOURCE")}


_HEADER = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: {name}"
"""

_ROOT_LIB = """\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   RootRec = RECORD DateCode_ 1
      Field: integer := 0;
   ENDDEF (*RootRec*);

TYPEDEFINITIONS
   RootType = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      RootInput: integer;
   LOCALVARIABLES
      RootTypeUnused: integer := 0;
      RootTypeWritten: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK RootTypeEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      RootTypeWritten = RootInput;
   ENDDEF (*RootType*);

LOCALVARIABLES
   RootUnused: integer := 0;
   RootNeverRead: integer := 0;
   RootWriteOnly: integer := 0;
   RootShared: integer := 0;

SUBMODULES
   RootChild Invocation
      ( 0.0, 0.0, 0.0, 0.4, 0.4
       ) : RootType (
      RootInput => RootShared);
   DepInstance Invocation
      ( 0.5, 0.0, 0.0, 0.4, 0.4
       ) : DepSfc (
      DepParam => RootShared);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK RootEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      RootShared = 1;
      RootNeverRead = RootWriteOnly;
      RootWriteOnly = 2;
ENDDEF (*BasePicture*);
"""

_DEP_LIB = """\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 4

TYPEDEFINITIONS
   DepSfc = MODULEDEFINITION DateCode_ 10
   MODULEPARAMETERS
      DepParam: integer;
   LOCALVARIABLES
      Candidate: integer;
      Unconditional: integer;
      DepOther: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK DepReset COORD 0.0, 0.5 OBJSIZE 1.0, 0.25 :
      Unconditional = 0;
      DepOther = 3;
   SEQUENCE DepSeq (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 0.5
      SEQINITSTEP Init
         ENTERCODE
            Candidate = 1;
            Unconditional = 2;
            DepOther = DepParam;
      SEQTRANSITION Gate WAIT_FOR Candidate > 0
   ENDSEQUENCE
   ENDDEF (*DepSfc*);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""


def _write_parser_project(root: Path) -> SyntheticProject:
    project = write_equivalence_project(root)
    program_dir = project.program_dir
    library_dir = project.library_dir

    def _write(directory: Path, name: str, text: str, deps: tuple[str, ...] = ()) -> None:
        source = _HEADER.format(name=name) + text
        (directory / f"{name}.s").write_text(source, encoding="utf-8", newline="\n")
        (directory / f"{name}.x").write_text(source, encoding="utf-8", newline="\n")
        if deps:
            listing = "\n".join(deps) + "\n"
            (directory / f"{name}.l").write_text(listing, encoding="utf-8", newline="\n")
            (directory / f"{name}.z").write_text(listing, encoding="utf-8", newline="\n")

    _write(library_dir, "RootLib", _ROOT_LIB, deps=("DepLib",))
    _write(library_dir, "DepLib", _DEP_LIB)
    project_file = root / "secure_split.slproj"
    project_file.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                'analyzed_programs_and_libraries = ["RootLib"]',
                'analyzers = ["variables"]',
                'mode = "draft"',
                f"program_dir = {json.dumps(program_dir.resolve().as_posix())}",
                f"ABB_lib_dir = {json.dumps(library_dir.resolve().as_posix())}",
                'icf_dir = ""',
                "other_lib_dirs = []",
                "",
                "[string_capacities]",
                "identstring = 15",
                "tagstring = 30",
                "string = 40",
                "linestring = 80",
                "maxstring = 140",
                "",
                "[analysis]",
                "",
            ]
        ),
        encoding="utf-8",
        newline="\n",
    )
    return SyntheticProject(
        root=root,
        project_file=project_file,
        program_dir=program_dir,
        library_dir=library_dir,
        program_target="RootLib",
        library_target="RootLib",
        targets=("RootLib",),
    )


def _capture_secure_only_variables(
    project: SyntheticProject,
    *,
    issue_kinds: list[str] | None,
) -> tuple[FindingInventory, VariablesAnalyzer]:
    cfg = config_for_project(project)
    target = load_inspect_target(cfg, "RootLib")
    context = AnalysisContext(
        base_picture=target.base_picture,
        graph=target.graph,
        target_is_library=True,
    )
    analyzer = VariablesAnalyzer(
        target.base_picture,
        analyzed_target_is_library=True,
        include_dependency_moduletype_usage=False,
        selected_issue_kinds=None if issue_kinds is None else set(issue_kinds),
        graph=target.graph,
    )
    report_issues = analyzer.run()
    report = analyze_variables(
        target.base_picture,
        analysis_context=context,
        analyzed_target_is_library=True,
        include_dependency_moduletype_usage=False,
        selected_issue_kinds=None if issue_kinds is None else set(issue_kinds),
    )
    rewritten = rewrite_typedef_paths(list(report.issues), target.base_picture)
    report = replace(report, issues=rewritten)
    extracted = extract_report_findings(report, default_name=target.target_name)
    source_index = build_source_index(unit_file=target.entry_file, source_files=target.graph.view.source_files())
    inventory = capture_findings([("variables", locate_findings(extracted, source_index))])
    assert report_issues is not None
    return inventory, analyzer


def test_parser_backed_secure_only_split_preserves_exact_inventory_and_usage(tmp_path: Path) -> None:
    project = _write_parser_project(tmp_path / "secure-split")
    full = capture_variables_for_issue_kinds(project, issue_kinds=None, target_name="RootLib")
    secure_only_inventory, analyzer = _capture_secure_only_variables(project, issue_kinds=None)
    assert_findings_equivalent(full, secure_only_inventory)

    subset_kinds = ["secure_candidate", "unused", "never_read", "write_without_effect"]
    subset = capture_variables_for_issue_kinds(project, issue_kinds=subset_kinds, target_name="RootLib")
    assert subset == filter_findings(full, issue_kinds=subset_kinds)

    findings = {
        (
            finding.analyzer,
            finding.kind,
            finding.module_path,
            finding.variable,
            finding.field_path,
            finding.role,
            None if finding.file is None else Path(finding.file).name,
            finding.line,
            finding.column,
            finding.message,
            finding.data_key,
        )
        for finding in full.findings
    }
    assert findings == {
        (
            "variables",
            "unused",
            ("BasePicture",),
            "RootUnused",
            None,
            "localvariable",
            "RootLib.s",
            28,
            4,
            "[BasePicture] localvariable  'RootUnused' (integer)",
            '{"context": "RootUnused", "declaration_role": "localvariable", "variable_name": "RootUnused"}',
        ),
        (
            "variables",
            "never_read",
            ("BasePicture",),
            "RootNeverRead",
            None,
            "localvariable",
            "RootLib.s",
            29,
            4,
            "[BasePicture] localvariable  'RootNeverRead' (integer)",
            '{"context": "RootNeverRead", "declaration_role": "localvariable", "variable_name": "RootNeverRead"}',
        ),
        (
            "variables",
            "write_without_effect",
            ("BasePicture",),
            "RootWriteOnly",
            None,
            "localvariable",
            "RootLib.s",
            30,
            4,
            "[BasePicture] localvariable  'RootWriteOnly' (integer)",
            '{"context": "RootWriteOnly", "declaration_role": "localvariable", "variable_name": "RootWriteOnly"}',
        ),
        (
            "variables",
            "unused",
            ("BasePicture", "RootChild"),
            "RootTypeUnused",
            None,
            "localvariable",
            "RootLib.s",
            18,
            7,
            "[BasePicture.RootChild] localvariable  'RootTypeUnused' (integer)",
            '{"context": "RootTypeUnused", "declaration_role": "localvariable", "variable_name": "RootTypeUnused"}',
        ),
        (
            "variables",
            "never_read",
            ("BasePicture", "RootChild"),
            "RootTypeWritten",
            None,
            "localvariable",
            "RootLib.s",
            19,
            7,
            "[BasePicture.RootChild] localvariable  'RootTypeWritten' (integer)",
            '{"context": "RootTypeWritten", "declaration_role": "localvariable", "variable_name": "RootTypeWritten"}',
        ),
    }
    assert [
        (finding.kind, finding.module_path, finding.variable)
        for finding in sorted(full.findings, key=lambda item: item.sort_key())
    ] == [
        ("never_read", ("BasePicture",), "RootNeverRead"),
        ("never_read", ("BasePicture", "RootChild"), "RootTypeWritten"),
        ("unused", ("BasePicture",), "RootUnused"),
        ("unused", ("BasePicture", "RootChild"), "RootTypeUnused"),
        ("write_without_effect", ("BasePicture",), "RootWriteOnly"),
    ]
    assert full.total == 5

    raw_issues = [
        (issue.kind.value, getattr(getattr(issue, "variable", None), "name", None), tuple(issue.module_path))
        for issue in analyzer.issues
    ]
    assert raw_issues == [
        ("secure_candidate", "Candidate", ("BasePicture<BP>", "TypeDef:DepSfc<TD>")),
        ("unused", "RootUnused", ("BasePicture",)),
        ("never_read", "RootNeverRead", ("BasePicture",)),
        ("write_without_effect", "RootWriteOnly", ("BasePicture",)),
        ("unused", "RootTypeUnused", ("BasePicture", "TypeDef:RootType")),
        ("never_read", "RootTypeWritten", ("BasePicture", "TypeDef:RootType")),
    ]
    secure_issue = analyzer.issues[0]
    assert getattr(secure_issue, "role", None) == "Secure candidate at SQ:DepSeq > TRANSITION:Gate"
    assert getattr(secure_issue, "site", None) == "SQ:DepSeq > TRANSITION:Gate"

    root_key = next(key for key in analyzer.param_reads_by_typedef if key.name == identifier_key("RootType"))
    assert analyzer.param_reads_by_typedef == {root_key: {identifier_key("RootInput")}}
    assert analyzer.param_writes_by_typedef == {root_key: set()}
    assert analyzer.param_ui_reads_by_typedef == {root_key: set()}
    assert analyzer.param_non_ui_reads_by_typedef == {root_key: {identifier_key("RootInput")}}
    assert analyzer.used_params_by_typedef == {root_key: {identifier_key("RootInput")}}
    dep_key = next(typedef_usage_key(mt) for mt in analyzer.bp.moduletype_defs or [] if mt.name == "DepSfc")
    assert dep_key not in analyzer.param_reads_by_typedef
    assert analyzer._secure_dependency_contexts
    assert any(
        issue.kind is IssueKind.SECURE_CANDIDATE and issue.variable.name == "Candidate" for issue in analyzer.issues
    )

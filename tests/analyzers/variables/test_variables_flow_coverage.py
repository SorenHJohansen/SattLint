# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportArgumentType=false, reportAttributeAccessIssue=false
"""Behavior coverage for effect flow, submodules, issue collection, and execution."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sattline_parser.ast import MappingSource, VarRef
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FrameModule,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    Sequence,
    SingleModule,
    Variable,
)

from sattlint.analyzers.variables import IssueKind
from sattlint.analyzers.variables import _variable_issue_collection as issue_collection_module
from sattlint.analyzers.variables import _variables_execution as execution_module
from sattlint.analyzers.variables import _variables_submodules as submodules_module
from sattlint.analyzers.variables._variable_issue_collection import (
    VariablesIssueCollectionMixin,
    _DatatypeFieldVariable,
)
from sattlint.analyzers.variables._variables_effect_flow import (
    EffectFlowTracker,
    MappingPropagation,
)
from sattlint.analyzers.variables._variables_execution import VariablesExecutionMixin
from sattlint.analyzers.variables._variables_submodules import VariablesSubmodulesMixin
from sattlint.models.usage import VariableUsage
from sattlint.parser_api import RecordGraph
from sattlint.resolution import AccessKind, ScopeContext
from sattlint.utils.casefolding import identifier_key
from tests.analyzers.variables.test_variables_effect_flow import (
    build_tracker,
    scope_context,
    string_source,
)
from tests.helpers.variable_test_support import UsageStub as _UsageStub
from tests.helpers.variable_test_support import access_event as _access_event
from tests.helpers.variable_test_support import hdr as _hdr
from tests.helpers.variable_test_support import ns as _ns
from tests.helpers.variable_test_support import varref as _varref


def _ignore(*_args: object, **_kwargs: object) -> None:
    """Accept and discard an analyzer callback."""


def _mapping(
    *,
    target: VarRef | None,
    source: VarRef | None,
    is_global: bool = False,
) -> ParameterMapping:
    return ParameterMapping(
        # A targetless mapping exercises the unresolved-source path; the parser
        # model types the target as a reference, so the double states the lie.
        target=cast(VarRef, target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=is_global,
        source=source,
        source_literal=None,
    )


def _disabled_tracker() -> tuple[
    EffectFlowTracker,
    defaultdict[tuple[str, ...], set[tuple[str, ...]]],
    set[tuple[str, ...]],
    dict[tuple[str, ...], str],
]:
    edges: defaultdict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
    display_names: dict[tuple[str, ...], str] = {}
    external_sinks: set[tuple[str, ...]] = set()
    tracker = EffectFlowTracker(
        effect_flow_edges=edges,
        effect_flow_display_names=display_names,
        external_effect_sinks=external_sinks,
        effective_output_keys=set(),
        lookup_global_variable_fn=lambda _name: None,
        get_usage_fn=lambda _variable: None,
        canonical_path_fn=lambda _path, _variable, _field: None,
        record_access_fn=lambda _kind, _path, _context, _ref: None,
        enabled=False,
    )
    return tracker, edges, external_sinks, display_names


# ---------------------------------------------------------------------------
# Effect flow
# ---------------------------------------------------------------------------


def test_disabled_effect_tracker_skips_every_recording_seam() -> None:
    tracker, edges, external_sinks, display_names = _disabled_tracker()
    variable = Variable(name="Value", datatype=ScalarDatatype.INTEGER)
    context = scope_context(env={"value": variable})
    mapping = _mapping(target=_varref("Value"), source=_varref("Value"))

    assert tracker.effect_key_for_variable(variable, ["Root"]) == ("ROOT", "VALUE")
    assert display_names == {}

    tracker.record_external_mapping_input(mapping, {}, context)
    with tracker.conditional_effects(_varref("Value"), context):
        tracker.record_controlled_write("Value", context)
    tracker.record_assignment_effect_flow("Value", _varref("Value"), context)

    assert tracker.collect_function_input_effect_keys("CopyVariable", [_varref("Value")], context) == set()
    assert tracker.collect_expression_effect_sources(_varref("Value"), context) == set()
    assert tracker.collect_effect_sink_keys(_ns(), False, lambda _origin: True) == set()
    assert tracker.compute_effective_output_keys({("ROOT", "SINK")}) == set()
    assert external_sinks == set()
    assert dict(edges) == {}


def test_mapping_source_effect_key_rejects_a_reference_without_a_base() -> None:
    tracker, _edges, _external, _usage, _access = build_tracker()
    mapping = _mapping(target=_varref("Input"), source=string_source("."))

    assert tracker.mapping_source_effect_key(mapping, parent_env={}, parent_context=None) is None


def test_resolve_effect_key_falls_back_to_scope_resolution_without_a_base() -> None:
    tracker, _edges, _external, _usage, _access = build_tracker()
    resolved = Variable(name="Resolved", datatype=ScalarDatatype.INTEGER)

    assert tracker.resolve_effect_key(".Resolved", scope_context(env={"resolved": resolved}, module_path=["Decl"])) == (
        "DECL",
        "RESOLVED",
    )
    assert tracker.resolve_effect_key(".Missing", scope_context(env={})) is None


def test_record_external_mapping_input_ignores_an_unresolved_source() -> None:
    tracker, _edges, external_sinks, _usage, _access = build_tracker()
    context = scope_context(env={})

    tracker.record_external_mapping_input(
        _mapping(target=_varref("Input"), source=None),
        {},
        context,
    )

    assert external_sinks == set()


def test_dynamic_array_effects_reject_short_and_unreadable_arguments() -> None:
    array_var = Variable(name="Arr", datatype="ArrayObject")
    tracker, edges, _external, _usage, _access = build_tracker()
    context = scope_context(env={"arr": array_var})

    tracker.record_function_call_effect_flow("CreateArray", [], context)
    tracker.record_function_call_effect_flow("CreateArray", [5, 1, 2, _varref("Arr")], context)

    assert dict(edges) == {}


@pytest.mark.parametrize(
    (
        "external_typename",
        "field_path",
        "ui_reads",
        "non_ui_reads",
        "writes",
        "expected_attribute",
        "expected_value",
    ),
    [
        ("External", "Leaf", None, None, None, "field_reads", [("Leaf", ("Root",))]),
        ("External", "", None, None, None, "read_paths", [("Root",)]),
        (None, "Leaf", {"param"}, None, None, "ui_read_paths", [("Root",)]),
        (None, "", {"param"}, None, None, "ui_read_paths", [("Root",)]),
        (None, "Leaf", None, {"param"}, None, "field_reads", [("Leaf", ("Root",))]),
        (None, "", None, {"param"}, None, "read_paths", [("Root",)]),
        (None, "Leaf", None, None, {"param"}, "field_writes", [("Leaf", ("Root",))]),
        (None, "", None, None, {"param"}, "write_paths", [("Root",)]),
    ],
)
def test_nearest_declaration_usage_credits_each_forwarded_parameter_direction(
    external_typename: str | None,
    field_path: str,
    ui_reads: set[str] | None,
    non_ui_reads: set[str] | None,
    writes: set[str] | None,
    expected_attribute: str,
    expected_value: list[object],
) -> None:
    tracker, _edges, _external, usage_by_name, _access = build_tracker()
    parameter = Variable(name="Param", datatype=ScalarDatatype.INTEGER)
    root = Variable(name="Root", datatype=ScalarDatatype.INTEGER)
    parent_context = scope_context(
        env={"param": parameter},
        param_mappings={"param": (root, "", ["Root"], ["Root"])},
    )

    tracker._mark_nearest_declaration_usage(
        parent_context=parent_context,
        source_base="param",
        field_path=field_path,
        resolved_var=root,
        target_name="param",
        child_ui_reads=ui_reads,
        child_non_ui_reads=non_ui_reads,
        child_used_writes=writes,
        external_typename=external_typename,
    )

    assert getattr(usage_by_name["Param"], expected_attribute) == expected_value


def test_nearest_declaration_usage_returns_when_the_forwarded_parameter_has_no_recorder() -> None:
    tracker = EffectFlowTracker(
        effect_flow_edges={},
        effect_flow_display_names={},
        external_effect_sinks=set(),
        effective_output_keys=set(),
        lookup_global_variable_fn=lambda _name: None,
        get_usage_fn=lambda _variable: None,
        canonical_path_fn=lambda _path, _variable, _field: None,
        record_access_fn=lambda _kind, _path, _context, _ref: None,
    )
    parameter = Variable(name="Param", datatype=ScalarDatatype.INTEGER)
    root = Variable(name="Root", datatype=ScalarDatatype.INTEGER)
    parent_context = scope_context(
        env={"param": parameter},
        param_mappings={"param": (root, "", ["Root"], ["Root"])},
    )

    tracker._mark_nearest_declaration_usage(
        parent_context=parent_context,
        source_base="param",
        field_path="Leaf",
        resolved_var=root,
        target_name="param",
        child_ui_reads={"param"},
        child_non_ui_reads={"param"},
        child_used_writes={"param"},
        external_typename=None,
    )

    # Without a usage recorder the tracker records neither effect edges nor accesses.
    assert tracker._effect_flow_edges == {}
    assert tracker._external_effect_sinks == set()
    assert tracker._control_sources == []


def test_external_mapping_usage_records_access_without_a_recorder_or_declaration_path() -> None:
    access_calls: list[tuple[AccessKind, tuple[tuple[str, ...], str, str], tuple[str, ...], str]] = []

    def _canonical_path(path: list[str], variable: Variable, field_path: str) -> tuple[tuple[str, ...], str, str]:
        return (tuple(path), variable.name, field_path)

    def _record_access(
        kind: AccessKind,
        canonical_path: tuple[tuple[str, ...], str, str],
        context: ScopeContext,
        full_ref: str,
    ) -> None:
        access_calls.append((kind, canonical_path, tuple(context.module_path), full_ref))

    tracker = EffectFlowTracker(
        effect_flow_edges={},
        effect_flow_display_names={},
        external_effect_sinks=set(),
        effective_output_keys=set(),
        lookup_global_variable_fn=lambda _name: None,
        get_usage_fn=lambda _variable: None,
        canonical_path_fn=_canonical_path,
        record_access_fn=_record_access,
    )
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)

    tracker._propagate_external_mapping_usage(
        src_var=source,
        full_source="Missing",
        source_field_path="",
        decl_path=[],
        parent_context=scope_context(env={}),
    )

    assert access_calls == [
        (AccessKind.READ, ((), "Source", ""), (), "Missing"),
        (AccessKind.WRITE, ((), "Source", ""), (), "Missing"),
    ]


def test_global_mapping_ui_reads_are_recorded_for_fields_and_whole_records() -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, _external, usage_by_name, _access = build_tracker()
    parent_context = scope_context(env={"source": source}, module_path=["Root", "Parent"])

    for source_ref in (_varref("Source.Member"), _varref("Source")):
        tracker.propagate_mapping_to_parent(
            MappingPropagation(
                mapping=_mapping(target=_varref("Input"), source=source_ref, is_global=True),
                child_used_reads={identifier_key("Input")},
                child_ui_reads={identifier_key("Input")},
                child_non_ui_reads=None,
                child_used_writes=None,
                parent_env={},
                parent_path=["Root", "Parent"],
                external_typename=None,
                parent_context=parent_context,
            )
        )

    usage = usage_by_name["Source"]
    assert usage.field_reads == [("Member", ("Root", "Parent"))]
    assert usage.read_paths == [("Root", "Parent")]
    assert usage.ui_read_paths == [("Root", "Parent"), ("Root", "Parent")]


def test_global_mapping_without_a_target_name_records_no_usage() -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, _external, usage_by_name, _access = build_tracker()
    parent_context = scope_context(env={"source": source}, module_path=["Root", "Parent"])

    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=_mapping(target=None, source=_varref("Source"), is_global=True),
            child_used_reads={identifier_key("Input")},
            child_ui_reads={identifier_key("Input")},
            child_non_ui_reads={identifier_key("Input")},
            child_used_writes={identifier_key("Input")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename=None,
            parent_context=parent_context,
        )
    )

    assert usage_by_name == {}


def test_non_global_mapping_records_ui_field_reads_and_ignores_missing_targets() -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, _external, usage_by_name, _access = build_tracker()

    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=_mapping(target=_varref("Input"), source=_varref("Source.Member")),
            child_used_reads={identifier_key("Input")},
            child_ui_reads={identifier_key("Input")},
            child_non_ui_reads=None,
            child_used_writes=None,
            parent_env={identifier_key("Source"): source},
            parent_path=["Root", "Parent"],
            external_typename=None,
        )
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=_mapping(target=None, source=_varref("Source")),
            child_used_reads={identifier_key("Input")},
            child_ui_reads={identifier_key("Input")},
            child_non_ui_reads={identifier_key("Input")},
            child_used_writes={identifier_key("Input")},
            parent_env={identifier_key("Source"): source},
            parent_path=["Root", "Parent"],
            external_typename=None,
        )
    )

    usage = usage_by_name["Source"]
    assert usage.field_reads == [("Member", ("Root", "Parent"))]
    assert usage.ui_read_paths == [("Root", "Parent")]
    assert usage.read_paths == []


# ---------------------------------------------------------------------------
# Submodules
# ---------------------------------------------------------------------------


def test_maybe_update_status_forwards_only_for_a_callable_hook() -> None:
    messages: list[str] = []

    submodules_module._maybe_update_status(_ns(), "ignored")
    submodules_module._maybe_update_status(_ns(_update_status=messages.append), "walking")

    assert messages == ["walking"]


def test_moduletype_instance_subtree_repaths_the_header_context_when_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repath_calls: list[dict[str, object]] = []
    header_contexts: list[object] = []
    repath_result = _ns(name="repath-result")
    helper = _ns(
        repath_context=lambda _context, **kwargs: repath_calls.append(kwargs) or repath_result,
        is_external_typename=lambda _name: True,
        bp=_ns(),
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
        param_reads_by_typedef={},
        param_ui_reads_by_typedef={},
        param_non_ui_reads_by_typedef={},
        param_writes_by_typedef={},
        analyzing_typedefs=set(),
        alias_links=[],
        contexts_by_module_path={},
    )
    child = ModuleTypeInstance(
        header=ModuleHeader(name="Inst", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduletype_name="ExternalType",
        parametermappings=[],
    )

    def _record_headers(_helper: object, _child: object, context: object, _path: list[str]) -> None:
        header_contexts.append(context)

    monkeypatch.setattr(submodules_module, "_walk_submodule_headers", _record_headers)

    submodules_module._walk_moduletype_instance_subtree(
        helper,
        child,
        scope_context(env={}),
        ["Root"],
        ["Root", "Inst"],
        ["Root", "Inst"],
    )

    assert repath_calls == [{"module_path": ["Root", "Inst"], "display_module_path": ["Root", "Inst"]}]
    assert header_contexts == [repath_result]


def test_external_mapping_usage_marks_known_read_and_write_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    propagated: list[MappingPropagation] = []
    helper = _ns(
        is_external_typename=lambda _name: True,
        bp=_ns(),
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
        param_reads_by_typedef={},
        param_ui_reads_by_typedef={},
        param_non_ui_reads_by_typedef={},
        param_writes_by_typedef={},
        analyzing_typedefs=set(),
        alias_links=[],
        contexts_by_module_path={},
    )
    child = ModuleTypeInstance(
        header=ModuleHeader(name="Mms", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduletype_name="MMSReadWrite",
        parametermappings=[
            _mapping(target=_varref("inputVariable"), source=_varref("ProgramVar")),
            _mapping(target=_varref("outputVariable"), source=_varref("ProgramVar")),
        ],
    )

    def _record(helper: object, request: MappingPropagation) -> None:
        del helper
        propagated.append(request)

    monkeypatch.setattr(submodules_module, "_propagate_mapping_to_parent", _record)

    submodules_module._walk_moduletype_instance_subtree(
        helper,
        child,
        scope_context(env={}),
        ["Root"],
        ["Root", "Mms"],
        ["Root", "Mms"],
        header_context=scope_context(env={}, module_path=["Root", "Mms"]),
    )

    assert [(request.child_used_reads, request.child_used_writes) for request in propagated] == [
        ({identifier_key("inputVariable")}, set()),
        (set(), {identifier_key("outputVariable")}),
    ]


def test_out_of_origin_consumer_actual_uses_environment_and_global_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    helper = _ns(out_of_origin_consumer_variable_ids=set())
    monkeypatch.setattr(submodules_module, "varname_base", lambda _ref: "source")

    submodules_module._record_out_of_origin_consumer_actual(
        helper,
        _mapping(target=_varref("Input"), source=None),
        _ns(),
        {},
    )
    assert helper.out_of_origin_consumer_variable_ids == set()

    submodules_module._record_out_of_origin_consumer_actual(
        helper,
        _mapping(target=_varref("Input"), source=_varref("Source")),
        _ns(),
        {},
    )
    assert helper.out_of_origin_consumer_variable_ids == set()

    helper.lookup_global_variable = lambda _name: source
    submodules_module._record_out_of_origin_consumer_actual(
        helper,
        _mapping(target=_varref("Input"), source=_varref("Source")),
        _ns(),
        {},
    )
    assert helper.out_of_origin_consumer_variable_ids == {id(source)}

    monkeypatch.setattr(submodules_module, "varname_base", lambda _ref: None)
    submodules_module._record_out_of_origin_consumer_actual(
        helper,
        _mapping(target=_varref("Input"), source=_varref("Source")),
        _ns(),
        {},
    )
    assert helper.out_of_origin_consumer_variable_ids == {id(source)}

    monkeypatch.setattr(submodules_module, "varname_base", lambda _ref: "source")
    submodules_module._record_out_of_origin_consumer_actual(
        helper,
        _mapping(target=_varref("Input"), source=_varref("Source")),
        _ns(),
        {"source": source},
    )
    assert helper.out_of_origin_consumer_variable_ids == {id(source)}


def test_walk_submodules_reports_truncated_and_short_debug_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages: list[str] = []
    frame = FrameModule(
        header=ModuleHeader(name="Frame", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduledef=None,
        modulecode=None,
        submodules=[],
    )
    helper = _ns(
        debug=True,
        _update_status=messages.append,
        limit_to_module_path=None,
        context_builder=_ns(
            build_for_frame=lambda *_args, **_kwargs: scope_context(env={}, module_path=["Root", "Frame"])
        ),
    )
    parent_context = scope_context(env={})
    monkeypatch.setattr(submodules_module, "_walk_submodule_headers", _ignore)
    monkeypatch.setattr(submodules_module, "_walk_framemodule_subtree", _ignore)

    submodules_module._walk_submodules(
        helper,
        [frame],
        parent_context,
        ["Root", "A", "B", "C"],
    )
    submodules_module._walk_submodules(
        helper,
        [frame],
        parent_context,
        ["Root"],
    )

    assert messages == [
        "walking module path ... > A > B > C > Frame",
        "walking module path Root > Frame",
    ]


def _signature(*field_names: str) -> tuple[tuple[str, str, bool, bool], ...]:
    return tuple((name, "", False, False) for name in field_names)


def test_contains_window_rejects_longer_slices_and_finds_contiguous_ones() -> None:
    assert submodules_module._contains_window(_signature("A", "B"), _signature("A", "B", "C")) is False
    assert submodules_module._contains_window(_signature("A", "B", "C"), _signature("B", "C")) is True
    assert submodules_module._contains_window(_signature("A", "B", "C"), _signature("A", "C")) is False


def _sequence() -> Sequence:
    return Sequence(name="Seq", type="", position=(0.0, 0.0), size=(1.0, 1.0))


def _record_type(name: str, field_names: tuple[str, ...]) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=[Variable(name=field_name, datatype=ScalarDatatype.INTEGER) for field_name in field_names],
    )


def test_datatype_duplication_keeps_identical_whole_layouts_together() -> None:
    issues: list[object] = []
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[
            _record_type("Alpha", ("P", "Q", "R")),
            _record_type("Beta", ("P", "Q", "R")),
        ],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )

    submodules_module._detect_datatype_duplications(
        _ns(bp=bp, is_from_root_origin=lambda *_args: True, append_issue=issues.append)
    )

    assert issues == []


def test_datatype_duplication_skips_a_smaller_window_inside_a_kept_candidate() -> None:
    issues: list[object] = []
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[
            _record_type("Alpha", ("P", "Q", "R", "S", "T", "X", "Y", "Z", "Q", "R", "S", "A")),
            _record_type("Beta", ("P", "Q", "R", "S", "T", "G", "H", "I", "J", "K", "L", "B")),
            _record_type("Gamma", ("P", "Q", "R", "S", "T", "U", "V", "W", "Q", "R", "S", "C")),
        ],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )

    submodules_module._detect_datatype_duplications(
        _ns(bp=bp, is_from_root_origin=lambda *_args: True, append_issue=issues.append)
    )

    assert len(issues) == 1
    assert issues[0].field_names == ("P", "Q", "R", "S", "T")
    assert issues[0].record_names == ("Alpha", "Beta", "Gamma")


def test_submodule_mixin_delegates_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []
    host = _ns(limit_to_module_path=None, display_module_path=["Root"])
    context = _ns(display_module_path=["Root"])
    frame = FrameModule(
        header=ModuleHeader(name="Frame", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduledef=None,
        modulecode=None,
        submodules=[],
    )
    instance = ModuleTypeInstance(header=frame.header, moduletype_name="FrameType", parametermappings=[])

    def _record(name: str) -> Callable[..., None]:
        def _recorder(*args: object, **_kwargs: object) -> None:
            calls.append((name, args))

        return _recorder

    monkeypatch.setattr(submodules_module, "_walk_submodule_headers", _record("headers"))
    monkeypatch.setattr(submodules_module, "_walk_singlemodule_subtree", _record("single"))
    monkeypatch.setattr(submodules_module, "_walk_framemodule_subtree", _record("frame"))
    monkeypatch.setattr(submodules_module, "_walk_moduletype_instance_subtree", _record("instance"))
    monkeypatch.setattr(submodules_module, "_propagate_mapping_to_parent", _record("propagate"))

    assert VariablesSubmodulesMixin._should_walk_submodule_path(host, ["Root", "Child"]) is True
    assert VariablesSubmodulesMixin._display_path_for_child(host, frame, context) == [
        "Root",
        submodules_module.decorate_segment("Frame", "FM"),
    ]
    VariablesSubmodulesMixin._walk_submodule_headers(host, frame, context, ["Root", "Frame"])
    VariablesSubmodulesMixin._walk_singlemodule_subtree(host, frame, context, ["Root"], ["Root", "F"], ["Root", "F"])
    VariablesSubmodulesMixin._walk_framemodule_subtree(host, frame, context, ["Root", "Frame"])
    VariablesSubmodulesMixin._walk_moduletype_instance_subtree(
        host,
        instance,
        context,
        ["Root"],
        ["Root", "Frame"],
        ["Root", "Frame"],
        header_context=context,
    )
    request = _mapping_propagation_for_test()
    VariablesSubmodulesMixin._propagate_mapping_to_parent(host, request)

    assert [name for name, _args in calls] == ["headers", "single", "frame", "instance", "propagate"]
    assert calls[-1][1][1] is request


def _mapping_propagation_for_test() -> MappingPropagation:
    return MappingPropagation(
        mapping=_mapping(target=_varref("Input"), source=_varref("Source")),
        child_used_reads=set(),
        child_ui_reads=set(),
        child_non_ui_reads=set(),
        child_used_writes=set(),
        parent_env={},
        parent_path=["Root"],
        external_typename=None,
    )


# ---------------------------------------------------------------------------
# Issue collection
# ---------------------------------------------------------------------------


def test_find_datatype_state_reports_and_skips_undecidable_names() -> None:
    state_a = issue_collection_module._DatatypeDefinitionState(
        datatype_name="Payload",
        module_path=("Root",),
        index=issue_collection_module.LeafPathIndex.empty(),
        library="LibA",
    )
    state_b = issue_collection_module._DatatypeDefinitionState(
        datatype_name="Payload",
        module_path=("Root",),
        index=issue_collection_module.LeafPathIndex.empty(),
        library="LibB",
    )
    states = {
        ("LIBA", "PAYLOAD"): state_a,
        ("LIBB", "PAYLOAD"): state_b,
    }
    errors: list[object] = []

    assert issue_collection_module._find_datatype_state(states, "Payload", "LibA") is state_a
    assert issue_collection_module._find_datatype_state(states, "Payload", None, on_ambiguity=errors.append) is None
    assert issue_collection_module._find_datatype_state(states, "Payload", None) is None

    assert len(errors) == 1
    assert errors[0].type_name == "Payload"
    assert set(errors[0].libraries) == {"LibA", "LibB"}


def _duplicate_datatypes() -> list[DataType]:
    first = _record_type("Payload", ("Leaf",))
    second = _record_type("Payload", ("Other",))
    first.origin_lib = "LibA"
    second.origin_lib = "LibB"
    return [first, second]


def test_leaf_index_reports_ambiguous_and_unknown_record_issues() -> None:
    warnings: list[object] = []
    ambiguous_helper = _ns(
        datatype_leaf_index_cache=None,
        type_graph=RecordGraph.from_datatypes(_duplicate_datatypes()),
        _warn_ambiguous_record=warnings.append,
    )

    ambiguous_index = issue_collection_module._leaf_index(ambiguous_helper, "Payload", None)

    assert ambiguous_index.leaf_keys == ()
    assert len(warnings) == 1
    assert set(warnings[0].libraries) == {"LibA", "LibB"}

    unknown_warnings: list[object] = []
    unknown_helper = _ns(
        datatype_leaf_index_cache=None,
        type_graph=RecordGraph.from_datatypes([]),
        _warn_ambiguous_record=unknown_warnings.append,
    )

    assert issue_collection_module._leaf_index(unknown_helper, "Missing", None).leaf_keys == ()
    assert unknown_warnings == []


@pytest.mark.parametrize(
    ("kind", "whole_read", "whole_write", "locations", "expected"),
    [
        ("read", True, False, [], True),
        ("read", False, False, [], False),
        ("write", False, True, [], True),
        ("write", False, False, [(("loc",), "write")], True),
        ("write", False, False, [(("loc",), "read")], False),
    ],
)
def test_whole_record_access_checks_the_matching_direction(
    kind: str,
    whole_read: bool,
    whole_write: bool,
    locations: list[tuple[object, str]],
    expected: bool,
) -> None:
    usage = SimpleNamespace(whole_read=whole_read, whole_write=whole_write, usage_locations=locations)

    assert issue_collection_module._has_whole_record_access(usage, kind) is expected


def _record_graph_from_leaf_paths(leaf_paths: dict[str, list[tuple[str, ...]]]) -> RecordGraph:
    datatypes: list[DataType] = []
    for name, paths in leaf_paths.items():
        field_names: list[str] = []
        for path in paths:
            if path and path[0] not in field_names:
                field_names.append(path[0])
        datatypes.append(
            DataType(
                name=name,
                description=None,
                datecode=None,
                var_list=[Variable(name=field_name, datatype=ScalarDatatype.INTEGER) for field_name in field_names],
            )
        )
    return RecordGraph.from_datatypes(datatypes)


def _asymmetry_helper(
    *,
    usage_by_id: dict[int, object],
    leaf_paths: dict[str, list[tuple[str, ...]]],
    selected: frozenset[IssueKind] | None = None,
) -> tuple[Any, list[object]]:
    issues: list[object] = []
    helper = _ns(
        _selected_issue_kinds=selected,
        record_graph=_record_graph_from_leaf_paths(leaf_paths),
        datatype_leaf_index_cache={},
        _warn_ambiguous_record=_ignore,
        get_usage=lambda variable: usage_by_id[id(variable)],
        append_issue=issues.append,
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
    )
    return helper, issues


def test_field_asymmetry_skips_missing_layouts_and_dependency_instances() -> None:
    unknown = Variable(name="Unknown", datatype="UnknownPayload")
    payload = Variable(name="Record", datatype="Payload")
    helper, issues = _asymmetry_helper(
        usage_by_id={
            id(unknown): _UsageStub(),
            id(payload): _UsageStub(field_reads={"Leaf": [["Root"]]}),
        },
        leaf_paths={"Payload": [("Leaf",)]},
    )

    issue_collection_module._add_field_usage_asymmetry_issues(
        helper,
        [
            _DatatypeFieldVariable(path=["Root"], variable=unknown, role="localvariable", root_owned=True),
            _DatatypeFieldVariable(path=["Root"], variable=payload, role="localvariable", root_owned=False),
        ],
    )

    assert issues == []


def test_field_asymmetry_skips_module_parameters_but_reports_local_instances() -> None:
    parameter = Variable(name="Parameter", datatype="ParameterPayload")
    local = Variable(name="Local", datatype="LocalPayload")
    second_local = Variable(name="SecondLocal", datatype="LocalPayload")
    helper, issues = _asymmetry_helper(
        usage_by_id={
            id(parameter): _UsageStub(field_reads={"Leaf": [["Root"]]}),
            id(local): _UsageStub(),
            id(second_local): _UsageStub(),
        },
        leaf_paths={
            "ParameterPayload": [("Leaf",)],
            "LocalPayload": [("Leaf",)],
        },
    )

    issue_collection_module._add_field_usage_asymmetry_issues(
        helper,
        [
            _DatatypeFieldVariable(path=["Root"], variable=parameter, role="moduleparameter", root_owned=True),
            _DatatypeFieldVariable(path=["Root"], variable=local, role="localvariable", root_owned=True),
            _DatatypeFieldVariable(path=["Root"], variable=second_local, role="localvariable", root_owned=True),
        ],
    )

    assert issues == []


def test_field_asymmetry_skips_read_only_when_the_whole_record_is_written() -> None:
    payload = Variable(name="Record", datatype="Payload")
    usage = VariableUsage(field_reads={"Leaf": []}, whole_write=True)
    helper, issues = _asymmetry_helper(
        usage_by_id={id(payload): usage},
        leaf_paths={"Payload": [("Leaf",)]},
    )

    issue_collection_module._add_field_usage_asymmetry_issues(
        helper,
        [_DatatypeFieldVariable(path=["Root"], variable=payload, role="localvariable", root_owned=True)],
    )

    assert issues == []


def test_is_const_field_rejects_a_path_through_a_scalar_field() -> None:
    inner = _record_type("Inner", ("Flag",))
    helper = _ns(
        type_graph=RecordGraph.from_datatypes([inner]),
        _warn_ambiguous_record=_ignore,
    )
    record = Variable(name="Record", datatype="Inner")

    assert issue_collection_module._is_const_field(helper, record, "Flag.Leaf") is False


def test_nested_datatype_access_ignores_an_unknown_record_type() -> None:
    inner = _record_type("Inner", ("Flag",))
    helper = _ns(
        type_graph=RecordGraph.from_datatypes([inner]),
        _warn_ambiguous_record=_ignore,
    )
    state = issue_collection_module._DatatypeDefinitionState(
        datatype_name="Inner",
        module_path=("Root",),
        index=issue_collection_module.LeafPathIndex.empty(),
    )
    datatype_state = {("", identifier_key("Inner")): state}

    issue_collection_module._record_nested_datatype_access(
        helper,
        datatype_state,
        Variable(name="Unknown", datatype="MissingRecord"),
        "Inner",
    )

    assert state.accessed_prefixes == set()
    assert state.has_whole_access is False


def test_is_const_field_rejects_an_unknown_record_or_missing_field() -> None:
    inner = _record_type("Inner", ("Flag",))
    helper = _ns(
        type_graph=RecordGraph.from_datatypes([inner]),
        _warn_ambiguous_record=_ignore,
    )

    assert (
        issue_collection_module._is_const_field(helper, Variable(name="Record", datatype="Inner"), "Missing") is False
    )
    assert (
        issue_collection_module._is_const_field(
            helper,
            Variable(name="Unknown", datatype="MissingRecord"),
            "Flag",
        )
        is False
    )


def _frame_module(
    name: str,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance],
) -> FrameModule:
    return FrameModule(
        header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduledef=None,
        modulecode=None,
        submodules=submodules,
    )


def test_variable_inventory_walks_frame_modules_and_respects_scope_limit() -> None:
    parameter = Variable(name="NestedParam", datatype=ScalarDatatype.INTEGER)
    typedef_parameter = Variable(name="TypeParam", datatype=ScalarDatatype.INTEGER)
    nested = SingleModule(
        header=_hdr("Nested"),
        moduledef=None,
        moduleparameters=[parameter],
        localvariables=[],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )
    moduletype = ModuleTypeDef(
        name="Container",
        moduleparameters=[typedef_parameter],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[moduletype],
        localvariables=[],
        submodules=[
            _frame_module("Frame", [nested]),
            _frame_module("EmptyFrame", []),
            ModuleTypeInstance(header=_hdr("TopInstance"), moduletype_name="Container", parametermappings=[]),
        ],
        modulecode=None,
        moduledef=None,
    )
    helper = _ns(
        bp=bp,
        limit_to_module_path=None,
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
        contexts_by_module_path={},
        is_from_root_origin=lambda *_args: True,
    )

    collected = issue_collection_module.iter_variables_for_datatype_field_analysis(helper)
    assert [(entry.variable.name, entry.role) for entry in collected] == [
        ("NestedParam", "moduleparameter"),
        ("TypeParam", "moduleparameter"),
    ]

    helper.limit_to_module_path = ["Root", "Frame"]
    limited = issue_collection_module.iter_variables_for_datatype_field_analysis(helper)
    assert [entry.variable.name for entry in limited] == ["NestedParam"]


def test_unused_datatype_scan_returns_when_no_root_datatype_exists() -> None:
    issues: list[object] = []
    helper = _ns(
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=[],
            submodules=[],
            modulecode=None,
            moduledef=None,
        ),
        limit_to_module_path=None,
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
        _selected_issue_kinds=None,
        is_from_root_origin=lambda *_args: True,
        contexts_by_module_path={},
        get_usage=lambda _variable: _UsageStub(),
        append_issue=issues.append,
    )

    issue_collection_module._add_unused_datatype_field_issues(helper)

    assert issues == []


def _unused_scan_helper(
    *,
    selected: frozenset[IssueKind] | None,
    usage: object,
) -> tuple[Any, list[object]]:
    record = Variable(name="Record", datatype="Payload")
    issues: list[object] = []
    helper = _ns(
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[_record_type("Payload", ("Leaf",))],
            moduletype_defs=[],
            localvariables=[record],
            submodules=[],
            modulecode=None,
            moduledef=None,
        ),
        limit_to_module_path=None,
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
        _selected_issue_kinds=selected,
        is_from_root_origin=lambda *_args: True,
        contexts_by_module_path={},
        record_graph=RecordGraph.from_datatypes([_record_type("Payload", ("Leaf",))]),
        datatype_leaf_index_cache={},
        _warn_ambiguous_record=_ignore,
        get_usage=lambda _variable: usage,
        append_issue=issues.append,
    )
    return helper, issues


def test_unused_datatype_scan_ignores_an_empty_normalized_field_path() -> None:
    helper, issues = _unused_scan_helper(
        selected=None,
        usage=SimpleNamespace(
            field_reads={".": []},
            field_writes={},
            whole_read=False,
            whole_write=False,
            usage_locations=[],
        ),
    )

    issue_collection_module._add_unused_datatype_field_issues(helper)

    assert [issue.kind for issue in issues] == [IssueKind.UNUSED_DATATYPE]


def test_unused_datatype_scan_suppresses_the_definition_issue_when_not_selected() -> None:
    helper, issues = _unused_scan_helper(
        selected=frozenset({IssueKind.FIELD_READ_ONLY}),
        usage=SimpleNamespace(
            field_reads={},
            field_writes={},
            whole_read=False,
            whole_write=False,
            usage_locations=[],
        ),
    )

    issue_collection_module._add_unused_datatype_field_issues(helper)

    assert issues == []


def test_global_scope_minimization_skips_summaries_without_access_modules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shared = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    issues: list[object] = []
    helper = _ns(
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=[shared],
            submodules=[],
            modulecode=None,
            moduledef=None,
        ),
        analyzed_target_is_library=False,
        _selected_issue_kinds=None,
        append_issue=issues.append,
        _trace=_ignore,
        trace=_ignore,
        _root_design_signal_ids=set(),
    )
    summary = issue_collection_module._RootVariableAccessSummary()
    monkeypatch.setattr(
        issue_collection_module,
        "_build_root_variable_access_summaries",
        lambda _self: {"SHARED": summary},
    )

    issue_collection_module._add_global_scope_minimization_issues(helper)

    assert issues == []


def test_high_fan_in_out_reports_a_writer_only_outlier(monkeypatch: pytest.MonkeyPatch) -> None:
    shared = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    issues: list[object] = []
    helper = _ns(
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=[shared],
            submodules=[],
            modulecode=None,
            moduledef=None,
        ),
        analyzed_target_is_library=False,
        _selected_issue_kinds=None,
        append_issue=issues.append,
        _trace=_ignore,
        trace=_ignore,
        _root_design_signal_ids=set(),
    )
    summary = issue_collection_module._RootVariableAccessSummary(
        reader_modules={("root", "reader")},
        writer_modules={("root", "writer1"), ("root", "writer2"), ("root", "writer3")},
        display_paths={
            ("root", "writer1"): ("Root", "Writer1"),
            ("root", "writer2"): ("Root", "Writer2"),
            ("root", "writer3"): ("Root", "Writer3"),
        },
    )
    monkeypatch.setattr(
        issue_collection_module,
        "_build_root_variable_access_summaries",
        lambda _self: {"SHARED": summary},
    )

    issue_collection_module._add_high_fan_in_out_issues(helper)

    assert len(issues) == 1
    assert "high fan-out with 3 writers" in (issues[0].role or "")
    assert "high fan-in" not in (issues[0].role or "")


def test_access_summaries_treat_an_unknown_access_kind_as_a_plain_access() -> None:
    shared = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    helper = _ns(
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=[shared],
            submodules=[],
            modulecode=None,
            moduledef=None,
        ),
        access_graph=_ns(
            events=[_access_event(("ROOT", "SHARED"), ["Root", "Worker"], "read")],
        ),
    )

    summaries = issue_collection_module._build_root_variable_access_summaries(helper)

    summary = summaries["SHARED"]
    assert summary.access_by_module == {("WORKER",): {"read"}}
    assert summary.reader_modules == set()
    assert summary.writer_modules == set()
    assert issue_collection_module._build_root_variable_access_summaries(helper) is summaries


def test_issue_collection_mixin_delegates_helpers() -> None:
    shared = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    issues: list[object] = []
    helper = _ns(
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=[shared],
            submodules=[],
            modulecode=None,
            moduledef=None,
        ),
        analyzed_target_is_library=False,
        _selected_issue_kinds=None,
        append_issue=issues.append,
        _trace=_ignore,
        trace=_ignore,
        access_graph=_ns(events=[]),
        type_graph=RecordGraph.from_datatypes([]),
        datatype_leaf_index_cache=None,
        _warn_ambiguous_record=_ignore,
        get_usage=lambda _variable: _UsageStub(),
        limit_to_module_path=None,
        contexts_by_module_path={},
        is_from_root_origin=lambda *_args: True,
        include_dependency_moduletype_usage=False,
        site_str=lambda: "Root",
    )

    assert VariablesIssueCollectionMixin._build_root_variable_access_summaries(helper) == {}
    assert [
        entry.variable.name
        for entry in VariablesIssueCollectionMixin.iter_variables_for_datatype_field_analysis(helper)
    ] == ["Shared"]
    VariablesIssueCollectionMixin._add_magic_number_issue(helper, ["Root"], 7, None)
    VariablesIssueCollectionMixin._add_magic_number_issue(helper, ["Root"], 42, None)
    assert [issue.kind for issue in issues] == [IssueKind.MAGIC_NUMBER]
    assert VariablesIssueCollectionMixin._add_field_usage_asymmetry_issues(helper) is None
    assert VariablesIssueCollectionMixin._add_unused_datatype_field_issues(helper) is None
    assert VariablesIssueCollectionMixin._add_hidden_global_coupling_issues(helper) is None
    assert VariablesIssueCollectionMixin._add_high_fan_in_out_issues(helper) is None
    assert VariablesIssueCollectionMixin._add_global_scope_minimization_issues(helper) is None
    empty_module = SingleModule(
        header=_hdr("Empty"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )
    assert VariablesIssueCollectionMixin._collect_issues_from_module(helper, empty_module, ["Root"]) is None


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def _run_helper(
    selected: frozenset[IssueKind] | None,
    **overrides: object,
) -> Any:
    helper = _ns(
        _issues=[],
        _param_mapping_issue_indexes={},
        context_builder=_ns(issues=[]),
        graphics_attachments=_ns(
            bindings=(),
            composite_occurrences=(),
            composite_records=(),
            picture_display_occurrences=(),
        ),
        _limit_to_module_path=None,
        _phase_timings=[],
        _alias_links=[],
        _analysis_warnings=[],
        _selected_issue_kinds=selected,
        _analyzed_target_is_library=False,
        _include_dependency_moduletype_usage=False,
        bp=_ns(header=_ns(name="Root"), localvariables=[], submodules=[], moduletype_defs=[]),
        debug=False,
        _trace=_ignore,
        _update_status=_ignore,
        _analyze_root_scope=_ignore,
        _analyze_library_dependency_typedef_usage=_ignore,
        _apply_alias_back_propagation=_ignore,
        _propagate_status_bindings=_ignore,
        _run_post_traversal_analyses=_ignore,
        _collect_basepicture_issues=_ignore,
        _collect_typedef_issues=_ignore,
        _add_global_scope_minimization_issues=_ignore,
        _add_hidden_global_coupling_issues=_ignore,
        _add_high_fan_in_out_issues=_ignore,
        _add_unused_datatype_field_issues=_ignore,
    )
    for name, value in overrides.items():
        setattr(helper, name, value)
    return helper


def test_run_counts_a_root_traversal_and_finalizes_with_fan_in_out_only() -> None:
    synced: list[str] = []
    shared_artifacts = _ns(counters=_ns(variable_root_traversals=0))
    helper = _run_helper(
        frozenset({IssueKind.HIGH_FAN_IN_OUT}),
        _shared_artifacts=shared_artifacts,
        _add_high_fan_in_out_issues=lambda: synced.append("fan"),
    )

    assert execution_module.run(helper) == []
    assert synced == ["fan"]
    assert shared_artifacts.counters.variable_root_traversals == 1


def test_run_builds_one_datatype_inventory_without_asymmetry_support() -> None:
    calls: list[str] = []
    helper = _run_helper(
        frozenset({IssueKind.UNUSED_DATATYPE_FIELD}),
        iter_variables_for_datatype_field_analysis=lambda: calls.append("iter") or [],
        _add_unused_datatype_field_issues=lambda _variables: calls.append("unused"),
    )

    assert execution_module.run(helper) == []
    assert calls == ["iter", "unused"]
    assert not hasattr(helper, "_add_field_usage_asymmetry_issues")


def test_has_sequences_detects_local_installed_and_nested_sequences() -> None:
    direct = _ns(modulecode=_ns(sequences=[object()]), submodules=[])

    assert execution_module._has_sequences(_ns(typedef_index={}), direct) is True


def test_has_sequences_skips_revisited_moduletypes_and_finds_nested_code() -> None:
    looper = ModuleTypeDef(
        name="Looper",
        moduleparameters=[],
        localvariables=[],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("Loop"),
                moduletype_name="Looper",
                parametermappings=[],
            )
        ],
        moduledef=None,
        modulecode=None,
    )
    start = _ns(
        modulecode=None,
        submodules=[ModuleTypeInstance(header=_hdr("Start"), moduletype_name="Looper", parametermappings=[])],
    )

    assert execution_module._has_sequences(_ns(typedef_index={identifier_key("Looper"): (looper,)}), start) is False

    nested = ModuleTypeDef(
        name="Inner",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=[], sequences=[_sequence()]),
    )
    nesting = ModuleTypeDef(
        name="Nesting",
        moduleparameters=[],
        localvariables=[],
        submodules=[ModuleTypeInstance(header=_hdr("InnerRef"), moduletype_name="Inner", parametermappings=[])],
        moduledef=None,
        modulecode=None,
    )
    nested_start = _ns(
        modulecode=None,
        submodules=[ModuleTypeInstance(header=_hdr("NestingRef"), moduletype_name="Nesting", parametermappings=[])],
    )

    assert execution_module._has_sequences(
        _ns(
            typedef_index={
                identifier_key("Nesting"): (nesting,),
                identifier_key("Inner"): (nested,),
            }
        ),
        nested_start,
    )

    plain = SingleModule(
        header=_hdr("Plain"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[], sequences=[_sequence()]),
        parametermappings=[],
    )

    assert execution_module._has_sequences(_ns(typedef_index={}), _ns(modulecode=None, submodules=[plain]))


def _origin(origin_file: str | None, _origin_lib: str | None = None) -> bool:
    return origin_file == "root.s"


def test_consumer_moduletypes_follow_datatypes_and_instantiation_chains() -> None:
    root_record = _record_type("RootRecord", ("Leaf",))
    root_record.origin_file = "root.s"
    duplicate_name = _ns(
        name="RootRecord",
        moduleparameters=[],
        localvariables=[],
        origin_file="dep.s",
        origin_lib=None,
    )
    mid_record = _ns(
        name="MidRecord",
        moduleparameters=[Variable(name="Leaf", datatype="RootRecord")],
        localvariables=[],
        origin_file="dep.s",
        origin_lib=None,
    )
    leaf_record = _ns(
        name="LeafRecord",
        moduleparameters=[Variable(name="Leaf", datatype="MidRecord")],
        localvariables=[],
        origin_file="dep.s",
        origin_lib=None,
    )
    unrelated_record = _ns(
        name="OtherRecord",
        moduleparameters=[],
        localvariables=[],
        origin_file="dep.s",
        origin_lib=None,
    )

    root_type = ModuleTypeDef(
        name="RootType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="root.s",
    )
    consumer_one = ModuleTypeDef(
        name="ConsumerOne",
        moduleparameters=[],
        localvariables=[Variable(name="Value", datatype="RootRecord")],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="dep.s",
    )
    consumer_two = ModuleTypeDef(
        name="ConsumerTwo",
        moduleparameters=[],
        localvariables=[],
        submodules=[ModuleTypeInstance(header=_hdr("One"), moduletype_name="ConsumerOne", parametermappings=[])],
        moduledef=None,
        modulecode=None,
        origin_file="dep.s",
    )
    unrelated = ModuleTypeDef(
        name="Unrelated",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="dep.s",
    )
    helper = _ns(
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[root_record, duplicate_name, mid_record, leaf_record, unrelated_record],
            moduletype_defs=[root_type, consumer_one, consumer_two, unrelated],
            localvariables=[],
            submodules=[],
            modulecode=None,
            moduledef=None,
        ),
        _is_from_root_origin=_origin,
    )

    assert execution_module._consumer_moduletype_names(helper) == {
        identifier_key("ConsumerOne"),
        identifier_key("ConsumerTwo"),
    }


def test_debug_summary_reports_suppressed_lookups_without_detail_maps(
    caplog: pytest.LogCaptureFixture,
) -> None:
    helper = _ns(
        _issues=[],
        _selected_issue_kinds=None,
        _phase_timings=[],
        _unresolved_variable_lookup_total=3,
        _unresolved_variable_lookup_counts=None,
        _unresolved_variable_lookup_examples=None,
    )

    with caplog.at_level(logging.DEBUG, logger="SattLint"):
        execution_module._log_debug_analysis_summary(helper, {})

    assert "Variables issue counts: none" in caplog.messages
    assert "Variables unresolved lookups: suppressed 3 ignored UI token hit(s)" in caplog.messages


def test_post_traversal_secure_scan_without_facts_records_no_issues() -> None:
    traces: list[tuple[str, dict[str, object]]] = []
    helper = _ns(
        _issues=[],
        _selected_issue_kinds=frozenset({IssueKind.SECURE_CANDIDATE}),
        _secure_candidate_facts=None,
        _trace=lambda name, **kwargs: traces.append((name, kwargs)),
        _limit_to_module_path=None,
        analyzed_target_is_library=False,
        debug=False,
        bp=_ns(origin_lib=None),
        contexts_by_module_path={},
    )

    execution_module._run_post_traversal_analyses(helper)

    assert helper._issues == []
    assert traces == [("secure-candidate-scan", {"added_issue_count": 0})]


def test_reset_analysis_state_tolerates_a_missing_context_builder() -> None:
    helper = _ns(_selected_issue_kinds=frozenset())

    execution_module._reset_analysis_state(helper)

    assert helper._issues == []
    assert not hasattr(helper, "context_builder")
    assert helper._secure_candidate_facts is None
    assert helper._root_variable_access_summary_cache == {}


def test_basepicture_scan_skips_submodules_when_no_usage_issue_kind_is_selected() -> None:
    collected: list[object] = []
    helper = _ns(
        _selected_issue_kinds=frozenset(),
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=[],
            submodules=[
                SingleModule(
                    header=_hdr("Ignored"),
                    moduledef=None,
                    moduleparameters=[],
                    localvariables=[],
                    submodules=[],
                    modulecode=None,
                    parametermappings=[],
                )
            ],
            modulecode=None,
            moduledef=None,
        ),
        _collect_issues_from_module=lambda *_args, **_kwargs: collected.append(object()),
    )

    execution_module._collect_basepicture_issues(helper, ["Root"])

    assert collected == []


def test_alias_back_propagation_ignores_unknown_usage_kinds() -> None:
    prefixed_parent = Variable(name="PrefixedParent", datatype="Payload")
    prefixed_child = Variable(name="PrefixedChild", datatype="Payload")
    direct_parent = Variable(name="DirectParent", datatype=ScalarDatatype.INTEGER)
    direct_child = Variable(name="DirectChild", datatype=ScalarDatatype.INTEGER)
    prefixed_usage = _UsageStub(usage_locations=[(("loc", 1), "debug")])
    direct_usage = _UsageStub(usage_locations=[(("loc", 2), "debug")])
    parent_usage = _UsageStub()
    direct_parent_usage = _UsageStub()
    usage_by_id = {
        id(prefixed_child): prefixed_usage,
        id(direct_child): direct_usage,
        id(prefixed_parent): parent_usage,
        id(direct_parent): direct_parent_usage,
    }
    helper = _ns(
        _alias_links=[(prefixed_parent, prefixed_child, "Alias"), (direct_parent, direct_child, "")],
        _get_usage=lambda variable: usage_by_id[id(variable)],
    )

    execution_module._apply_alias_back_propagation(helper)

    assert parent_usage.field_reads == {}
    assert parent_usage.field_writes == {}
    assert parent_usage.read is False
    assert parent_usage.written is False
    assert direct_parent_usage.read is False
    assert direct_parent_usage.written is False


def test_execution_mixin_delegates_phase_state_and_module_context() -> None:
    called: list[str] = []
    host = _ns()

    VariablesExecutionMixin._run_timed_phase(host, "phase", lambda: called.append("phase"))
    assert called == ["phase"]

    reset_host = _ns(_selected_issue_kinds=frozenset())
    VariablesExecutionMixin._reset_analysis_state(reset_host)
    assert reset_host._issues == []

    read_param = Variable(name="ReadParam", datatype=ScalarDatatype.INTEGER)
    module = SingleModule(
        header=_hdr("Worker"),
        moduledef=None,
        moduleparameters=[read_param],
        localvariables=[],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )
    context = scope_context(env={})
    module_host = _ns(
        _walk_moduledef=_ignore,
        _walk_module_code=_ignore,
        _walk_submodules=_ignore,
        _get_usage=lambda variable: _UsageStub(read=variable is read_param),
    )

    used_reads, used_ui_reads, used_non_ui_reads, used_writes = (
        VariablesExecutionMixin._analyze_single_module_with_context(
            module_host,
            module,
            context,
            ["Root", "Worker"],
        )
    )

    assert used_reads == {identifier_key("ReadParam")}
    assert used_ui_reads == set()
    assert used_non_ui_reads == {identifier_key("ReadParam")}
    assert used_writes == set()

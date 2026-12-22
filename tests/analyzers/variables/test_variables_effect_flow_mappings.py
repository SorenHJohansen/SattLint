"""Focused mapping propagation tests for effect-flow helpers."""

from __future__ import annotations

from collections import defaultdict
from typing import cast

import pytest
from sattline_parser.ast import MappingSource, VarRef
from sattline_parser.models.ast_model import (
    BasePicture,
    ModuleCode,
    ModuleTypeDef,
    ParameterMapping,
    ScalarDatatype,
    Variable,
)

from sattlint.analyzers.variables._variables_effect_flow import EffectFlowTracker, MappingPropagation
from sattlint.resolution import AccessKind
from sattlint.utils.casefolding import identifier_key
from tests.analyzers.variables.test_variables_effect_flow import build_tracker, scope_context, string_source
from tests.helpers.variable_test_support import hdr as _hdr
from tests.helpers.variable_test_support import varref as _varref


def test_effect_flow_tracker_collects_program_and_library_sink_keys() -> None:
    tracker, _edges, external_sinks, _usage, _access = build_tracker()
    external_sinks.add(("EXTERNAL", "SINK"))
    program_var = Variable(name="ProgramVar", datatype=ScalarDatatype.INTEGER)
    included_param = Variable(name="IncludedParam", datatype=ScalarDatatype.INTEGER)
    skipped_param = Variable(name="SkippedParam", datatype=ScalarDatatype.INTEGER)
    included_typedef = ModuleTypeDef(
        name="Included",
        moduleparameters=[included_param],
        localvariables=[],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )
    included_typedef.origin_file = "root.s"
    skipped_typedef = ModuleTypeDef(
        name="Skipped",
        moduleparameters=[skipped_param],
        localvariables=[],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )
    skipped_typedef.origin_file = "dep.s"
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[included_typedef, skipped_typedef],
        localvariables=[program_var],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )

    program_sinks = tracker.collect_effect_sink_keys(
        bp, analyzed_target_is_library=False, is_from_root_origin_fn=lambda _origin: True
    )
    library_sinks = tracker.collect_effect_sink_keys(
        bp,
        analyzed_target_is_library=True,
        is_from_root_origin_fn=lambda origin: origin == "root.s",
    )

    assert tracker.compute_effective_output_keys(set()) == set()
    assert program_sinks == {("EXTERNAL", "SINK"), ("ROOT", "PROGRAMVAR")}
    assert library_sinks == {("EXTERNAL", "SINK"), ("ROOT", "TYPEDEF:INCLUDED", "INCLUDEDPARAM")}


def test_frame_inherited_variable_keeps_declaration_effect_key() -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    parent = scope_context(env={"source": source}, module_path=["Root", "Parent"])
    frame = scope_context(env=parent.env, module_path=["Root", "Parent", "Frame"], parent_context=parent)
    tracker, _, _, _, _ = build_tracker()

    assert tracker.resolve_effect_key("Source", frame) == ("ROOT", "PARENT", "SOURCE")
    assert tracker.resolve_local_effect_key("Source", frame) == ("ROOT", "PARENT", "SOURCE")


def test_conditional_effect_scope_is_cleared_after_error() -> None:
    context = scope_context(
        env={
            "condition": Variable(name="Condition", datatype=ScalarDatatype.BOOLEAN),
            "output": Variable(name="Output", datatype=ScalarDatatype.BOOLEAN),
        }
    )
    tracker, edges, _, _, _ = build_tracker()
    with pytest.raises(RuntimeError, match="stop"), tracker.conditional_effects(_varref("Condition"), context):
        tracker.record_controlled_write("Output", context)
        raise RuntimeError("stop")
    edges.clear()
    tracker.record_controlled_write("Output", context)
    assert not edges


def test_effect_flow_tracker_propagates_internal_mapping_reads_writes_and_edges() -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    input_var = Variable(name="Input", datatype=ScalarDatatype.INTEGER)
    tracker, edges, _external, usage_by_name, _access = build_tracker()
    child_context = scope_context(env={"input": input_var}, module_path=["Root", "Child"])
    mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref("Source.Field"),
        source_literal=None,
    )

    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={identifier_key("Source"): source},
            parent_path=["Root", "Parent"],
            external_typename=None,
            child_context=child_context,
        )
    )

    assert edges == {
        ("SOURCE", "SOURCE"): {("ROOT", "CHILD", "INPUT")},
        ("ROOT", "CHILD", "INPUT"): {("SOURCE", "SOURCE")},
    }
    usage = usage_by_name["Source"]
    assert usage.field_reads == [("Field", ("Root", "Parent"))]
    assert usage.field_writes == [("Field", ("Root", "Parent"))]


def test_effect_flow_tracker_propagates_global_internal_field_mapping_and_ignores_invalid_local_source() -> None:
    global_source = Variable(name="GlobalSource", datatype=ScalarDatatype.INTEGER)
    invalid_local = Variable(name="InvalidLocal", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, _external, usage_by_name, access_calls = build_tracker()
    parent_context = scope_context(env={"globalsource": global_source}, module_path=["Root", "Parent"])
    global_internal_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=_varref("GlobalSource.Field"),
        source_literal=None,
    )
    invalid_local_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        # Deliberately not a variable reference, so the mapping must be ignored.
        source=cast(VarRef, invalid_local),
        source_literal=None,
    )

    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=global_internal_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename=None,
            parent_context=parent_context,
        )
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=invalid_local_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename=None,
        )
    )

    global_usage = usage_by_name["GlobalSource"]
    assert global_usage.field_reads == [("Field", ("Root", "Parent"))]
    assert global_usage.field_writes == [("Field", ("Root", "Parent"))]
    assert access_calls == []


def test_effect_flow_tracker_propagates_lookup_global_fallbacks_and_field_external_mappings() -> None:
    lookup_global = Variable(name="LookupGlobal", datatype=ScalarDatatype.INTEGER)
    fallback_global = Variable(name="FallbackGlobal", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, _external, usage_by_name, access_calls = build_tracker(
        lookup_global=lambda name: {
            "lookupglobal": lookup_global,
            "fallbackglobal": fallback_global,
        }.get(name.casefold())
    )

    local_field_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=string_source("LookupGlobal.Field"),
        source_literal=None,
    )
    global_field_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=string_source("FallbackGlobal.Field"),
        source_literal=None,
    )
    missing_local_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=string_source("Missing.Field"),
        source_literal=None,
    )
    parent_context = scope_context(
        env={"fallbackglobal": fallback_global},
        module_path=["Root", "Parent"],
    )

    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=local_field_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename="ExternalType",
            parent_context=parent_context,
        )
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=global_field_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename="ExternalType",
            parent_context=parent_context,
        )
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=missing_local_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename=None,
            parent_context=parent_context,
        )
    )

    assert usage_by_name["LookupGlobal"].field_reads == [("Field", ("Root", "Parent"))]
    assert usage_by_name["LookupGlobal"].field_writes == [("Field", ("Root", "Parent"))]
    assert usage_by_name["FallbackGlobal"].field_reads == [("Field", ("Root", "Parent"))]
    assert usage_by_name["FallbackGlobal"].field_writes == [("Field", ("Root", "Parent"))]
    assert len(access_calls) == 4


def test_effect_flow_tracker_external_global_mapping_records_external_sink() -> None:
    global_source = Variable(name="GlobalSource", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, external_sinks, _usage, _access = build_tracker()
    parent_context = scope_context(env={"globalsource": global_source}, module_path=["Root", "Parent"])

    external_global_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=_varref("GlobalSource.Field"),
        source_literal=None,
    )

    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=external_global_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={identifier_key("GlobalSource"): global_source},
            parent_path=["Root", "Parent"],
            external_typename="ExternalType",
            parent_context=parent_context,
        )
    )

    assert ("ROOT", "PARENT", "GLOBALSOURCE") in external_sinks


def test_effect_flow_tracker_external_local_mapping_records_external_sink() -> None:
    local_source = Variable(name="LocalSource", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, external_sinks, _usage, _access = build_tracker()
    parent_context = scope_context(env={"localsource": local_source}, module_path=["Root", "Parent"])

    external_local_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref("LocalSource"),
        source_literal=None,
    )

    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=external_local_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={identifier_key("LocalSource"): local_source},
            parent_path=["Root", "Parent"],
            external_typename="ExternalType",
            parent_context=parent_context,
        )
    )

    assert ("ROOT", "PARENT", "LOCALSOURCE") in external_sinks


def test_effect_flow_tracker_propagates_global_and_external_mappings() -> None:
    global_source = Variable(name="GlobalSource", datatype=ScalarDatatype.INTEGER)
    local_source = Variable(name="LocalSource", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, external_sinks, usage_by_name, access_calls = build_tracker()
    parent_context = scope_context(env={"globalsource": global_source}, module_path=["Root", "Parent"])

    global_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=_varref("GlobalSource.Member"),
        source_literal=None,
    )
    global_plain_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=_varref("GlobalSource"),
        source_literal=None,
    )
    missing_external_global_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=_varref("MissingGlobal"),
        source_literal=None,
    )
    local_external_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref("LocalSource"),
        source_literal=None,
    )
    missing_global_mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=None,
        source_literal=None,
    )

    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=global_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename="ExternalType",
            parent_context=parent_context,
        )
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=global_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename=None,
            parent_context=parent_context,
        )
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=global_plain_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename="ExternalType",
            parent_context=parent_context,
        )
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=global_plain_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename=None,
            parent_context=parent_context,
        )
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=missing_external_global_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename="ExternalType",
            parent_context=parent_context,
        )
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=local_external_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={identifier_key("LocalSource"): local_source},
            parent_path=["Root", "Parent"],
            external_typename="ExternalType",
            parent_context=parent_context,
        )
    )
    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=missing_global_mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename=None,
            parent_context=parent_context,
        )
    )

    global_usage = usage_by_name["GlobalSource"]
    local_usage = usage_by_name["LocalSource"]

    assert ("ROOT", "PARENT", "GLOBALSOURCE") in external_sinks
    assert global_usage.field_reads == [
        ("Member", ("Root", "Parent")),
        ("Member", ("Root", "Parent")),
    ]
    assert global_usage.field_writes == [
        ("Member", ("Root", "Parent")),
        ("Member", ("Root", "Parent")),
    ]
    assert global_usage.read_paths == [("Root", "Parent"), ("Root", "Parent")]
    assert global_usage.write_paths == [("Root", "Parent"), ("Root", "Parent")]
    assert local_usage.read_paths == [("Root", "Parent")]
    assert local_usage.write_paths == [("Root", "Parent")]
    assert {call[0] for call in access_calls} == {AccessKind.READ, AccessKind.WRITE}


def test_mapping_propagation_request_drives_a_child_read_to_the_parent_actual() -> None:
    """A request built from child usage credits the parent actual and links the flow."""
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    formal = Variable(name="Input", datatype=ScalarDatatype.INTEGER)
    tracker, edges, _external, usage_by_name, _access = build_tracker()
    child_context = scope_context(env={"input": formal}, module_path=["Root", "Child"])
    request = MappingPropagation(
        mapping=ParameterMapping(
            target=_varref("INPUT"),
            source_type=MappingSource.VARIABLE,
            is_duration=False,
            is_source_global=False,
            source=_varref("Source"),
            source_literal=None,
        ),
        child_used_reads={identifier_key("INPUT")},
        child_ui_reads=set(),
        child_non_ui_reads={identifier_key("INPUT")},
        child_used_writes=None,
        parent_env={identifier_key("Source"): source},
        parent_path=["Root", "Parent"],
        external_typename=None,
        child_context=child_context,
    )

    tracker.propagate_mapping_to_parent(request)

    usage = usage_by_name["Source"]
    assert usage.read_paths == [("Root", "Parent")]
    assert usage.write_paths == []
    assert edges == {("SOURCE", "SOURCE"): {("ROOT", "CHILD", "INPUT")}}


def test_mapping_propagation_without_a_usage_recorder_still_records_effect_flow() -> None:
    """A ``None`` usage recorder skips recording instead of raising."""
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    formal = Variable(name="Input", datatype=ScalarDatatype.INTEGER)
    edges: defaultdict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
    tracker = EffectFlowTracker(
        effect_flow_edges=edges,
        effect_flow_display_names={},
        external_effect_sinks=set(),
        effective_output_keys=set(),
        lookup_global_variable_fn=lambda _name: None,
        get_usage_fn=lambda _var: None,
        canonical_path_fn=lambda _path, _var, _field: None,
        record_access_fn=lambda _kind, _path, _ctx, _ref: None,
    )
    child_context = scope_context(env={"input": formal}, module_path=["Root", "Child"])
    parent_context = scope_context(env={}, module_path=["Root", "Parent"])

    for is_global, external_typename in ((False, None), (True, None), (False, "External")):
        tracker.propagate_mapping_to_parent(
            MappingPropagation(
                mapping=ParameterMapping(
                    target=_varref("INPUT"),
                    source_type=MappingSource.VARIABLE,
                    is_duration=False,
                    is_source_global=is_global,
                    source=_varref("Source.Field"),
                    source_literal=None,
                ),
                child_used_reads={identifier_key("INPUT")},
                child_ui_reads={identifier_key("INPUT")},
                child_non_ui_reads={identifier_key("INPUT")},
                child_used_writes={identifier_key("INPUT")},
                parent_env={identifier_key("Source"): source},
                parent_path=["Root", "Parent"],
                external_typename=external_typename,
                parent_context=parent_context if external_typename is not None else None,
                child_context=child_context,
            )
        )

    assert edges[("SOURCE", "SOURCE")] == {("ROOT", "CHILD", "INPUT")}


def test_external_mapping_without_parser_scope_raises_before_recording_access() -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, _external, usage_by_name, access_calls = build_tracker()
    mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref("Source.Field"),
        source_literal=None,
    )

    with pytest.raises(RuntimeError, match="requires a parser scope context"):
        tracker.propagate_mapping_to_parent(
            MappingPropagation(
                mapping=mapping,
                child_used_reads={identifier_key("INPUT")},
                child_ui_reads=set(),
                child_non_ui_reads={identifier_key("INPUT")},
                child_used_writes={identifier_key("INPUT")},
                parent_env={identifier_key("Source"): source},
                parent_path=["Root", "Parent"],
                external_typename="ExternalType",
                parent_context=None,
            )
        )

    assert usage_by_name == {}
    assert access_calls == []


def test_global_mapping_without_context_uses_lookup_global_fallback() -> None:
    resolved = Variable(name="GlobalSource", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, _external, usage_by_name, _access = build_tracker(
        lookup_global=lambda name: resolved if name.casefold() == "globalsource" else None
    )
    mapping = ParameterMapping(
        target=_varref("INPUT"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=_varref("GlobalSource"),
        source_literal=None,
    )

    tracker.propagate_mapping_to_parent(
        MappingPropagation(
            mapping=mapping,
            child_used_reads={identifier_key("INPUT")},
            child_ui_reads=set(),
            child_non_ui_reads={identifier_key("INPUT")},
            child_used_writes={identifier_key("INPUT")},
            parent_env={},
            parent_path=["Root", "Parent"],
            external_typename=None,
            parent_context=None,
        )
    )

    usage = usage_by_name["GlobalSource"]
    assert usage.read_paths == [("Root", "Parent")]
    assert usage.write_paths == [("Root", "Parent")]

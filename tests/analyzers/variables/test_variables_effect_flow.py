# pyright: reportPrivateUsage=false
"""Focused tests for effect-flow helper coverage and mapping propagation."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.ast import (
    Assignment,
    BinOp,
    BoolOp,
    Compare,
    FuncCall,
    LitStringTail,
    MappingSource,
    NotOp,
    TernaryOp,
    UnaryOp,
    VarTail,
)
from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
    VarRef,
)

from sattlint.analyzers.variables import _variables_effect_flow as effect_flow_module
from sattlint.analyzers.variables import _variables_effect_sources as effect_sources_module
from sattlint.analyzers.variables._variables_effect_flow import EffectFlowTracker
from sattlint.core import call_signatures as call_signatures_module
from sattlint.resolution import AccessKind, ContextBuilder, ScopeContext
from sattlint.utils.casefolding import identifier_key
from tests.helpers.variable_test_support import hdr as _hdr


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _missing_signature(name: str) -> None:
    """No builtin signature for any name."""
    return None


def _two_direction_signature(name: str) -> object:
    """A two-parameter signature for one function name only."""
    if name == "SignedFn":
        return SimpleNamespace(
            parameters=[
                SimpleNamespace(direction="in"),
                SimpleNamespace(direction="out"),
            ]
        )
    return None


def _missing_aware_ref_text(raw: object) -> str | None:
    """Ref text that reports one deliberately unresolvable name as missing."""
    if isinstance(raw, VarRef) and raw.name == "Missing":
        return None
    if isinstance(raw, VarRef):
        return raw.name
    return str(raw)


def string_source(text: str) -> VarRef:
    return VarRef(name=text)


def test_parameter_mapping_normalizes_string_variable_refs() -> None:
    mapping = ParameterMapping(
        target=_varref("Input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref("ParentLocal.Member"),
        source_literal=None,
    )

    assert mapping.target == _varref("Input")
    assert mapping.source == _varref("ParentLocal.Member")


class _UsageRecorder:
    def __init__(self) -> None:
        self.read_paths: list[tuple[str, ...]] = []
        self.ui_read_paths: list[tuple[str, ...]] = []
        self.write_paths: list[tuple[str, ...]] = []
        self.field_reads: list[tuple[str, tuple[str, ...]]] = []
        self.field_writes: list[tuple[str, tuple[str, ...]]] = []

    def mark_read(self, module_path: list[str], *, ui: bool = False) -> None:
        path_tuple = tuple(module_path)
        self.read_paths.append(path_tuple)
        if ui:
            self.ui_read_paths.append(path_tuple)

    def mark_ui_read(self, module_path: list[str]) -> None:
        self.mark_read(module_path, ui=True)

    def mark_written(self, module_path: list[str]) -> None:
        self.write_paths.append(tuple(module_path))

    def mark_field_read(self, field_path: str, location: list[str], *, ui: bool = False) -> None:
        if ui:
            self.ui_read_paths.append(tuple(location))
        self.field_reads.append((field_path, tuple(location)))

    def mark_field_written(self, field_path: str, location: list[str]) -> None:
        self.field_writes.append((field_path, tuple(location)))


def build_tracker(
    *,
    lookup_global: Callable[[str], Variable | None] | None = None,
) -> tuple[
    EffectFlowTracker,
    defaultdict[tuple[str, ...], set[tuple[str, ...]]],
    set[tuple[str, ...]],
    dict[str, _UsageRecorder],
    list[tuple[AccessKind, tuple[tuple[str, ...], str, str], tuple[str, ...], str]],
]:
    edges: defaultdict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
    effect_flow_display_names: dict[tuple[str, ...], str] = {}
    external_effect_sinks: set[tuple[str, ...]] = set()
    usage_by_name: dict[str, _UsageRecorder] = {}
    access_calls: list[tuple[AccessKind, tuple[tuple[str, ...], str, str], tuple[str, ...], str]] = []

    def _get_usage(variable: Variable) -> _UsageRecorder:
        return usage_by_name.setdefault(variable.name, _UsageRecorder())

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
        effect_flow_edges=edges,
        effect_flow_display_names=effect_flow_display_names,
        external_effect_sinks=external_effect_sinks,
        effective_output_keys=set(),
        lookup_global_variable_fn=lookup_global or (lambda _name: None),
        get_usage_fn=_get_usage,
        canonical_path_fn=_canonical_path,
        record_access_fn=_record_access,
    )
    return tracker, edges, external_effect_sinks, usage_by_name, access_calls


def scope_context(
    *,
    env: dict[str, Variable],
    param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]] | None = None,
    module_path: list[str] | None = None,
    parent_context: ScopeContext | None = None,
    frame: bool = False,
) -> ScopeContext:
    path = module_path or ["Root"]
    variables = list(env.values())
    if len(path) == 1:
        base_picture = BasePicture(
            header=_hdr(path[0]),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=variables,
            submodules=[],
            modulecode=None,
            moduledef=None,
        )
        context = ContextBuilder(base_picture).build_for_basepicture()
    else:
        module_variables: dict[tuple[str, ...], list[Variable]] = {}
        if parent_context is not None:
            parent_path = tuple(parent_context.module_path)
            if len(parent_path) > 1 and parent_path == tuple(path[: len(parent_path)]):
                module_variables[parent_path] = list(parent_context.env.values())
        module_variables[tuple(path)] = variables
        module_objects: list[SingleModule | FrameModule] = []
        child: SingleModule | FrameModule | None = None
        for index in range(len(path) - 1, 0, -1):
            prefix = tuple(path[: index + 1])
            local_variables = module_variables.get(prefix, [])
            if index == len(path) - 1:
                if frame:
                    child = FrameModule(
                        header=_hdr(path[index]),
                        moduledef=None,
                        moduleparameters=[],
                        localvariables=local_variables,
                        submodules=[],
                        modulecode=None,
                    )
                else:
                    child = SingleModule(
                        header=_hdr(path[index]),
                        moduledef=None,
                        moduleparameters=[],
                        localvariables=local_variables,
                        submodules=[],
                        modulecode=None,
                        parametermappings=[],
                    )
            else:
                child = SingleModule(
                    header=_hdr(path[index]),
                    moduledef=None,
                    moduleparameters=[],
                    localvariables=local_variables,
                    submodules=[cast(SingleModule | FrameModule, child)],
                    modulecode=None,
                    parametermappings=[],
                )
            module_objects.append(child)
        top = module_objects[-1] if module_objects else None
        if top is None:
            raise RuntimeError("test context module chain is incomplete")
        base_picture = BasePicture(
            header=_hdr(path[0]),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=[],
            submodules=[top],
            modulecode=None,
            moduledef=None,
        )
        builder = ContextBuilder(base_picture)
        context = builder.build_for_basepicture()
        walked_path = [path[0]]
        current_module: SingleModule | FrameModule = top
        for segment in path[1:]:
            walked_path.append(segment)
            if isinstance(current_module, FrameModule):
                context = builder.build_for_frame(
                    current_module,
                    context,
                    list(walked_path),
                    list(walked_path),
                )
            else:
                context = builder.build_for_single(
                    current_module,
                    context,
                    list(walked_path),
                    list(walked_path),
                )
            if current_module.submodules:
                next_module = current_module.submodules[0]
                if not isinstance(next_module, (SingleModule, FrameModule)):
                    raise RuntimeError("test context module chain contains a module type instance")
                current_module = next_module
        del module_objects
    overrides = {identifier_key(name): value for name, value in (param_mappings or {}).items()} or None
    if parent_context is None and overrides is None:
        return context
    return ScopeContext(
        session=context.session,
        primary=context._primary,
        fallback=context._fallback,
        module_path=path,
        display_module_path=path.copy(),
        parent_context=parent_context,
        mapping_overrides=overrides,
        current_library=context.current_library,
        current_file=context.current_file,
    )


def test_effect_source_helpers_cover_fallback_and_signature_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    mapped = Variable(name="Mapped", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, _external, _usage, _access = build_tracker()
    context = scope_context(
        env={identifier_key("Source"): source, identifier_key("Target"): target},
        param_mappings={"mapped": (mapped, "inner", ["Decl"], ["Decl"])},
    )

    def _signature(name: str) -> object:
        if name == "SignedFn":
            return SimpleNamespace(
                parameters=[
                    SimpleNamespace(direction="in"),
                    SimpleNamespace(direction="out"),
                    SimpleNamespace(direction="inout"),
                ]
            )
        return None

    monkeypatch.setattr(call_signatures_module, "get_function_signature", _signature)

    no_name_sources = effect_sources_module.collect_function_input_effect_keys(
        None,
        [_varref("Source"), [_varref("Mapped")]],
        context,
        resolve_effect_key=tracker.resolve_effect_key,
    )
    unknown_sources = effect_sources_module.collect_function_input_effect_keys(
        "UnknownFn",
        [BinOp(left=_varref("Source"), op="+", right=_varref("Mapped"))],
        context,
        resolve_effect_key=tracker.resolve_effect_key,
    )
    signed_sources = effect_sources_module.collect_function_input_effect_keys(
        "SignedFn",
        [_varref("Source"), _varref("Target"), _varref("Mapped")],
        context,
        resolve_effect_key=tracker.resolve_effect_key,
    )
    expression_sources = effect_sources_module.collect_expression_effect_sources(
        FuncCall(name="SignedFn", args=(_varref("Source"), _varref("Target"), _varref("Mapped"))),
        context,
        resolve_effect_key=tracker.resolve_effect_key,
    )

    expected = {("ROOT", "SOURCE"), ("DECL", "MAPPED")}
    assert no_name_sources == expected
    assert unknown_sources == expected
    assert signed_sources == expected
    assert expression_sources == expected


def test_effect_source_helpers_cover_every_expression_node_shape() -> None:
    context = scope_context(env={})

    def _resolve(reference: str, _context: object) -> tuple[str, ...]:
        return (reference.upper(),)

    def _collect(expression: object) -> set[tuple[str, ...]]:
        return effect_sources_module.collect_expression_effect_sources(
            expression,
            context,
            resolve_effect_key=_resolve,
        )

    assert _collect(BoolOp("OR", (_varref("Source"), True))) == {("SOURCE",)}
    assert _collect(NotOp(_varref("Source"))) == {("SOURCE",)}
    assert _collect(Compare(left=_varref("Source"), op="<", right=_varref("Other"))) == {
        ("SOURCE",),
        ("OTHER",),
    }
    assert _collect(UnaryOp(op="-", operand=_varref("Source"))) == {("SOURCE",)}
    assert _collect(
        TernaryOp(
            branches=((_varref("Cond"), _varref("Then")), (_varref("ElsifCond"), _varref("Elsif"))),
            else_expr=_varref("Else"),
        )
    ) == {("COND",), ("THEN",), ("ELSIFCOND",), ("ELSIF",), ("ELSE",)}
    assert _collect(
        TernaryOp(
            branches=((_varref("Cond"), _varref("Then")),),
            else_expr=None,
        )
    ) == {("COND",), ("THEN",)}
    assert _collect([_varref("Source"), (_varref("Other"),)]) == {("SOURCE",), ("OTHER",)}
    assert _collect(VarTail(direction="in", value="Source")) == set()
    assert _collect(LitStringTail(keyword="LitString", text="Source")) == set()
    assert _collect(3) == set()
    # An unmodelled node keeps the generic walk fallback.
    assert _collect(Assignment(target=_varref("Target"), value=_varref("Value"))) == {
        ("TARGET",),
        ("VALUE",),
    }


def test_effect_source_helpers_cover_guard_returns_and_missing_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    context = scope_context(env={"source": source})

    monkeypatch.setattr(call_signatures_module, "get_function_signature", _missing_signature)

    assert (
        effect_sources_module.collect_expression_effect_sources(
            None,
            context,
            resolve_effect_key=lambda _ref, _ctx: None,
        )
        == set()
    )

    assert (
        effect_sources_module.collect_function_input_effect_keys(
            "CopyVariable",
            [],
            context,
            resolve_effect_key=lambda _ref, _ctx: None,
        )
        == set()
    )
    assert (
        effect_sources_module.collect_function_input_effect_keys(
            "InitVariable",
            [_varref("Source")],
            context,
            resolve_effect_key=lambda _ref, _ctx: None,
        )
        == set()
    )
    assert (
        effect_sources_module.collect_expression_effect_sources(
            _varref("Missing"),
            context,
            resolve_effect_key=lambda _ref, _ctx: None,
        )
        == set()
    )


def test_effect_flow_tracker_initvariable_inputs_include_source_only() -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    context = scope_context(env={"source": source, "target": target})
    tracker = EffectFlowTracker(
        effect_flow_edges={},
        effect_flow_display_names={},
        external_effect_sinks=set(),
        effective_output_keys=set(),
        lookup_global_variable_fn=lambda _name: None,
        get_usage_fn=lambda _var: None,
        canonical_path_fn=lambda _path, _var, _field: None,
        record_access_fn=lambda _kind, _path, _ctx, _ref: None,
    )

    sources = tracker.collect_function_input_effect_keys(
        "CopyVariable",
        [_varref("Source"), _varref("Target")],
        context,
    )
    init_sources = tracker.collect_function_input_effect_keys(
        "InitVariable",
        [_varref("Target"), _varref("Source")],
        context,
    )

    assert sources == {("ROOT", "SOURCE")}
    assert init_sources == {("ROOT", "SOURCE")}


def test_effect_flow_tracker_resolve_and_assignment_helpers_cover_local_mapped_and_missing() -> None:
    local = Variable(name="Local", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    mapped = Variable(name="Mapped", datatype=ScalarDatatype.INTEGER)
    tracker, edges, _external, _usage, _access = build_tracker(
        lookup_global=lambda name: local if name == "fallback" else None
    )
    context = scope_context(
        env={"local": local, "target": target},
        param_mappings={"mapped": (mapped, "inner", ["Decl"], ["Decl"])},
    )
    resolved = Variable(name="Resolved", datatype=ScalarDatatype.INTEGER)
    resolved_context = scope_context(env={"resolved": resolved}, module_path=["Decl"])
    missing_context = scope_context(env={})

    assert tracker.resolve_effect_key("Local.Member", context) == ("ROOT", "LOCAL")
    assert tracker.resolve_effect_key("Resolved.Member", resolved_context) == ("DECL", "RESOLVED")
    assert tracker.resolve_effect_key("Missing", missing_context) is None
    assert tracker.resolve_local_effect_key("Local.Member", context) == ("ROOT", "LOCAL")
    assert tracker.resolve_local_effect_key("Unknown.Member", context) is None
    assert tracker.resolve_mapped_effect_source_key("Mapped.Value", context) == ("DECL", "MAPPED")
    assert tracker.resolve_mapped_effect_source_key("Unknown.Value", context) is None

    non_global_mapping = ParameterMapping(
        target=_varref("input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref("Local.Member"),
        source_literal=None,
    )
    invalid_mapping = ParameterMapping(
        target=_varref("input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=None,
        source_literal=None,
    )

    assert tracker.mapping_source_effect_key(
        non_global_mapping, parent_env={identifier_key("Local"): local}, parent_context=None
    ) == ("LOCAL", "LOCAL")
    assert tracker.mapping_source_effect_key(invalid_mapping, parent_env={}, parent_context=None) is None

    tracker.record_effect_flow(None, ("ROOT", "TARGET"))
    tracker.record_effect_flow(("ROOT", "SOURCE"), None)
    assert dict(edges) == {}

    tracker.record_assignment_effect_flow(
        "Target",
        BinOp(left=_varref("Local"), op="+", right=_varref("Mapped")),
        context,
    )

    assert edges == {
        ("ROOT", "LOCAL"): {("ROOT", "TARGET")},
        ("DECL", "MAPPED"): {("ROOT", "TARGET")},
    }


def test_effect_flow_tracker_mapping_source_effect_key_covers_string_parent_and_missing_cases() -> None:
    parent_local = Variable(name="ParentLocal", datatype=ScalarDatatype.INTEGER)
    parent_global = Variable(name="ParentGlobal", datatype=ScalarDatatype.INTEGER)
    tracker, _edges, _external, _usage, _access = build_tracker()
    parent_context = scope_context(
        env={"parentlocal": parent_local, "parentglobal": parent_global},
        module_path=["Root", "Parent"],
    )

    global_string = ParameterMapping(
        target=_varref("input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=string_source("ParentGlobal.Member"),
        source_literal=None,
    )
    missing_global = ParameterMapping(
        target=_varref("input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=string_source(""),
        source_literal=None,
    )
    unknown_global = ParameterMapping(
        target=_varref("input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=string_source("Unknown.Member"),
        source_literal=None,
    )
    local_string = ParameterMapping(
        target=_varref("input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=string_source("ParentLocal.Member"),
        source_literal=None,
    )
    missing_local = ParameterMapping(
        target=_varref("input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=string_source(""),
        source_literal=None,
    )
    unknown_local = ParameterMapping(
        target=_varref("input"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=string_source("Unknown.Member"),
        source_literal=None,
    )

    assert global_string.source == _varref("ParentGlobal.Member")
    assert local_string.source == _varref("ParentLocal.Member")

    assert tracker.mapping_source_effect_key(global_string, parent_env={}, parent_context=parent_context) == (
        "ROOT",
        "PARENT",
        "PARENTGLOBAL",
    )
    assert tracker.mapping_source_effect_key(missing_global, parent_env={}, parent_context=parent_context) is None
    assert tracker.mapping_source_effect_key(unknown_global, parent_env={}, parent_context=parent_context) is None
    assert tracker.mapping_source_effect_key(local_string, parent_env={}, parent_context=parent_context) == (
        "ROOT",
        "PARENT",
        "PARENTLOCAL",
    )
    assert tracker.mapping_source_effect_key(missing_local, parent_env={}, parent_context=None) is None
    assert tracker.mapping_source_effect_key(unknown_local, parent_env={}, parent_context=None) is None


def test_effect_flow_tracker_record_function_call_effect_flow_covers_special_and_signature_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    mapped = Variable(name="Mapped", datatype=ScalarDatatype.INTEGER)
    tracker, edges, _external, _usage, _access = build_tracker()
    context = scope_context(
        env={identifier_key("Source"): source, identifier_key("Target"): target},
        param_mappings={"mapped": (mapped, "inner", ["Decl"], ["Decl"])},
    )

    def _signature(name: str) -> object:
        if name == "SignedFn":
            return SimpleNamespace(
                parameters=[
                    SimpleNamespace(direction="in"),
                    SimpleNamespace(direction="out"),
                    SimpleNamespace(direction="inout"),
                ]
            )
        return None

    monkeypatch.setattr(call_signatures_module, "get_function_signature", _signature)

    tracker.record_function_call_effect_flow(None, [], context)
    tracker.record_function_call_effect_flow("CopyVariable", [_varref("Source")], context)
    tracker.record_function_call_effect_flow("CopyVariable", ["bad", _varref("Target")], context)
    assert dict(edges) == {}

    tracker.record_function_call_effect_flow("InitVariable", [_varref("Target"), _varref("Source")], context)
    assert edges == {("ROOT", "SOURCE"): {("ROOT", "TARGET")}}

    edges.clear()
    tracker.record_function_call_effect_flow(
        "SignedFn",
        [_varref("Source"), _varref("Target"), _varref("Mapped")],
        context,
    )
    tracker.record_function_call_effect_flow("UnknownFn", [_varref("Source")], context)

    assert ("ROOT", "TARGET") in edges[("ROOT", "SOURCE")]
    assert ("DECL", "MAPPED") in edges[("ROOT", "SOURCE")]
    assert ("DECL", "MAPPED") in edges[("DECL", "MAPPED")]


def test_effect_flow_tracker_record_function_call_effect_flow_ignores_unresolved_outputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    tracker, edges, _external, _usage, _access = build_tracker()
    context = scope_context(env={"source": source})

    monkeypatch.setattr(
        call_signatures_module,
        "get_function_signature",
        _two_direction_signature,
    )

    tracker.record_function_call_effect_flow("InitVariable", [_varref("Source")], context)
    tracker.record_function_call_effect_flow("InitVariable", ["bad", _varref("Source")], context)

    tracker.record_function_call_effect_flow(
        "SignedFn",
        [_varref("Source"), _varref("MissingTarget")],
        context,
    )

    assert dict(edges) == {}


def test_effect_flow_tracker_special_function_paths_ignore_unreadable_var_refs(monkeypatch: pytest.MonkeyPatch) -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    tracker, edges, _external, _usage, _access = build_tracker()
    context = scope_context(env={"source": source, "target": target})

    monkeypatch.setattr(
        effect_flow_module,
        "_var_ref_text",
        _missing_aware_ref_text,
    )

    tracker.record_function_call_effect_flow("CopyVariable", [_varref("Missing"), _varref("Target")], context)
    tracker.record_function_call_effect_flow("InitVariable", [_varref("Target"), _varref("Missing")], context)

    assert dict(edges) == {}


def test_effect_flow_tracker_records_dynamic_array_edges() -> None:
    array_var = Variable(name="Arr", datatype="ArrayObject")
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    tracker, edges, _external, _usage, _access = build_tracker()
    context = scope_context(env={"arr": array_var, "source": source, "target": target})

    tracker.record_function_call_effect_flow(
        "CreateArray",
        [_varref("Arr"), 1, 2, _varref("Source"), _varref("Target")],
        context,
    )
    tracker.record_function_call_effect_flow(
        "GetArray",
        [_varref("Arr"), 1, _varref("Target"), _varref("Source")],
        context,
    )
    tracker.record_function_call_effect_flow(
        "PutArray",
        [_varref("Arr"), 1, _varref("Source"), _varref("Target")],
        context,
    )

    assert ("ROOT", "ARR") in edges[("ROOT", "SOURCE")]
    assert ("ROOT", "TARGET") in edges[("ROOT", "ARR")]


def test_effect_flow_tracker_caches_resolved_keys_resets_and_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = Variable(name="Local", datatype=ScalarDatatype.INTEGER)
    context = scope_context(env={"local": local})
    tracker, _edges, _external, _usage, _access = build_tracker()

    first = tracker.resolve_effect_key("Local", context)
    second = tracker.resolve_effect_key("Local", context)
    assert first == ("ROOT", "LOCAL")
    assert second is first

    monkeypatch.setattr(effect_flow_module, "_EFFECT_KEY_CACHE_LIMIT", 1)
    assert tracker.resolve_effect_key("Local.Field", context) == ("ROOT", "LOCAL")
    assert list(tracker._resolved_effect_key_cache) == [(id(context), "Local.Field")]

    tracker.reset_effective_output_cache()
    assert tracker._resolved_effect_key_cache == {}
    assert tracker._folded_path_cache == {}


def test_conditional_effects_without_sources_skips_write_flow() -> None:
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    context = scope_context(env={"target": target})
    tracker, edges, _external, _usage, _access = build_tracker()

    with tracker.conditional_effects(_varref("Missing"), context):
        assert tracker._control_sources == []
        tracker.record_controlled_write("Target", context)

    tracker.record_controlled_write("Target", context)
    assert dict(edges) == {}


def test_effect_flow_tracker_deduplicates_edge_log_and_incoming_edges() -> None:
    tracker, edges, _external, _usage, _access = build_tracker()

    tracker.record_effect_flow(("ROOT", "SOURCE"), ("ROOT", "TARGET"))
    tracker.record_effect_flow(("ROOT", "SOURCE"), ("ROOT", "TARGET"))

    assert edges == {("ROOT", "SOURCE"): {("ROOT", "TARGET")}}
    assert tracker._edge_log == [(("ROOT", "SOURCE"), ("ROOT", "TARGET"))]
    assert tracker._incoming_edges[("ROOT", "TARGET")] == {("ROOT", "SOURCE")}


def test_effect_source_helpers_cover_nested_func_call_and_empty_fallback_refs() -> None:
    context = scope_context(env={})

    def _resolve(reference: str, _context: ScopeContext) -> tuple[str, ...] | None:
        if reference == "Missing":
            return None
        return (reference.upper(),)

    nested = effect_sources_module.collect_expression_effect_sources(
        BinOp(left=FuncCall(name="NestedFn", args=(_varref("Source"),)), op="+", right=_varref("Other")),
        context,
        resolve_effect_key=_resolve,
    )
    fallback = effect_sources_module.collect_expression_effect_sources(
        Assignment(target=_varref(""), value=_varref("Missing")),
        context,
        resolve_effect_key=_resolve,
    )

    assert nested == {("SOURCE",), ("OTHER",)}
    assert fallback == set()

# pyright: reportPrivateUsage=false
from __future__ import annotations

from typing import Any, cast

import pytest
from sattline_parser.ast import VarRef
from sattline_parser.models.ast_model import (
    DataType,
    FloatLiteral,
    ScalarDatatype,
    SFCFork,
    Variable,
)

from sattlint.analyzers import dataflow as dataflow_module
from sattlint.analyzers.dataflow import DataflowAnalyzer
from sattlint.analyzers.shared import _dedupe as dedupe_module
from sattlint.analyzers.variables import VariablesAnalyzer
from sattlint.analyzers.variables import _variables_access as variables_access_module
from sattlint.analyzers.variables import _variables_contracts as variables_contracts_module
from sattlint.core import call_signatures as call_signatures_module
from sattlint.parser_api import BasePicture, RecordGraph
from sattlint.reporting.variables_report import IssueKind
from sattlint.resolution import AccessKind, CanonicalPath, ScopeContext, expand_leaf_paths_for
from sattlint.utils.casefolding import identifier_key
from tests.helpers.alias_links import find_all_aliases
from tests.helpers.variable_access_contract_support import (
    DataflowAnalyzerType,
    dependency_scope_mixin_impl,
    make_strict_access_helper,
    variables_access_impl,
    variables_contracts_impl,
)
from tests.helpers.variable_test_support import hdr
from tests.helpers.variable_test_support import ns as _ns


def _unused_parent_context() -> ScopeContext:
    """Supply a parent scope the guarded branch never reads."""
    return ScopeContext(env={}, param_mappings={}, module_path=["Root"], display_module_path=["Root"])


def _type_graph(*records: tuple[str, tuple[tuple[str, ScalarDatatype | str], ...]]) -> RecordGraph:
    return RecordGraph.from_datatypes(
        [
            DataType(
                name=name,
                description=None,
                datecode=None,
                var_list=[Variable(name=field_name, datatype=datatype) for field_name, datatype in fields],
            )
            for name, fields in records
        ]
    )


def test_variables_access_wrapper_helpers_delegate_and_parse_fields() -> None:
    tracker_calls: list[tuple[str, object]] = []

    def _record_access(**kwargs: object) -> None:
        tracker_calls.append(("record", kwargs))

    def _mark_access(**kwargs: object) -> None:
        tracker_calls.append(("mark", kwargs))

    def _effect_key_for_variable(variable_obj: Variable, decl_path: list[str]) -> tuple[object, ...]:
        return ("effect", variable_obj.name, *decl_path)

    def _resolve_effect_key(full_ref: str, _context: object) -> tuple[str, str]:
        return ("resolved", full_ref)

    def _mapping_source_effect_key(_pm: object, **_kwargs: object) -> tuple[str]:
        return ("mapping",)

    def _resolve_local_effect_key(full_ref: str, _context: object) -> tuple[str, str]:
        return ("local", full_ref)

    def _resolve_mapped_effect_source_key(full_ref: str, _context: object) -> tuple[str, str]:
        return ("mapped", full_ref)

    def _record_effect_flow(source_key: object, target_key: object) -> None:
        tracker_calls.append(("flow", (source_key, target_key)))

    def _collect_function_input_effect_keys(
        fn_name: str | None,
        args: list[object],
        _context: object,
    ) -> set[tuple[str, int]]:
        return {(fn_name or "", len(args))}

    def _collect_expression_effect_sources(_obj: object, _context: object) -> set[tuple[str]]:
        return {("expr",)}

    def _record_assignment_effect_flow(target_ref: object, _expr: object, _context: object) -> None:
        tracker_calls.append(("assign", target_ref))

    def _record_function_call_effect_flow(fn_name: str | None, _args: list[object], _context: object) -> None:
        tracker_calls.append(("call", fn_name))

    def _record_controlled_write(full_ref: str, _context: object) -> None:
        tracker_calls.append(("controlled", full_ref))

    usage_tracker = _ns(
        record_access=_record_access,
        mark_ref_access=_mark_access,
    )
    effect_tracker = _ns(
        effect_key_for_variable=_effect_key_for_variable,
        resolve_effect_key=_resolve_effect_key,
        mapping_source_effect_key=_mapping_source_effect_key,
        resolve_local_effect_key=_resolve_local_effect_key,
        resolve_mapped_effect_source_key=_resolve_mapped_effect_source_key,
        record_effect_flow=_record_effect_flow,
        collect_function_input_effect_keys=_collect_function_input_effect_keys,
        collect_expression_effect_sources=_collect_expression_effect_sources,
        record_assignment_effect_flow=_record_assignment_effect_flow,
        record_function_call_effect_flow=_record_function_call_effect_flow,
        record_controlled_write=_record_controlled_write,
    )
    helper = _ns(
        usage_tracker=usage_tracker,
        effect_flow_tracker=effect_tracker,
        root_env={},
        any_var_index={identifier_key("Fallback"): [Variable(name="Fallback", datatype=ScalarDatatype.INTEGER)]},
    )
    variable = Variable(name="Demo", datatype=ScalarDatatype.INTEGER)

    def _resolve_variable(full_ref: str) -> tuple[Variable | None, str | None, list[str], None]:
        if full_ref == "local.field":
            return (None, None, [], None)
        return (variable, "field", ["Decl"], None)

    context = _ns(
        env={identifier_key("Local"): variable},
        param_mappings={identifier_key("Local"): object()},
        module_path=["Root"],
        resolve_variable=_resolve_variable,
        nearest_declaration_cache={},
    )

    assert variables_access_impl._canonical_path(helper, ["Root"], variable, "field..leaf") == CanonicalPath(
        ("Root", "Demo", "field", "leaf")
    )
    variables_access_impl._record_access(
        helper,
        AccessKind.READ,
        CanonicalPath(("Root", "Demo")),
        context,
        "Demo",
    )
    variables_access_impl._mark_ref_access(helper, "local.field", context, ["Root"], AccessKind.READ)
    variables_access_impl._mark_ref_access(helper, "resolved.field", context, ["Root"], AccessKind.WRITE)
    assert variables_access_impl._effect_key_for_variable(helper, variable, ["Root"]) == ("effect", "Demo", "Root")
    assert variables_access_impl._resolve_effect_key(helper, "x", context) == ("resolved", "x")
    assert variables_access_impl._mapping_source_effect_key(
        helper, _ns(target="x"), parent_env={}, parent_context=None
    ) == ("mapping",)
    assert variables_access_impl._resolve_local_effect_key(helper, "x", context) == ("local", "x")
    assert variables_access_impl._resolve_mapped_effect_source_key(helper, "x", context) == ("mapped", "x")
    variables_access_impl._record_effect_flow(helper, ("a",), ("b",))
    assert variables_access_impl._collect_function_input_effect_keys(helper, "Fn", [1], context) == {("Fn", 1)}
    assert variables_access_impl._collect_expression_effect_sources(helper, object(), context) == {("expr",)}
    variables_access_impl._record_assignment_effect_flow(helper, "dest", object(), context)
    variables_access_impl._record_function_call_effect_flow(helper, "Fn", [], context)

    assert len([call for call in tracker_calls if call[0] == "mark"]) == 2
    assert variables_access_impl._lookup_global_variable(helper, None) is None
    helper.root_env[identifier_key("Direct")] = variable
    assert variables_access_impl._lookup_global_variable(helper, "direct") is variable
    assert variables_access_impl._lookup_global_variable(helper, "fallback") is not None
    assert variables_access_impl._extract_field_path(helper, None) == (None, None)
    assert variables_access_impl._extract_field_path(helper, VarRef(name="Demo")) == (identifier_key("Demo"), None)
    assert variables_access_impl._extract_field_path(helper, VarRef(name="Demo.Field")) == (
        identifier_key("Demo"),
        "Field",
    )


def test_variables_access_effect_and_site_helpers_cover_remaining_branches() -> None:
    variable = Variable(name="Demo", datatype=ScalarDatatype.INTEGER)
    sink_keys = {("sink",)}

    def _is_from_root_origin(*_args: object) -> bool:
        return True

    def _collect_effect_sink_keys(_bp: object, _is_library: bool, _matcher: object) -> set[tuple[str]]:
        return sink_keys

    def _compute_effective_output_keys(keys: set[tuple[str]]) -> set[tuple[object, ...]]:
        if keys == sink_keys:
            return {("effect", "Demo", "Root")}
        return set()

    def _effect_key_for_variable(variable_obj: Variable, decl_path: list[str]) -> tuple[object, ...]:
        return ("effect", variable_obj.name, *decl_path)

    helper = _ns(
        bp=_ns(name="bp"),
        analyzed_target_is_library=False,
        is_from_root_origin=_is_from_root_origin,
        effect_flow_tracker=_ns(
            collect_effect_sink_keys=_collect_effect_sink_keys,
            compute_effective_output_keys=_compute_effective_output_keys,
            effect_key_for_variable=_effect_key_for_variable,
        ),
        effective_output_keys={("effect", "Demo", "Root")},
        contexts_by_module_path={},
        site_stack=[],
    )

    assert variables_access_impl._collect_effect_sink_keys(helper) == sink_keys
    assert variables_access_impl._compute_effective_output_keys(helper) == {("effect", "Demo", "Root")}
    assert variables_access_impl._has_output_effect(helper, variable, ["Root"]) is True
    assert variables_access_impl._site_str(helper) == ""

    variables_access_impl._push_site(helper, "")
    assert helper.site_stack == []
    variables_access_impl._push_site(helper, "Step")
    assert helper.site_stack == ["Step"]
    variables_access_impl._pop_site(helper)
    variables_access_impl._pop_site(helper)
    assert helper.site_stack == []


def test_shared_dedupe_helpers_cover_seen_and_index_paths() -> None:
    seen: set[tuple[str, ...]] = set()
    indexes: dict[tuple[str, ...], int] = {}

    assert dedupe_module.remember_once(seen, ("read",)) is True
    assert dedupe_module.remember_once(seen, ("read",)) is False
    assert dedupe_module.get_or_register_index(indexes, ("mapping",), 2) is None
    assert indexes == {("mapping",): 2}
    assert dedupe_module.get_or_register_index(indexes, ("mapping",), 9) == 2


def test_variables_access_strict_datatype_helper_covers_warning_and_error_paths() -> None:
    warnings: list[str] = []
    helper = make_strict_access_helper(
        type_graph=_type_graph(
            ("RecordType", (("Known", ScalarDatatype.INTEGER),)),
        ),
        warnings=warnings,
    )

    assert (
        variables_access_impl._strict_datatype_at_field_prefix(
            helper,
            ScalarDatatype.INTEGER,
            "field",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            use_path=["Root"],
        )
        == ScalarDatatype.INTEGER
    )
    assert any("cannot access field" in warning for warning in warnings)

    helper.fail_loudly = True
    with pytest.raises(ValueError):
        variables_access_impl._strict_datatype_at_field_prefix(
            helper,
            ScalarDatatype.INTEGER,
            "field",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            use_path=["Root"],
        )
    helper.fail_loudly = False

    assert (
        variables_access_impl._strict_datatype_at_field_prefix(
            helper,
            "opaque",
            "field",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            use_path=["Root"],
        )
        == "opaque"
    )

    assert (
        variables_access_impl._strict_datatype_at_field_prefix(
            helper,
            "Unknown",
            "field",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            use_path=["Root"],
        )
        == "Unknown"
    )

    helper.fail_loudly = True
    helper.unavailable_libraries = set()
    with pytest.raises(ValueError):
        variables_access_impl._strict_datatype_at_field_prefix(
            helper,
            "Unknown",
            "field",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            use_path=["Root"],
        )
    helper.fail_loudly = False
    helper.unavailable_libraries = {"Lib"}

    warnings.clear()
    assert (
        variables_access_impl._strict_datatype_at_field_prefix(
            helper,
            "RecordType",
            "know",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            use_path=["Root"],
        )
        == "RecordType"
    )
    assert any("Close matches" in warning for warning in warnings)


def test_variables_access_leaf_helper_covers_unknown_and_builtin_paths() -> None:
    warnings: list[str] = []
    helper = make_strict_access_helper(
        type_graph=_type_graph(
            ("RecordType", (("Known", ScalarDatatype.INTEGER),)),
        ),
        warnings=warnings,
    )

    helper.fail_loudly = True
    helper.unavailable_libraries = set()
    with pytest.raises(ValueError):
        variables_access_impl._iter_leaf_field_paths_strict(
            helper,
            "Unknown",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
        )

    helper.fail_loudly = False
    helper.unavailable_libraries = {"Lib"}
    warnings.clear()
    assert variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        "Unknown",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [()]
    assert warnings

    helper.unavailable_libraries = set()
    warnings.clear()
    assert variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        "Unknown",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [()]
    assert warnings

    helper.opaque_builtin_types = {"opaque"}
    assert variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        "opaque",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [()]
    assert variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        "AnyType",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [()]


def test_variables_access_leaf_helper_covers_record_and_cycle_paths() -> None:
    warnings: list[str] = []
    helper = make_strict_access_helper(
        type_graph=_type_graph(("RecordType", (("Leaf", "AnyType"),))),
        warnings=warnings,
    )
    assert variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        "RecordType",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [("Leaf",)]

    helper.type_graph = _type_graph(("Loop", (("Self", "Loop"),)))
    helper.fail_loudly = True
    helper.unavailable_libraries = set()
    with pytest.raises(ValueError):
        variables_access_impl._iter_leaf_field_paths_strict(
            helper,
            "Loop",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
        )


def test_variables_access_strict_and_leaf_helpers_cover_remaining_branches() -> None:
    warnings: list[str] = []
    helper = make_strict_access_helper(warnings=warnings)
    helper.fail_loudly = True
    helper.unavailable_libraries = set()

    helper.type_graph = _type_graph(("RecordType", (("Known", "Nested"),)))
    with pytest.raises(ValueError):
        variables_access_impl._strict_datatype_at_field_prefix(
            helper,
            "RecordType",
            "Missing",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            use_path=["Root"],
        )
    assert (
        variables_access_impl._strict_datatype_at_field_prefix(
            helper,
            "RecordType",
            "Known",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            use_path=["Root"],
        )
        == "Nested"
    )

    assert variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        ScalarDatatype.INTEGER,
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [()]

    helper.fail_loudly = False

    helper.type_graph = _type_graph(("Wrapper", (("Nested", "AnyType"),)))
    helper.unavailable_libraries = set()
    assert variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        "Wrapper",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [("Nested",)]

    helper.type_graph = _type_graph(("ScalarWrapper", (("Leaf", ScalarDatatype.INTEGER),)))
    assert variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        "ScalarWrapper",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [("Leaf",)]


def test_variables_access_record_wide_access_and_origin_helpers() -> None:
    variable = Variable(name="Demo", datatype="RecordType")

    def _resolve_missing_variable(*_args: object) -> tuple[None, None, list[str], None]:
        return (None, None, [], None)

    unresolved_context = _ns(resolve_variable=_resolve_missing_variable)
    helper = _ns(site_stack=["site"])
    with pytest.raises(ValueError):
        variables_access_impl._mark_record_wide_builtin_access(
            helper,
            "Demo",
            kind=AccessKind.READ,
            fn_name="Fn",
            context=unresolved_context,
            path=["Root"],
        )

    refs: list[tuple[str, bool]] = []

    def _resolve_present_variable(*_args: object) -> tuple[Variable, None, list[str], None]:
        return (variable, None, ["Root"], None)

    def _strict_record_type(*_args: object, **_kwargs: object) -> str:
        return "RecordType"

    def _iter_leaf_paths(*_args: object, **_kwargs: object) -> list[tuple[str, ...]]:
        return [(), ("Leaf",)]

    def _mark_ref_access(
        _self: object,
        syntactic_ref: str,
        _context: object,
        _path: list[str],
        _kind: AccessKind,
        is_ui_read: bool = False,
    ) -> None:
        refs.append((syntactic_ref, is_ui_read))

    context = _ns(resolve_variable=_resolve_present_variable)
    original_strict = variables_access_impl._strict_datatype_at_field_prefix
    original_iter = variables_access_impl._iter_leaf_field_paths_strict
    original_mark = variables_access_impl._mark_ref_access
    try:
        variables_access_impl._strict_datatype_at_field_prefix = _strict_record_type
        variables_access_impl._iter_leaf_field_paths_strict = _iter_leaf_paths
        variables_access_impl._mark_ref_access = _mark_ref_access
        variables_access_impl._mark_record_wide_builtin_access(
            helper,
            "Demo",
            kind=AccessKind.WRITE,
            fn_name="Fn",
            context=context,
            path=["Root"],
            is_ui_read=True,
        )
    finally:
        variables_access_impl._strict_datatype_at_field_prefix = original_strict
        variables_access_impl._iter_leaf_field_paths_strict = original_iter
        variables_access_impl._mark_ref_access = original_mark

    assert refs == [("Demo", True), ("Demo.Leaf", True)]

    library_helper = _ns(
        analyzed_target_is_library=True,
        bp=_ns(origin_lib="RootLib", origin_file="RootLib.s"),
    )
    assert variables_access_module.is_from_root_origin(library_helper, "Other.s", "rootlib") is True

    class BrokenPath:
        def __init__(self, value: str) -> None:
            self.value = value

        def rsplit(self, sep: str, maxsplit: int) -> list[str]:
            return self.value.rsplit(sep, maxsplit)

    fallback_helper = _ns(
        analyzed_target_is_library=False,
        bp=_ns(origin_file=BrokenPath("Root.s")),
    )
    assert variables_access_module.is_from_root_origin(fallback_helper, cast(str, BrokenPath("Root.x"))) is True
    assert (
        variables_access_module.is_from_root_origin(_ns(analyzed_target_is_library=False, bp=_ns()), "Root.x") is False
    )

    broken_library_helper = _ns(
        analyzed_target_is_library=True,
        bp=_ns(origin_lib="Root", origin_file=BrokenPath("Root.s")),
    )
    assert variables_access_module.is_from_root_origin(broken_library_helper, "Other.s", "root") is True

    strict_library_helper = _ns(
        _analyzed_target_is_library=True,
        bp=_ns(origin_lib="ProjectLib", origin_file="RootLib.s"),
    )
    assert DataflowAnalyzerType._is_from_root_origin(strict_library_helper, "Other.s", "projectlib") is False
    assert (
        dependency_scope_mixin_impl._is_from_root_origin(
            strict_library_helper,
            "Other.s",
            "projectlib",
        )
        is False
    )

    specific_library_helper = _ns(
        _analyzed_target_is_library=True,
        bp=_ns(origin_lib="RootLib", origin_file="RootLib.s"),
    )
    assert DataflowAnalyzerType._is_from_root_origin(specific_library_helper, "Other.s", "rootlib") is True
    assert (
        dependency_scope_mixin_impl._is_from_root_origin(
            specific_library_helper,
            "Other.s",
            "rootlib",
        )
        is True
    )


def test_dataflow_facade_delegates_to_its_implementation() -> None:
    delegate_probe: Any = DataflowAnalyzer.__new__(DataflowAnalyzer)
    delegate_probe._issues = ["issue"]
    delegate_probe._unavailable_libraries = {"Lib"}

    def _build_scope_context(*args: object, **kwargs: object) -> tuple[str, tuple[object, ...], dict[str, object]]:
        return ("scope", args, kwargs)

    def _seed_state(
        _state: object,
        module_path: list[str],
        variables: list[object],
    ) -> dict[tuple[str], tuple[tuple[str, ...], int]]:
        return {("seeded",): (tuple(module_path), len(variables))}

    def _build_single_context(
        _mod: object,
        _parent_context: object,
        module_path: list[str],
    ) -> tuple[str, tuple[str, ...]]:
        return ("single", tuple(module_path))

    def _build_typedef_context(
        _moduletype: object,
        _instance: object,
        _parent_context: object,
        module_path: list[str],
    ) -> tuple[str, tuple[str, ...]]:
        return ("typedef", tuple(module_path))

    def _analyze_block(
        statements: list[object],
        _context: object,
        _module_path: list[str],
        _state: object,
    ) -> dict[tuple[str], int]:
        return {("block",): len(statements)}

    def _evaluate_condition(
        _condition: object,
        _context: object,
        _module_path: list[str],
        _state: object,
    ) -> bool:
        return True

    delegate_probe._build_scope_context = _build_scope_context
    delegate_probe._seed_state = _seed_state
    delegate_probe._build_single_context = _build_single_context
    delegate_probe._build_typedef_context = _build_typedef_context
    delegate_probe._analyze_block = _analyze_block
    delegate_probe._evaluate_condition = _evaluate_condition

    assert delegate_probe.issues == ["issue"]
    assert delegate_probe.unavailable_libraries == {"Lib"}
    assert (
        delegate_probe.build_scope_context(
            [Variable(name="Param", datatype=ScalarDatatype.INTEGER)],
            param_mappings={},
            module_path=["Root"],
            current_library=None,
            parent_context=None,
        )[0]
        == "scope"
    )
    assert delegate_probe.seed_state({}, ["Root"], [Variable(name="Local", datatype=ScalarDatatype.INTEGER)]) == {
        ("seeded",): (("Root",), 1)
    }
    assert delegate_probe.build_single_context(_ns(), _ns(), ["Root", "Child"]) == ("single", ("Root", "Child"))
    assert delegate_probe.build_typedef_context(_ns(), _ns(), _ns(), ["Root", "TypeDef"]) == (
        "typedef",
        ("Root", "TypeDef"),
    )
    assert delegate_probe.analyze_block([1, 2], _ns(), ["Root"], {}) == {("block",): 2}
    assert delegate_probe.evaluate_condition(True, _ns(), ["Root"], {}) is True


def test_dataflow_call_side_effects_apply_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    probe: Any = DataflowAnalyzer.__new__(DataflowAnalyzer)
    state = {("seed",): 1}
    context = _ns(module_path=["Root"])
    assert probe._apply_call_side_effects(None, [], context, state) is state

    def _resolve_no_signature(_name: object) -> None:
        return None

    monkeypatch.setattr(call_signatures_module, "get_function_signature", _resolve_no_signature)
    assert probe._apply_call_side_effects("Fn", [], context, state) is state

    applied_writes: list[tuple[str | None, object, tuple[str, ...], bool]] = []
    resolved_map = {
        "skip": None,
        "old": _ns(state_access="old"),
        "new": _ns(state_access=None),
    }

    def _apply_write_target(
        resolved: object,
        value: object,
        next_state: dict[tuple[str, ...], object],
        *,
        module_path: list[str],
        treat_as_root_overwrite: bool = False,
    ) -> dict[tuple[str, ...], object]:
        applied_writes.append(
            (
                getattr(resolved, "state_access", None),
                value,
                tuple(module_path),
                treat_as_root_overwrite,
            )
        )
        updated = dict(next_state)
        updated[("written",)] = value
        return updated

    def _resolve_ref(arg: str, _context: object) -> object:
        return resolved_map[arg]

    def _resolve_signature(_name: object) -> object:
        return _ns(parameters=[_ns(direction="out"), _ns(direction="inout"), _ns(direction="out")])

    probe._resolve_ref = _resolve_ref
    probe._apply_write_target = _apply_write_target
    monkeypatch.setattr(call_signatures_module, "get_function_signature", _resolve_signature)

    next_state = probe._apply_call_side_effects("Fn", ["skip", "old", "new"], context, state)

    assert applied_writes == [(None, dataflow_module.UNKNOWN, ("Root",), False)]
    assert next_state[("written",)] is dataflow_module.UNKNOWN


def test_dataflow_scalar_helpers_compare_arith_and_labels() -> None:
    write_probe: Any = DataflowAnalyzer.__new__(DataflowAnalyzer)
    context = _ns(module_path=["Root"])
    state = {("seed",): 1}

    def _resolve_missing_ref(_expr: object, _context: object) -> None:
        return None

    write_probe._resolve_ref = _resolve_missing_ref
    assert write_probe._write_target({"var_name": "missing"}, 1, context, state) is state

    helper_probe: Any = DataflowAnalyzer.__new__(DataflowAnalyzer)

    def _field(_datatype: object, field_name: str, *, library: object = None) -> object | None:
        if field_name == "missing":
            return None
        return _ns(datatype=None, state=True)

    def _record(_datatype: object, *, library: object = None) -> object | None:
        if _datatype == "RecordType":
            return _ns(fields_by_key={identifier_key("leaf"): _field(_datatype, "leaf")}, library=library)
        return None

    def _resolve_context_variable(full_name: str) -> tuple[Variable | None, str, list[str], None]:
        if full_name == "Missing":
            return (None, "", ["Root"], None)
        return (Variable(name="Value", datatype=ScalarDatatype.INTEGER), "", ["Root"], None)

    helper_probe._type_graph = _ns(field=_field, record=_record)

    missing_context = _ns(
        module_path=["Root"],
        resolve_variable=_resolve_context_variable,
    )
    assert helper_probe._resolve_ref({"var_name": 1}, missing_context) is None
    assert helper_probe._resolve_ref({"var_name": "Missing"}, missing_context) is None
    assert helper_probe._resolve_state_flag(_ns(state=False, datatype=None), "leaf") is False
    assert helper_probe._resolve_state_flag(_ns(state=True, datatype=None), "leaf") is True
    assert helper_probe._resolve_state_flag(_ns(state=False, datatype="RecordType"), "missing") is False

    assert helper_probe._compare_values(1, "==", 1) is True
    assert helper_probe._compare_values(1, "<>", 2) is True
    assert helper_probe._compare_values(1, "<", 2) is True
    assert helper_probe._compare_values(2, ">", 1) is True
    assert helper_probe._compare_values(1, "<=", 1) is True
    assert helper_probe._compare_values(2, ">=", 1) is True
    assert helper_probe._compare_values(1, "<", "x") is None
    assert helper_probe._compare_values(1, "?", 1) is None

    assert helper_probe._apply_arithmetic("+", True, 2) is dataflow_module.UNKNOWN
    assert helper_probe._apply_arithmetic("+", "x", 2) is dataflow_module.UNKNOWN
    assert helper_probe._apply_arithmetic("+", 1, 2) == 3
    assert helper_probe._apply_arithmetic("-", 4, 1) == 3
    assert helper_probe._apply_arithmetic("*", 2, 3) == 6
    assert helper_probe._apply_arithmetic("/", 4, 0) is dataflow_module.UNKNOWN
    assert helper_probe._apply_arithmetic("/", 5, 2) == 2.5
    assert helper_probe._apply_arithmetic("%", 5, 2) is dataflow_module.UNKNOWN

    assert helper_probe._static_literal(FloatLiteral(2.5)) == 2.5
    assert helper_probe._static_literal(1.5) == 1.5
    assert helper_probe._static_literal("label") == "label"

    assert helper_probe._sequence_node_label(_ns(name="Gate")) == "SimpleNamespace:Gate"
    assert helper_probe._sequence_node_label(SFCFork(targets=("Left", "Right"))) == "SFCFork:Left,Right"
    assert helper_probe._sequence_node_label(object()) == "object"


def test_variables_contracts_cover_guard_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    parameter = Variable(name="Required", datatype=ScalarDatatype.INTEGER)
    mapping = _ns(target={"var_name": "Required"})
    mod = _ns(moduleparameters=[parameter], parametermappings=[mapping])
    calls: list[str] = []

    def _record_checked(*_args: object, **_kwargs: object) -> None:
        calls.append("checked")

    def _raise_unexpected_issue(_issue: object) -> None:
        raise AssertionError("unexpected issue")

    suppressed_single = _ns(
        _suppress_param_mapping_validation_depth=1,
        check_param_mapping=_record_checked,
    )
    variables_contracts_impl._check_param_mappings_for_single(
        suppressed_single, mod, {}, {}, _unused_parent_context(), ["Root"]
    )
    assert calls == []

    unrelated_kinds_single = _ns(
        _selected_issue_kinds={IssueKind.IMPLICIT_LATCH},
        check_param_mapping=_record_checked,
    )
    variables_contracts_impl._check_param_mappings_for_single(
        unrelated_kinds_single, mod, {}, {}, _unused_parent_context(), ["Root"]
    )
    assert calls == []

    active_single = _ns(
        _selected_issue_kinds={IssueKind.STRING_MAPPING_MISMATCH},
        check_param_mapping=_record_checked,
    )
    variables_contracts_impl._check_param_mappings_for_single(
        active_single, mod, {}, {}, _unused_parent_context(), ["Root"]
    )
    assert calls == ["checked"]

    inst = _ns(moduletype_name="Missing", parametermappings=[mapping])

    def _raise_should_not_resolve(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("should not resolve")

    def _raise_missing_typedef(*_args: object, **_kwargs: object) -> object:
        raise ValueError("missing")

    def _resolve_typedef(*_args: object, **_kwargs: object) -> object:
        return _ns(moduleparameters=[parameter])

    monkeypatch.setattr(
        variables_contracts_module,
        "resolve_moduletype_def_strict",
        _raise_should_not_resolve,
    )
    suppressed_inst = _ns(
        _suppress_param_mapping_validation_depth=1,
        bp=_ns(),
        unavailable_libraries=set(),
        append_issue=_raise_unexpected_issue,
        check_param_mapping=_record_checked,
    )
    variables_contracts_impl._check_param_mappings_for_type_instance(
        suppressed_inst, inst, {}, _unused_parent_context(), ["Root"]
    )

    unrelated_kinds_inst = _ns(
        _selected_issue_kinds={IssueKind.IMPLICIT_LATCH},
        bp=_ns(),
        unavailable_libraries=set(),
        append_issue=_raise_unexpected_issue,
        check_param_mapping=_record_checked,
    )
    variables_contracts_impl._check_param_mappings_for_type_instance(
        unrelated_kinds_inst, inst, {}, _unused_parent_context(), ["Root"]
    )

    monkeypatch.setattr(
        variables_contracts_module,
        "resolve_moduletype_def_strict",
        _raise_missing_typedef,
    )
    missing_typedef_inst = _ns(
        _selected_issue_kinds={IssueKind.STRING_MAPPING_MISMATCH},
        bp=_ns(),
        unavailable_libraries=set(),
        append_issue=_raise_unexpected_issue,
        check_param_mapping=_record_checked,
    )
    calls.clear()
    variables_contracts_impl._check_param_mappings_for_type_instance(
        missing_typedef_inst, inst, {}, _unused_parent_context(), ["Root"]
    )
    assert calls == []

    monkeypatch.setattr(
        variables_contracts_module,
        "resolve_moduletype_def_strict",
        _resolve_typedef,
    )
    resolved_inst = _ns(
        _selected_issue_kinds={IssueKind.STRING_MAPPING_MISMATCH},
        bp=_ns(),
        unavailable_libraries=set(),
        append_issue=_raise_unexpected_issue,
        check_param_mapping=_record_checked,
    )
    calls.clear()
    variables_contracts_impl._check_param_mappings_for_type_instance(
        resolved_inst, inst, {}, _unused_parent_context(), ["Root"]
    )
    assert calls == ["checked"]


def test_variables_contracts_skip_an_instance_whose_default_resolution_is_missing() -> None:
    calls: list[str] = []

    def _record_checked(*_args: object, **_kwargs: object) -> None:
        calls.append("checked")

    def _resolve_none(*_args: object, **_kwargs: object) -> None:
        return None

    inst = _ns(moduletype_name="MissingType", parametermappings=[_ns(target={"var_name": "Required"})])
    unknown_resolver = _ns(
        _selected_issue_kinds={IssueKind.STRING_MAPPING_MISMATCH},
        bp=_ns(),
        unavailable_libraries=set(),
        check_param_mapping=_record_checked,
        context_builder=_ns(resolve_moduletype=_resolve_none),
    )

    variables_contracts_impl._check_param_mappings_for_type_instance(
        unknown_resolver,
        inst,
        {},
        _unused_parent_context(),
        ["Root"],
    )

    assert calls == []


def test_variables_contracts_cover_remaining_loop_and_guard_branches() -> None:
    guard_calls: list[str] = []
    mapped_parameter = Variable(name="Mapped", datatype=ScalarDatatype.INTEGER)
    idle_parameter = Variable(name="Idle", datatype=ScalarDatatype.INTEGER)
    mapping = _ns(target={"var_name": "Mapped"})

    def _append_guard_checked(*_args: object, **_kwargs: object) -> None:
        guard_calls.append("checked")

    single_helper = _ns(
        _selected_issue_kinds={IssueKind.IMPLICIT_LATCH},
        check_param_mapping=_append_guard_checked,
    )
    single_mod = _ns(moduleparameters=[mapped_parameter, idle_parameter], parametermappings=[mapping])
    variables_contracts_impl._check_param_mappings_for_single(
        single_helper,
        single_mod,
        {},
        {},
        _unused_parent_context(),
        ["Root"],
    )
    assert guard_calls == []

    single_helper._selected_issue_kinds = {
        IssueKind.STRING_MAPPING_MISMATCH,
        IssueKind.MIN_MAX_MAPPING_MISMATCH,
    }
    variables_contracts_impl._check_param_mappings_for_single(
        single_helper,
        single_mod,
        {},
        {},
        _unused_parent_context(),
        ["Root"],
    )
    assert guard_calls == ["checked"]

    param_check_calls: list[tuple[str, object | None]] = []

    def _lookup_env_var(_source_ref: object, _env: object) -> None:
        return None

    def _check_string_mapping(*_args: object, **_kwargs: object) -> list[str]:
        return ["string"]

    def _check_min_max_mapping(*_args: object, **_kwargs: object) -> list[str]:
        return ["range"]

    def _append_param_check_issue(pm: Any, issue: object | None) -> None:
        param_check_calls.append((pm.source["var_name"], issue))

    check_helper = _ns(
        _selected_issue_kinds={IssueKind.STRING_MAPPING_MISMATCH},
        lookup_env_var_from_varname_dict=_lookup_env_var,
        root_env={},
        contract_validator=_ns(),
        string_validator=_ns(check_string_mapping=_check_string_mapping),
        min_max_validator=_ns(check_min_max_mapping=_check_min_max_mapping),
        append_param_mapping_issue=_append_param_check_issue,
    )
    variables_contracts_impl._check_param_mapping(
        check_helper,
        _ns(is_source_global=False, source={"var_name": "Unknown"}, source_literal=None),
        None,
        {},
        None,
        ["Root"],
    )
    variables_contracts_impl._check_param_mapping(
        check_helper,
        _ns(is_source_global=False, source={"var_name": "Unknown"}, source_literal=None),
        Variable(name="Target", datatype=ScalarDatatype.INTEGER),
        {},
        None,
        ["Root"],
    )
    assert param_check_calls == []


def test_issue_kind_gates_read_the_analyzer_selection() -> None:
    header = hdr("Root")
    restricted = VariablesAnalyzer(BasePicture(header=header), selected_issue_kinds={IssueKind.IMPLICIT_LATCH})
    assert variables_contracts_impl.selected_issue_kinds(restricted) == frozenset({IssueKind.IMPLICIT_LATCH})
    assert variables_contracts_impl.should_collect_issue_kind(restricted, IssueKind.IMPLICIT_LATCH)
    assert not variables_contracts_impl.should_collect_issue_kind(restricted, IssueKind.UNUSED)
    assert not variables_contracts_impl.should_collect_any_issue_kinds(restricted, frozenset({IssueKind.UNUSED}))
    assert variables_contracts_impl.explicitly_selected_issue_kinds(restricted, frozenset({IssueKind.IMPLICIT_LATCH}))

    unrestricted = VariablesAnalyzer(BasePicture(header=header))
    assert variables_contracts_impl.selected_issue_kinds(unrestricted) is None
    assert variables_contracts_impl.should_collect_issue_kind(unrestricted, IssueKind.UNUSED)
    assert variables_contracts_impl.should_collect_any_issue_kinds(unrestricted, frozenset({IssueKind.UNUSED}))
    assert not variables_contracts_impl.explicitly_selected_issue_kinds(unrestricted, frozenset({IssueKind.UNUSED}))


def test_leaf_path_expansion_is_shared_between_graph_and_strict_helper() -> None:
    graph = _type_graph(
        ("Outer", (("Nested", "Mid"), ("Direct", ScalarDatatype.INTEGER))),
        ("Mid", (("Inner", ScalarDatatype.INTEGER),)),
        ("Loop", (("Self", "Loop"),)),
    )
    helper = make_strict_access_helper(type_graph=graph, fail_loudly=False, unavailable_libraries=set())

    strict_paths = variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        "Outer",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    )
    assert tuple(strict_paths) == tuple(expand_leaf_paths_for(graph, "Outer"))

    assert tuple(expand_leaf_paths_for(graph, "Loop")) == (("Self",),)
    with pytest.raises(ValueError, match="datatype cycle"):
        variables_access_impl._iter_leaf_field_paths_strict(
            helper,
            "Loop",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
        )

    assert tuple(expand_leaf_paths_for(graph, "MissingRecord")) == ((),)
    with pytest.raises(ValueError, match="unknown record datatype"):
        variables_access_impl._iter_leaf_field_paths_strict(
            make_strict_access_helper(type_graph=graph, fail_loudly=True, unavailable_libraries=set()),
            "MissingRecord",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
        )


def test_ambiguous_global_name_is_not_resolved_to_an_arbitrary_declaration() -> None:
    first = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    second = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    helper = _ns(root_env={}, any_var_index={identifier_key("Shared"): [first, second]})

    assert variables_access_impl._lookup_global_variable(helper, "shared") is None

    helper.any_var_index[identifier_key("Shared")] = [first, first]
    assert variables_access_impl._lookup_global_variable(helper, "shared") is first


def test_find_all_aliases_keeps_each_field_prefix_for_the_same_variable() -> None:
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    child = Variable(name="Child", datatype=ScalarDatatype.INTEGER)

    aliases = find_all_aliases(target, [(target, child, "Left"), (target, child, "Right")])

    assert sorted(prefix for variable, prefix in aliases if variable is child) == ["Left", "Right"]


def test_find_all_aliases_terminates_on_a_self_mapping() -> None:
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)

    aliases = find_all_aliases(target, [(target, target, "Field")])

    # The self mapping adds no distinct variable, and revisiting it would only
    # extend the prefix forever, so the walk terminates with no aliases.
    assert aliases == []


def test_leaf_expansion_treats_nested_opaque_and_anytype_names_as_leaves() -> None:
    graph = _type_graph(
        ("Wrapper", (("Nested", "AnyType"),)),
        ("OpaqueWrapper", (("Nested", "opaque"),)),
    )
    helper = make_strict_access_helper(
        type_graph=graph,
        fail_loudly=True,
        unavailable_libraries=set(),
        opaque_builtin_types={identifier_key("opaque")},
    )

    assert variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        "Wrapper",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [("Nested",)]
    assert variables_access_impl._iter_leaf_field_paths_strict(
        helper,
        "OpaqueWrapper",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [("Nested",)]

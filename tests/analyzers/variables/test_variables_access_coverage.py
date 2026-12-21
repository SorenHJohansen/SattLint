# pyright: reportPrivateUsage=false
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from sattline_parser.ast import VarRef
from sattline_parser.models.ast_model import DataType, ScalarDatatype, Variable

from sattlint.analyzers.variables import _variables_access as access_module
from sattlint.models.usage import VariableUsage
from sattlint.parser_api import RecordGraph
from sattlint.resolution import AccessKind, AmbiguousRecordInfo
from sattlint.utils.casefolding import identifier_key
from tests.helpers.variable_access_contract_support import make_strict_access_helper
from tests.helpers.variable_test_support import ns as _ns

_mixin: Any = access_module.VariablesAccessMixin


def _ambiguous_type_graph() -> RecordGraph:
    return RecordGraph.from_datatypes(
        [
            DataType(
                name="SharedRecord",
                description=None,
                datecode=None,
                var_list=[Variable(name="Field", datatype=ScalarDatatype.INTEGER)],
                origin_lib="LibA",
                origin_file="A.s",
            ),
            DataType(
                name="SharedRecord",
                description=None,
                datecode=None,
                var_list=[Variable(name="Field", datatype=ScalarDatatype.STRING)],
                origin_lib="LibB",
                origin_file="B.s",
            ),
        ]
    )


def _ambiguous_helper(*, fail_loudly: bool, unavailable_libraries: set[str]) -> Any:
    helper = make_strict_access_helper(
        type_graph=_ambiguous_type_graph(),
        fail_loudly=fail_loudly,
        unavailable_libraries=unavailable_libraries,
    )
    warned: list[AmbiguousRecordInfo] = []
    helper._warn_ambiguous_record = warned.append
    helper.ambiguous_warnings = warned
    return helper


def test_record_graph_accessor_prefers_record_graph_then_type_graph_then_empty() -> None:
    record_graph = RecordGraph.from_datatypes(())

    assert access_module._record_graph_of(_ns(record_graph=record_graph)) is record_graph
    assert access_module._record_graph_of(_ns(type_graph=record_graph)) is record_graph
    fallback = access_module._record_graph_of(_ns())
    assert isinstance(fallback, RecordGraph)
    assert fallback is not record_graph


def test_strict_datatype_treats_opaque_builtin_types_as_leaves() -> None:
    helper = make_strict_access_helper(opaque_builtin_types={identifier_key("Opaque")})

    result = access_module._strict_datatype_at_field_prefix(
        helper,
        "Opaque",
        "Any.Field",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
        use_path=["Root"],
    )

    assert result == "Opaque"


def test_strict_datatype_reports_ambiguous_records_when_not_failing_loudly() -> None:
    helper = _ambiguous_helper(fail_loudly=False, unavailable_libraries=set())

    result = access_module._strict_datatype_at_field_prefix(
        helper,
        "SharedRecord",
        "Field",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
        use_path=["Root"],
        library=None,
    )

    assert result == "SharedRecord"
    assert len(helper.ambiguous_warnings) == 1
    assert helper.ambiguous_warnings[0].type_name == "SharedRecord"


def test_strict_datatype_raises_for_ambiguous_records_when_failing_loudly() -> None:
    helper = _ambiguous_helper(fail_loudly=True, unavailable_libraries=set())

    with pytest.raises(ValueError, match="ambiguous record datatype 'SharedRecord'") as excinfo:
        access_module._strict_datatype_at_field_prefix(
            helper,
            "SharedRecord",
            "Field",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            use_path=["Root"],
            library=None,
        )
    assert excinfo.value.__cause__ is not None


def test_leaf_expansion_reports_ambiguous_records_without_a_library() -> None:
    helper = _ambiguous_helper(fail_loudly=False, unavailable_libraries=set())

    paths = access_module._iter_leaf_field_paths_strict(
        helper,
        "SharedRecord",
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
        library=None,
    )

    assert paths == [()]
    assert len(helper.ambiguous_warnings) == 1


def test_leaf_expansion_raises_for_ambiguous_records_when_failing_loudly() -> None:
    helper = _ambiguous_helper(fail_loudly=True, unavailable_libraries=set())

    with pytest.raises(ValueError) as excinfo:
        access_module._iter_leaf_field_paths_strict(
            helper,
            "SharedRecord",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            library="LibX",
        )

    assert "which several libraries declare" in str(excinfo.value)
    assert "library 'LibX' does not decide it" in str(excinfo.value)


def test_secure_candidate_access_omits_empty_step_and_transition_names() -> None:
    writes: list[tuple[str, str]] = []
    transition_reads: list[tuple[str, str]] = []

    def _record_write(variable: Variable, _decl_path: list[str], _decl_display: list[str], site: str) -> None:
        writes.append((variable.name, site))

    def _record_transition_read(
        variable: Variable,
        _decl_path: list[str],
        _decl_display: list[str],
        site: str,
    ) -> None:
        transition_reads.append((variable.name, site))

    facts = SimpleNamespace(record_write=_record_write, record_transition_read=_record_transition_read)
    helper = _ns(
        _secure_candidate_facts=facts,
        _secure_in_step=True,
        _secure_step_name="",
        _secure_in_transition=True,
        _secure_transition_name="",
        site_stack=["Root", "Panel"],
    )
    variable = Variable(name="SecureValue", datatype=ScalarDatatype.INTEGER)

    access_module._record_secure_candidate_access(helper, variable, "", ["Root"], ["Root"], AccessKind.WRITE)
    access_module._record_secure_candidate_access(helper, variable, "", ["Root"], ["Root"], AccessKind.READ)

    assert writes == [("SecureValue", "Root > Panel")]
    assert transition_reads == [("SecureValue", "Root > Panel")]

    helper._secure_step_name = "Fill"
    helper._secure_transition_name = "Run"
    access_module._record_secure_candidate_access(helper, variable, "", ["Root"], ["Root"], AccessKind.WRITE)
    access_module._record_secure_candidate_access(helper, variable, "", ["Root"], ["Root"], AccessKind.READ)

    assert writes[-1] == ("SecureValue", "Root > Panel > STEP:Fill")
    assert transition_reads[-1] == ("SecureValue", "Root > Panel > TRANSITION:Run")

    access_module._record_secure_candidate_access(helper, variable, "Field", ["Root"], ["Root"], AccessKind.WRITE)
    assert len(writes) == 2


def test_effective_output_keys_ignore_ui_reads_without_a_local_effect_key() -> None:
    variable = Variable(name="UiRead", datatype=ScalarDatatype.INTEGER)

    def _collect_effect_sink_keys(
        _bp: object,
        _is_library: bool,
        _matcher: object,
    ) -> set[tuple[str, ...]]:
        return {("sink",)}

    def _compute_effective_output_keys(keys: set[tuple[str, ...]]) -> set[tuple[str, ...]]:
        return set(keys)

    def _resolve_local_effect_key(_full_ref: str, _context: object) -> tuple[str, ...] | None:
        return None

    def _is_from_root_origin(*_args: object) -> bool:
        return True

    def _get_usage(_variable: Variable) -> VariableUsage:
        return VariableUsage(ui_read=True)

    tracker = _ns(
        collect_effect_sink_keys=_collect_effect_sink_keys,
        compute_effective_output_keys=_compute_effective_output_keys,
        resolve_local_effect_key=_resolve_local_effect_key,
    )
    helper = _ns(
        bp=_ns(name="bp"),
        analyzed_target_is_library=False,
        is_from_root_origin=_is_from_root_origin,
        effect_flow_tracker=tracker,
        contexts_by_module_path={("Root",): _ns(env={identifier_key("UiRead"): variable})},
        get_usage=_get_usage,
    )

    assert access_module._compute_effective_output_keys(helper) == {("sink",)}


def test_access_mixin_forwards_the_remaining_helpers() -> None:
    variable = Variable(name="Demo", datatype=ScalarDatatype.INTEGER)
    context = _ns(env={}, param_mappings={}, module_path=["Root"])
    flows: list[tuple[object, object]] = []

    def _effect_key_for_variable(_variable: object, _path: list[str]) -> tuple[str, str]:
        return ("effect", "Demo")

    def _resolve_effect_key(full_ref: str, _context: object) -> tuple[str, str]:
        return ("resolved", full_ref)

    def _mapping_source_effect_key(_pm: object, **_kwargs: object) -> tuple[str]:
        return ("mapping",)

    def _resolve_local_effect_key(full_ref: str, _context: object) -> tuple[str, str]:
        return ("local", full_ref)

    def _resolve_mapped_effect_source_key(full_ref: str, _context: object) -> tuple[str, str]:
        return ("mapped", full_ref)

    def _record_effect_flow(source: object, target: object) -> None:
        flows.append((source, target))

    def _collect_function_input_effect_keys(
        _fn: str | None,
        args: list[object],
        _context: object,
    ) -> set[tuple[str, int]]:
        return {("arity", len(args))}

    def _collect_expression_effect_sources(_obj: object, _context: object) -> set[tuple[str]]:
        return {("expr",)}

    def _collect_effect_sink_keys(_bp: object, _library: bool, _matcher: object) -> set[tuple[str]]:
        return {("sink",)}

    def _warn(_message: str) -> None:
        return None

    def _warn_ambiguous_record(_error: object) -> None:
        return None

    def _is_from_root_origin(*_args: object) -> bool:
        return True

    tracker = _ns(
        effect_key_for_variable=_effect_key_for_variable,
        resolve_effect_key=_resolve_effect_key,
        mapping_source_effect_key=_mapping_source_effect_key,
        resolve_local_effect_key=_resolve_local_effect_key,
        resolve_mapped_effect_source_key=_resolve_mapped_effect_source_key,
        record_effect_flow=_record_effect_flow,
        collect_function_input_effect_keys=_collect_function_input_effect_keys,
        collect_expression_effect_sources=_collect_expression_effect_sources,
        collect_effect_sink_keys=_collect_effect_sink_keys,
    )
    helper = _ns(
        bp=_ns(name="bp"),
        analyzed_target_is_library=False,
        is_from_root_origin=_is_from_root_origin,
        site_stack=[],
        type_graph=RecordGraph.from_datatypes(()),
        fail_loudly=False,
        unavailable_libraries=set(),
        opaque_builtin_types={"opaque"},
        root_env={},
        any_var_index={},
        warn=_warn,
        _warn_ambiguous_record=_warn_ambiguous_record,
        effect_flow_tracker=tracker,
    )

    assert _mixin._effect_key_for_variable(helper, variable, ["Root"]) == ("effect", "Demo")
    assert _mixin._resolve_effect_key(helper, "Demo", context) == ("resolved", "Demo")
    assert _mixin._mapping_source_effect_key(helper, _ns(target="Demo"), parent_env={}, parent_context=None) == (
        "mapping",
    )
    assert _mixin._resolve_local_effect_key(helper, "Demo", context) == ("local", "Demo")
    assert _mixin._resolve_mapped_effect_source_key(helper, "Demo", context) == ("mapped", "Demo")

    _mixin._record_effect_flow(helper, ("source",), ("target",))
    assert flows == [(("source",), ("target",))]

    assert _mixin._collect_function_input_effect_keys(helper, "Fn", [1, 2], context) == {("arity", 2)}
    assert _mixin._collect_expression_effect_sources(helper, object(), context) == {("expr",)}
    assert _mixin._collect_effect_sink_keys(helper) == {("sink",)}

    assert (
        _mixin._strict_datatype_at_field_prefix(
            helper,
            ScalarDatatype.INTEGER,
            "",
            fn_name="Fn",
            syntactic_ref="Ref",
            resolved_var_name="Demo",
            use_path=["Root"],
        )
        == ScalarDatatype.INTEGER
    )
    assert _mixin._iter_leaf_field_paths_strict(
        helper,
        ScalarDatatype.INTEGER,
        fn_name="Fn",
        syntactic_ref="Ref",
        resolved_var_name="Demo",
    ) == [()]
    assert _mixin._extract_field_path(helper, VarRef(name="Demo.Field")) == (identifier_key("Demo"), "Field")

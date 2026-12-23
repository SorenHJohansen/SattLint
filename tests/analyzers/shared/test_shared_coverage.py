# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

"""Behavior coverage for analyzer-shared helpers."""

from __future__ import annotations

from sattline_parser.models.ast_model import (
    BasePicture,
    CodeComment,
    Equation,
    FrameModule,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    Sequence,
    SFCCodeBlocks,
    SFCStep,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import Assignment, VarRef

from sattlint.analyzers.framework import Issue
from sattlint.analyzers.shared import _validators as validators_module
from sattlint.analyzers.shared._array_builtins import get_dynamic_array_builtin_spec
from sattlint.analyzers.shared._walk_utils import walk_nested_modules_with_state
from sattlint.analyzers.shared.instance_paths import (
    _replace_typedef_tokens,
    _rewrite_typedef_path,
    _rewrite_typedef_record,
    _typedef_replacement,
    collect_instance_paths,
    scoped_analysis_basepicture,
    typedefs_to_walk_from_root,
)
from sattlint.analyzers.shared.statement_sites import iter_statement_sites
from sattlint.analyzers.shared.variable_utils import external_mapping_usage
from sattlint.config.string_capacities import STANDARD_STRING_CAPACITIES
from sattlint.parser_api import DataType, RecordGraph
from sattlint.utils.casefolding import identifier_key
from tests.helpers.parser_project_graph import project_graph_from_pictures


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _instance(name: str, moduletype_name: str) -> ModuleTypeInstance:
    return ModuleTypeInstance(header=_header(name), moduletype_name=moduletype_name, parametermappings=[])


def _typedef(
    name: str,
    *,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
    origin_file: str = "Root.s",
    origin_lib: str = "RootLib",
) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[],
        localvariables=[],
        submodules=submodules or [],
        moduledef=None,
        modulecode=None,
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


# ---------------------------------------------------------------------------
# Instance paths
# ---------------------------------------------------------------------------


def test_instance_walk_skips_an_instance_without_a_moduletype_name() -> None:
    bp = BasePicture(header=_header("Root"), submodules=[_instance("Anonymous", "")])

    assert collect_instance_paths(bp) == {}


def test_instance_paths_include_every_picture_in_the_graph() -> None:
    inner = _typedef("Inner", submodules=[_instance("InstC", "TypeC")])
    other = BasePicture(
        header=_header("Other"),
        moduletype_defs=[inner],
        submodules=[_instance("InstB", "TypeB")],
    )
    root = BasePicture(header=_header("Root"), submodules=[_instance("InstA", "TypeA")])
    graph = project_graph_from_pictures({"Root": root, "Other": other})

    paths = collect_instance_paths(root, graph)

    assert paths[identifier_key("TypeA")] == [["Root", "InstA"]]
    assert paths[identifier_key("TypeB")] == [["Other", "InstB"]]
    assert paths[identifier_key("TypeC")] == [["Other", "TypeDef:Inner", "InstC"]]


def test_typedef_walk_ignores_instances_of_types_outside_the_candidate_set() -> None:
    worker = _typedef("Worker")
    bp = BasePicture(header=_header("Root"), submodules=[_instance("OtherInst", "OutsideType")])

    assert typedefs_to_walk_from_root(bp, [worker]) == [worker]


def test_scoped_analysis_descends_through_a_plain_child_module() -> None:
    dependency = _typedef("Dep", origin_file="Dep.s", origin_lib="DepLib")
    local = _typedef("Local")
    child = SingleModule(
        header=_header("Child"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[_instance("DepInst", "Dep")],
        modulecode=None,
        parametermappings=[],
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        moduletype_defs=[local, dependency],
        submodules=[child],
    )

    scoped = scoped_analysis_basepicture(bp)

    assert {moduletype.name for moduletype in scoped.moduletype_defs} == {"Local", "Dep"}


def test_typedef_record_with_empty_message_still_rewrites_its_data() -> None:
    record = Issue(
        kind="shared.test",
        message="",
        module_path=["Root", "TypeDef:A"],
        data={"path": "TypeDef:A"},
    )
    index = {identifier_key("A"): [["Root", "InstA"]]}

    rewritten = _rewrite_typedef_record(record, ["Root", "TypeDef:A"], index)

    assert rewritten.module_path == ["Root", "InstA"]
    assert rewritten.message == ""
    assert rewritten.data == {"path": "InstA"}


def test_typedef_path_rewrite_stops_after_a_bounded_number_of_passes() -> None:
    cyclic = {
        identifier_key("A"): [["Root", "TypeDef:B"]],
        identifier_key("B"): [["Root", "TypeDef:A"]],
    }

    assert _rewrite_typedef_path(["TypeDef:A"], cyclic) == ["TypeDef:A"]
    assert _rewrite_typedef_path(["TypeDef:A"], {identifier_key("A"): [["Root", "InstA"]]}) == ["InstA"]


def test_typedef_token_replacement_handles_tuples_and_mappings() -> None:
    index = {identifier_key("A"): [["Root", "InstA"]]}

    assert _replace_typedef_tokens(("TypeDef:A", 3), index) == ("InstA", 3)
    assert _replace_typedef_tokens({"path": "TypeDef:A"}, index) == {"path": "InstA"}


def test_typedef_token_replacement_is_bounded_for_a_cyclic_index() -> None:
    cyclic = {
        identifier_key("A"): [["Root", "TypeDef:B"]],
        identifier_key("B"): [["Root", "TypeDef:A"]],
    }

    assert _replace_typedef_tokens("TypeDef:A", cyclic) == "TypeDef:A"


def test_typedef_replacement_falls_back_to_the_definition_name() -> None:
    assert _typedef_replacement("Missing", {}) == "TypeDef:Missing"
    assert _typedef_replacement("A", {identifier_key("A"): [["Root"]]}) == "TypeDef:A"
    assert _typedef_replacement("A", {identifier_key("A"): [["Root", "InstA"]]}) == "InstA"


# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------


def test_non_string_literal_does_not_narrow_a_string_mapping() -> None:
    validator = validators_module.StringMappingValidator(STANDARD_STRING_CAPACITIES)
    target = Variable(name="Target", datatype=ScalarDatatype.STRING)

    assert validator.check_string_literal_mapping(target, 5, ["Root"]) == []

    long_literal = "x" * (STANDARD_STRING_CAPACITIES.string + 1)
    issues = validator.check_string_literal_mapping(target, long_literal, ["Root"])

    assert [issue.role for issue in issues] == ["parameter mapping type mismatch"]


def test_ambiguous_record_field_resolution_is_treated_as_unknown() -> None:
    graph = RecordGraph.from_datatypes(
        [
            DataType(
                name="Shared",
                description=None,
                datecode=None,
                origin_file="LibA.s",
                origin_lib="LibA",
                var_list=[Variable(name="Field", datatype=ScalarDatatype.INTEGER)],
            ),
            DataType(
                name="Shared",
                description=None,
                datecode=None,
                origin_file="LibB.s",
                origin_lib="LibB",
                var_list=[Variable(name="Field", datatype=ScalarDatatype.INTEGER)],
            ),
        ]
    )
    validator = validators_module.ContractMappingValidator(graph)
    variable = Variable(name="Value", datatype="Shared")

    assert validator._resolve_variable_field_datatype(variable, ("Field",)) is None
    assert validator._resolve_target_datatype("Value.Field", variable) == (None, "Field")


# ---------------------------------------------------------------------------
# Module walk, statement sites, and small shared predicates
# ---------------------------------------------------------------------------


def test_nested_module_walk_skips_instances_without_a_visitor() -> None:
    visited: list[str] = []
    child = SingleModule(
        header=_header("Child"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )

    walk_nested_modules_with_state(
        [child, _instance("DepInst", "Dep")],
        parent_path=["Root"],
        state=0,
        build_single_state=lambda _module, _path, state: state,
        visit_single=lambda module, _path, _state: visited.append(module.header.name),
    )

    assert visited == ["Child"]


def test_comment_sequence_node_is_skipped_by_statement_sites() -> None:
    step = SFCStep(
        kind="step",
        name="Work",
        code=SFCCodeBlocks(active=[Assignment(target=VarRef(name="Value"), value=1)]),
    )
    modulecode = ModuleCode(
        sequences=[
            Sequence(
                name="Seq",
                type="sequence",
                position=(0.0, 0.0),
                size=(1.0, 1.0),
                code=[CodeComment(text="(* note *)"), step],
            )
        ],
        equationblocks=[Equation(name="Main", position=(0.0, 0.0), size=(1.0, 1.0), code=[])],
    )

    sites = list(iter_statement_sites(modulecode))

    assert [site.site for site in sites] == ["sequence 'Seq' step 'Work' ACTIVE"]


def test_mms_read_write_targets_that_are_not_the_output_use_the_read_rules() -> None:
    assert external_mapping_usage("MMSReadWrite", "LocalVariable") == (False, True)
    assert external_mapping_usage("MMSReadWrite", "OutputVariable") == (False, True)
    assert external_mapping_usage("MMSReadWrite", "UnknownTarget") is None


def test_missing_function_name_has_no_array_builtin_spec() -> None:
    assert get_dynamic_array_builtin_spec(None) is None
    assert get_dynamic_array_builtin_spec("") is None

    spec = get_dynamic_array_builtin_spec("CreateArray")

    assert spec is not None
    assert spec.array_index == 0

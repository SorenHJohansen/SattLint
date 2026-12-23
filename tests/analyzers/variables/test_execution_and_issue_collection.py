# pyright: reportPrivateUsage=false
from types import SimpleNamespace
from typing import Any

import pytest
from sattline_parser import parse_source_text
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    DataType,
    Equation,
    FrameModule,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import NotOp

from sattlint.analyzers.variables import (
    IssueKind,
    VariablesAnalyzer,
)
from sattlint.analyzers.variables import (
    _variable_issue_collection as variable_issue_collection_module,
)
from sattlint.analyzers.variables import (
    _variables_execution as variables_execution_module,
)
from sattlint.analyzers.variables._variables_contracts import TypedefUsageKey
from sattlint.parser_api import RecordGraph
from sattlint.reporting.variables_report import (
    FieldPathVariableIssue,
    UnusedDatatypeFieldIssue,
    UnusedDatatypeIssue,
    VariableIssue,
    VariableTargetIssue,
)
from sattlint.resolution import ContextBuilder, ScopeContext
from sattlint.utils.casefolding import identifier_key
from tests.helpers.variable_test_support import (
    UsageStub as _UsageStub,
)
from tests.helpers.variable_test_support import (
    access_event as _access_event,
)
from tests.helpers.variable_test_support import (
    hdr as _hdr,
)
from tests.helpers.variable_test_support import (
    ns as _ns,
)
from tests.helpers.variable_test_support import (
    varref as _varref,
)


def _ignore_call(*args: object, **kwargs: object) -> None:
    """Accept and discard an analyzer callback."""


def _false_flag(*args: object, **kwargs: object) -> bool:
    return False


def _true_flag(*args: object, **kwargs: object) -> bool:
    return True


def _root_context(*variables: Variable, header: str = "Root") -> ScopeContext:
    base_picture = BasePicture(
        header=_hdr(header),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=list(variables),
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    return ContextBuilder(base_picture).build_for_basepicture()


def _typedef_analysis_helper(
    *,
    usage_by_id: dict[int, _UsageStub],
    captured_display_paths: list[list[str]],
    checked_targets: list[tuple[Variable | None, tuple[str, ...], tuple[str, ...]]],
    collision_issues: list[VariableIssue],
) -> Any:
    """Analyzer stand-in for the typedef scope and collision paths."""

    def _record_collision(issue: VariableIssue) -> None:
        collision_issues.append(issue)

    def _usage_for(variable: Variable) -> _UsageStub:
        return usage_by_id[id(variable)]

    def _record_walk(moduledef: object, context: ScopeContext, path: list[str]) -> None:
        captured_display_paths.append(list(context.display_module_path))

    def _record_param_mapping(
        mapping: object,
        target_var: Variable | None,
        env: dict[str, Variable],
        context: ScopeContext,
        path: list[str],
    ) -> None:
        checked_targets.append((target_var, tuple(sorted(env)), tuple(path)))

    return SimpleNamespace(
        _analyzing_typedefs={TypedefUsageKey("", identifier_key("ChildType"))},
        _typedef_parameter_usage_state={},
        _contexts_by_module_path={},
        _append_issue=_record_collision,
        _get_usage=_usage_for,
        used_params_by_typedef={},
        param_reads_by_typedef={},
        param_ui_reads_by_typedef={},
        param_non_ui_reads_by_typedef={},
        param_writes_by_typedef={},
        _walk_moduledef=_record_walk,
        _walk_module_code=_ignore_call,
        _walk_submodules=_ignore_call,
        _walk_typedef_groupconn=_ignore_call,
        _check_param_mapping=_record_param_mapping,
    )


def _single_module_helper(usage_by_id: dict[int, _UsageStub]) -> Any:
    """Analyzer stand-in for the single-module context helpers."""

    def _usage_for(variable: Variable) -> _UsageStub:
        return usage_by_id[id(variable)]

    return SimpleNamespace(
        _walk_moduledef=_ignore_call,
        _walk_module_code=_ignore_call,
        _walk_submodules=_ignore_call,
        _get_usage=_usage_for,
        _analyzing_typedefs={TypedefUsageKey("", identifier_key("ChildType"))},
    )


def test_walk_tail_not_expression_marks_operand_variable_reads() -> None:
    parameter = Variable(name="EnableVar", datatype=ScalarDatatype.BOOLEAN)
    graph = SingleModule(
        header=_hdr("Graph"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[parameter],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )
    bp = BasePicture(
        header=_hdr("BasePicture"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[graph],
        modulecode=None,
        moduledef=None,
    )
    analyzer = VariablesAnalyzer(bp)
    builder = ContextBuilder(bp)
    context = builder.build_for_single(
        graph,
        builder.build_for_basepicture(),
        ["BasePicture", "Graph"],
        ["BasePicture<BP>", "Graph<GO>"],
    )

    analyzer._walk_tail(NotOp(operand=_varref("EnableVar")), context, context.module_path, is_ui_read=True)

    assert analyzer._get_usage(parameter).read is True
    assert analyzer._get_usage(parameter).ui_read is True


#: Smallest source that puts a quoted symbol in the root invoke tail.
_QUOTED_INVOKE_TAIL_SOURCE = """
"SyntaxVersion"
"OriginalFileDate"
"ProgramDate"
BasePicture Invocation ( 0.0 : InVar_ LitString "EnableVar" , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    EnableVar: boolean := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""


def test_parsed_quoted_invoke_tail_does_not_mark_a_read() -> None:
    bp = parse_source_text(_QUOTED_INVOKE_TAIL_SOURCE)
    analyzer = VariablesAnalyzer(bp, fail_loudly=False)

    analyzer.run()

    enable_var = next(variable for variable in bp.localvariables if variable.name == "EnableVar")
    usage = analyzer.get_usage(enable_var)
    assert analyzer.usage_tracker.access_graph.by_path_key == {}
    assert usage.read is False
    assert usage.written is False


def test_walk_tail_accepts_a_bare_string_tail() -> None:
    """A bare string tail is defensive: the parser's tail union has no plain ``str``.

    Parser-produced string-literal tails arrive as ``LitStringTail`` and are
    exercised by the parsed fixture above. No source can produce a bare ``str``
    tail, so the direct call keeps that acceptance branch pinned.
    """
    parameter = Variable(name="EnableVar", datatype=ScalarDatatype.BOOLEAN)
    bp = BasePicture(
        header=_hdr("BasePicture"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[parameter],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    analyzer = VariablesAnalyzer(bp)
    context = ContextBuilder(bp).build_for_basepicture()

    analyzer._walk_tail("On", context, context.module_path)
    analyzer._walk_output_tail("On", context, context.module_path)

    assert analyzer.usage_tracker.access_graph.by_path_key == {}
    assert analyzer._get_usage(parameter).read is False
    assert analyzer._get_usage(parameter).written is False


def test_variables_execution_run_logs_start_and_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_messages: list[tuple[object, ...]] = []

    def _record_log(*args: object) -> None:
        log_messages.append(args)

    monkeypatch.setattr(
        variables_execution_module,
        "log",
        SimpleNamespace(debug=_record_log),
    )

    runner = _ns(
        _issues=[],
        context_builder=SimpleNamespace(issues=None),
        graphics_attachments=SimpleNamespace(
            bindings=(),
            composite_occurrences=(),
            composite_records=(),
            picture_display_occurrences=(),
        ),
        _limit_to_module_path=None,
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=[],
            submodules=[],
            modulecode=None,
            moduledef=None,
        ),
        debug=True,
        _analysis_warnings=[],
        _selected_issue_kinds=None,
        _alias_links=[],
        _trace=_ignore_call,
        _analyze_root_scope=_ignore_call,
        _apply_alias_back_propagation=_ignore_call,
        _propagate_status_bindings=_ignore_call,
        _run_post_traversal_analyses=_ignore_call,
        _collect_basepicture_issues=_ignore_call,
        _collect_typedef_issues=_ignore_call,
        _analyze_library_dependency_typedef_usage=_ignore_call,
        _add_global_scope_minimization_issues=_ignore_call,
        _add_hidden_global_coupling_issues=_ignore_call,
        _add_high_fan_in_out_issues=_ignore_call,
        _add_unused_datatype_field_issues=_ignore_call,
    )

    assert variables_execution_module.run(runner) == []
    assert runner.context_builder.issues == []
    assert any(
        args[0] == "Variables analysis start: %s locals=%d submodules=%d typedefs=%d selected=%s"
        for args in log_messages
    )
    assert any(args[0] == "Variables analysis complete. Issues=%d" for args in log_messages)


def test_variables_execution_typedef_analysis_skips_recursive_typedefs() -> None:
    colliding_param = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    input_param = Variable(name="Input", datatype=ScalarDatatype.INTEGER)
    colliding_local = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    usage_by_id = {
        id(colliding_param): _UsageStub(),
        id(input_param): _UsageStub(read=True),
        id(colliding_local): _UsageStub(),
    }
    moduletype = ModuleTypeDef(
        name="ChildType",
        moduleparameters=[colliding_param, input_param],
        localvariables=[colliding_local],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    captured_display_paths: list[list[str]] = []
    checked_targets: list[tuple[Variable | None, tuple[str, ...], tuple[str, ...]]] = []
    collision_issues: list[VariableIssue] = []
    helper = _typedef_analysis_helper(
        usage_by_id=usage_by_id,
        captured_display_paths=captured_display_paths,
        checked_targets=checked_targets,
        collision_issues=collision_issues,
    )
    helper.context_builder = ContextBuilder(
        BasePicture(
            header=_hdr("Root"),
            datatype_defs=[],
            moduletype_defs=[moduletype],
            localvariables=[],
            submodules=[],
            modulecode=None,
            moduledef=None,
        )
    )

    variables_execution_module._analyze_typedef(helper, moduletype, ["Root", "TypeDef:ChildType", "Nested"])
    assert collision_issues == []
    assert captured_display_paths == []

    helper._analyzing_typedefs = set()
    variables_execution_module._analyze_typedef(helper, moduletype, ["Root", "TypeDef:ChildType", "Nested"])
    assert collision_issues == []
    assert captured_display_paths[0] == ["Root<BP>", "TypeDef:ChildType<TD>"]
    assert helper.used_params_by_typedef[TypedefUsageKey("", identifier_key("ChildType"))] == {identifier_key("Input")}
    assert helper.param_reads_by_typedef[TypedefUsageKey("", identifier_key("ChildType"))] == {identifier_key("Input")}
    assert helper.param_ui_reads_by_typedef[TypedefUsageKey("", identifier_key("ChildType"))] == set()
    assert helper.param_non_ui_reads_by_typedef[TypedefUsageKey("", identifier_key("ChildType"))] == {
        identifier_key("Input")
    }
    assert helper.param_writes_by_typedef[TypedefUsageKey("", identifier_key("ChildType"))] == set()
    # A module type definition has no mapping list in the grammar, so no
    # parameter mapping is checked on the typedef itself.
    assert checked_targets == []


def test_variables_execution_external_typenames_and_single_module_contexts() -> None:
    assert variables_execution_module._is_external_typename(
        _ns(typedef_index={identifier_key("KnownType"): object()}),
        "UnknownType",
    )
    assert not variables_execution_module._is_external_typename(
        _ns(typedef_index={identifier_key("KnownType"): object()}),
        "KnownType",
    )

    colliding_param = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    input_param = Variable(name="Input", datatype=ScalarDatatype.INTEGER)
    colliding_local = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    read_param = Variable(name="ReadParam", datatype=ScalarDatatype.INTEGER)
    write_param = Variable(name="WriteParam", datatype=ScalarDatatype.INTEGER)
    usage_by_id = {
        id(colliding_param): _UsageStub(),
        id(input_param): _UsageStub(read=True),
        id(colliding_local): _UsageStub(),
        id(read_param): _UsageStub(read=True),
        id(write_param): _UsageStub(written=True),
    }
    moduletype = ModuleTypeDef(
        name="ChildType",
        moduleparameters=[colliding_param, input_param],
        localvariables=[colliding_local],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    module = SingleModule(
        header=_hdr("Worker"),
        moduledef=None,
        moduleparameters=[read_param, write_param],
        localvariables=[],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )
    context = _root_context()
    simple_helper = _single_module_helper(usage_by_id)
    used_reads, used_ui_reads, used_non_ui_reads, used_writes = (
        variables_execution_module._analyze_single_module_with_context(
            simple_helper,
            module,
            context,
            ["Root", "Worker"],
        )
    )
    assert used_reads == {identifier_key("ReadParam")}
    assert used_ui_reads == set()
    assert used_non_ui_reads == {identifier_key("ReadParam")}
    assert used_writes == {identifier_key("WriteParam")}

    variables_execution_module._analyze_typedef_with_context(
        simple_helper,
        moduletype,
        context,
        ["Root", "TypeDef:ChildType"],
    )


def test_variables_execution_apply_alias_back_propagation_covers_prefixed_and_direct_marks():
    parent = Variable(name="Parent", datatype="Payload")
    child = Variable(name="Child", datatype="Payload")
    root_parent = Variable(name="RootParent", datatype=ScalarDatatype.INTEGER)
    root_child = Variable(name="RootChild", datatype=ScalarDatatype.INTEGER)

    parent_usage = _UsageStub()
    child_usage = _UsageStub(
        field_reads={"Leaf": [("reader", 1)], "": [("reader-empty", 3)]},
        field_writes={"": [("writer", 2)], "LeafWrite": [("writer-leaf", 4)]},
        usage_locations=[(("step", 1), "read"), (("step", 2), "write")],
    )
    root_parent_usage = _UsageStub()
    root_child_usage = _UsageStub(
        field_reads={"DirectLeaf": [("root-reader", 5)]},
        field_writes={"DirectWrite": [("root-writer", 6)]},
        usage_locations=[(("root", 1), "read"), (("root", 2), "write")],
    )
    usage_by_id = {
        id(parent): parent_usage,
        id(child): child_usage,
        id(root_parent): root_parent_usage,
        id(root_child): root_child_usage,
    }

    def _alias_usage(variable: Variable) -> _UsageStub:
        return usage_by_id[id(variable)]

    helper = _ns(
        _alias_links=[(parent, child, "Alias"), (root_parent, root_child, "")],
        _get_usage=_alias_usage,
    )

    variables_execution_module._apply_alias_back_propagation(helper)

    assert parent_usage.field_reads["Alias.Leaf"] == [("reader", 1)]
    assert parent_usage.field_reads["Alias"] == [("reader-empty", 3), ("step", 1)]
    assert parent_usage.field_writes["Alias"] == [("writer", 2), ("step", 2)]
    assert parent_usage.field_writes["Alias.LeafWrite"] == [("writer-leaf", 4)]
    assert root_parent_usage.field_reads["DirectLeaf"] == [("root-reader", 5)]
    assert root_parent_usage.field_writes["DirectWrite"] == [("root-writer", 6)]
    assert root_parent_usage.usage_locations == [(("root", 1), "read"), (("root", 2), "write")]


def test_program_target_dependency_mapping_marks_external_field_reads() -> None:
    drain_dv = Variable(name="DrainDV", datatype="Z251DrainDvType")
    dependency_typedef = ModuleTypeDef(
        name="Valve2PortPB",
        moduleparameters=[Variable(name="signal", datatype="Z251DrainDvType")],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="ReadSignal",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[_varref("signal.V991")],  # pyright: ignore[reportArgumentType]
                )
            ],
            sequences=[],
        ),
        origin_file="Valve2PortPB.s",
        origin_lib="SupportLib",
    )
    root_typedef = ModuleTypeDef(
        name="Unit251ZType",
        moduleparameters=[],
        localvariables=[drain_dv],
        submodules=[
            ModuleTypeInstance(
                header=ModuleHeader(name="Valve", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduletype_name="Valve2PortPB",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("signal"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("DrainDV.V991"),
                        source_literal=None,
                    )
                ],
            )
        ],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="WriteDrain",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("DrainDV.V991"), value=1)],
                )
            ],
            sequences=[],
        ),
        origin_file="Root.s",
        origin_lib="ProjectLib",
    )
    bp = BasePicture(
        header=_hdr("BasePicture"),
        datatype_defs=[],
        moduletype_defs=[root_typedef, dependency_typedef],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
        origin_lib="ProjectLib",
    )

    analyzer = VariablesAnalyzer(bp, analyzed_target_is_library=False)
    issues = analyzer.run()
    usage = analyzer._get_usage(drain_dv)

    assert usage.read is True
    assert usage.written is True
    assert usage.field_reads["V991"] == [["BasePicture", "TypeDef:Unit251ZType"]]
    assert not any(issue.kind is IssueKind.NEVER_READ and issue.variable is drain_dv for issue in issues)


def test_variable_issue_collection_datatype_field_helper_covers_remaining_branches():
    external_datatype = DataType(name="ExternalPayload", description=None, datecode=None, var_list=[])
    external_datatype.origin_file = "external.s"
    empty_datatype = DataType(name="EmptyPayload", description=None, datecode=None, var_list=[])
    library_datatype = DataType(
        name="LibraryPayload",
        description=None,
        datecode=None,
        var_list=[Variable(name="FieldA", datatype=ScalarDatatype.INTEGER)],
    )
    no_access_datatype = DataType(
        name="PayloadNoAccess",
        description=None,
        datecode=None,
        var_list=[Variable(name="FieldA", datatype=ScalarDatatype.INTEGER)],
    )
    partial_datatype = DataType(
        name="PayloadPartial",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="Used", datatype=ScalarDatatype.INTEGER),
            Variable(name="Unused", datatype=ScalarDatatype.INTEGER),
        ],
    )
    library_var = Variable(name="LibraryVar", datatype="LibraryPayload")
    no_access_var = Variable(name="NoAccessVar", datatype="PayloadNoAccess")
    partial_var = Variable(name="PartialVar", datatype="PayloadPartial")
    missing_var = Variable(name="MissingVar", datatype="MissingPayload")
    primitive_var = Variable(name="PrimitiveVar", datatype=ScalarDatatype.INTEGER)
    usage_by_id = {
        id(library_var): _UsageStub(),
        id(no_access_var): _UsageStub(),
        id(partial_var): _UsageStub(field_reads={"Used": [("reader", 1)]}),
        id(missing_var): _UsageStub(),
        id(primitive_var): _UsageStub(),
    }
    issues: list[VariableIssue] = []

    def _record_issue(issue: VariableIssue) -> None:
        issues.append(issue)

    def _issue_usage(variable: Variable) -> _UsageStub:
        return usage_by_id[id(variable)]

    def _not_external(origin: str, origin_lib: str | None = None) -> bool:
        return origin != "external.s"

    helper = _ns(
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[external_datatype, empty_datatype, library_datatype, no_access_datatype, partial_datatype],
            moduletype_defs=[
                ModuleTypeDef(
                    name="Carrier",
                    moduleparameters=[library_var],
                    localvariables=[],
                    submodules=[],
                    modulecode=None,
                    moduledef=None,
                )
            ],
            localvariables=[primitive_var, missing_var, no_access_var, partial_var],
            submodules=[],
            modulecode=None,
            moduledef=None,
        ),
        analyzed_target_is_library=True,
        append_issue=_record_issue,
        get_usage=_issue_usage,
        is_from_root_origin=_not_external,
        limit_to_module_path=None,
        _selected_issue_kinds=None,
        _is_from_root_origin=_not_external,
        record_graph=RecordGraph.from_datatypes(
            [
                external_datatype,
                empty_datatype,
                library_datatype,
                no_access_datatype,
                partial_datatype,
            ]
        ),
        _warn_ambiguous_record=_ignore_call,
        _analyzed_target_is_library=True,
        _get_usage=_issue_usage,
        _append_issue=_record_issue,
        contexts_by_module_path={},
    )

    variable_issue_collection_module._add_unused_datatype_field_issues(helper)

    by_kind = {issue.kind: issue for issue in issues}
    assert set(by_kind) == {IssueKind.UNUSED_DATATYPE, IssueKind.UNUSED_DATATYPE_FIELD}
    record_issue = by_kind[IssueKind.UNUSED_DATATYPE]
    assert isinstance(record_issue, UnusedDatatypeIssue)
    assert record_issue.datatype_name == "PayloadNoAccess"
    field_issue = by_kind[IssueKind.UNUSED_DATATYPE_FIELD]
    assert isinstance(field_issue, UnusedDatatypeFieldIssue)
    assert field_issue.datatype_name == "PayloadPartial"
    assert field_issue.field_path == "Unused"


def test_field_usage_asymmetry_detects_sibling_miswire_and_treats_whole_record_read_directionally() -> None:
    payload = Variable(name="OutletConfig", datatype="Payload")
    usage = _UsageStub(
        field_reads={"OutletProd_Def.Std": [["Root", "Reader"]]},
        field_writes={"OutletProd_X_Def.Std": [["Root", "Writer"]]},
    )
    issues: list[VariableIssue] = []

    def _record_issue(issue: VariableIssue) -> None:
        issues.append(issue)

    def _asymmetry_usage(variable: Variable) -> _UsageStub:
        return usage

    def _root_origin(origin: str, origin_lib: str | None = None) -> bool:
        return True

    record_graph = RecordGraph.from_datatypes(
        [
            DataType(
                name="Payload",
                description=None,
                datecode=None,
                var_list=[
                    Variable(name="OutletProd_Def", datatype="OutletProdDefPayload"),
                    Variable(name="OutletProd_X_Def", datatype="OutletProdXDefPayload"),
                ],
            ),
            DataType(
                name="OutletProdDefPayload",
                description=None,
                datecode=None,
                var_list=[Variable(name="Std", datatype=ScalarDatatype.INTEGER)],
            ),
            DataType(
                name="OutletProdXDefPayload",
                description=None,
                datecode=None,
                var_list=[Variable(name="Std", datatype=ScalarDatatype.INTEGER)],
            ),
        ]
    )

    helper = _ns(
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=[payload],
            submodules=[],
            modulecode=None,
            moduledef=None,
        ),
        _selected_issue_kinds=None,
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
        append_issue=_record_issue,
        get_usage=_asymmetry_usage,
        is_from_root_origin=_root_origin,
        limit_to_module_path=None,
        record_graph=record_graph,
        _warn_ambiguous_record=_ignore_call,
        contexts_by_module_path={},
    )

    variable_issue_collection_module._add_field_usage_asymmetry_issues(helper)

    assert {
        (issue.kind, issue.variable.name, issue.field_path)
        for issue in issues
        if isinstance(issue, FieldPathVariableIssue)
    } == {
        (IssueKind.FIELD_READ_ONLY, "OutletConfig", "OutletProd_Def.Std"),
        (IssueKind.FIELD_NEVER_READ, "OutletConfig", "OutletProd_X_Def.Std"),
    }

    usage_locations: list[tuple[object, str]] = [(["Root", "WholeAccess"], "read")]
    usage.usage_locations = usage_locations
    issues.clear()

    variable_issue_collection_module._add_field_usage_asymmetry_issues(helper)

    assert {
        (issue.kind, issue.variable.name, issue.field_path)
        for issue in issues
        if isinstance(issue, FieldPathVariableIssue)
    } == {
        (IssueKind.FIELD_READ_ONLY, "OutletConfig", "OutletProd_Def.Std"),
    }


@pytest.mark.parametrize("constant_level", ["none", "record", "parent", "leaf"])
def test_read_only_fields_exclude_constants_but_unused_fields_remain_reported(constant_level: str) -> None:
    inner = DataType(
        name="Inner",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN, const=constant_level == "leaf"),
            Variable(name="Unused", datatype=ScalarDatatype.BOOLEAN, const=True),
        ],
    )
    outer = DataType(
        name="Outer",
        description=None,
        datecode=None,
        var_list=[Variable(name="Child", datatype="Inner", const=constant_level == "parent")],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[inner, outer],
        localvariables=[
            Variable(name="Record", datatype="Outer", const=constant_level == "record"),
            Variable(name="Sink", datatype=ScalarDatatype.BOOLEAN),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("Sink"), value=_varref("Record.Child.Flag"))],
                )
            ]
        ),
    )
    analyzer = VariablesAnalyzer(
        bp, selected_issue_kinds=frozenset({IssueKind.FIELD_READ_ONLY, IssueKind.UNUSED_DATATYPE_FIELD})
    )

    analyzer.run()

    read_only = [issue for issue in analyzer.issues if issue.kind is IssueKind.FIELD_READ_ONLY]
    assert [issue.field_path for issue in read_only] == (["Child.Flag"] if constant_level == "none" else [])
    assert any(
        issue.kind is IssueKind.UNUSED_DATATYPE_FIELD and issue.field_path == "Child.Unused"
        for issue in analyzer.issues
    )


def test_variable_issue_collection_direct_global_helpers_cover_remaining_branches():
    shared = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    issues: list[VariableIssue] = []

    def _record_issue(issue: VariableIssue) -> None:
        issues.append(issue)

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
        append_issue=_record_issue,
        trace=_ignore_call,
        _analyzed_target_is_library=False,
        _trace=_ignore_call,
        _append_issue=_record_issue,
        _root_design_signal_ids=set(),
    )
    helper.access_graph = SimpleNamespace(
        events=[
            _access_event(("ROOT",), ["Root", "Short"], variable_issue_collection_module.AccessKind.READ),
            _access_event(("ROOT", "OTHER"), ["Root", "Other"], variable_issue_collection_module.AccessKind.READ),
            _access_event(("ROOT", "SHARED"), ["Root", "Writer"], variable_issue_collection_module.AccessKind.WRITE),
            _access_event(("ROOT", "SHARED"), ["Root", "Reader"], variable_issue_collection_module.AccessKind.READ),
        ]
    )

    variable_issue_collection_module._add_hidden_global_coupling_issues(helper)

    assert len(issues) == 1
    assert "Writer (write)" in (issues[0].role or "")
    assert "Reader (read)" in (issues[0].role or "")

    issues.clear()
    helper._root_design_signal_ids.clear()
    helper.access_graph = SimpleNamespace(
        events=[
            _access_event(
                ("ROOT", "SHARED", "field"), ["Root", "Writer"], variable_issue_collection_module.AccessKind.WRITE
            ),
            _access_event(
                ("ROOT", "SHARED", "otherfield"),
                ["Root", "Reader"],
                variable_issue_collection_module.AccessKind.READ,
            ),
        ]
    )
    variable_issue_collection_module._add_hidden_global_coupling_issues(helper)

    assert len(issues) == 1
    assert "Writer (write)" in (issues[0].role or "")
    assert "Reader (read)" in (issues[0].role or "")

    issues.clear()
    helper._root_design_signal_ids.clear()
    helper.access_graph = SimpleNamespace(
        events=[
            _access_event(("ROOT", "SHARED"), ["Root", "ReaderA"], variable_issue_collection_module.AccessKind.READ),
            _access_event(("ROOT", "SHARED"), ["Root", "ReaderB"], variable_issue_collection_module.AccessKind.READ),
        ]
    )
    variable_issue_collection_module._add_hidden_global_coupling_issues(helper)
    assert issues == []

    helper.access_graph = SimpleNamespace(
        events=[
            _access_event(("ROOT",), ["Root", "Short"], variable_issue_collection_module.AccessKind.READ),
            _access_event(("ROOT", "OTHER"), ["Root", "Other"], variable_issue_collection_module.AccessKind.READ),
            _access_event(("ROOT", "SHARED"), ["Root", "ReaderA"], variable_issue_collection_module.AccessKind.READ),
            _access_event(("ROOT", "SHARED"), ["Root", "ReaderB"], variable_issue_collection_module.AccessKind.READ),
            _access_event(("ROOT", "SHARED"), ["Root", "ReaderC"], variable_issue_collection_module.AccessKind.READ),
            _access_event(("ROOT", "SHARED"), ["Root", "WriterA"], variable_issue_collection_module.AccessKind.WRITE),
            _access_event(("ROOT", "SHARED"), ["Root", "WriterB"], variable_issue_collection_module.AccessKind.WRITE),
            _access_event(("ROOT", "SHARED"), ["Root", "WriterC"], variable_issue_collection_module.AccessKind.WRITE),
        ]
    )
    variable_issue_collection_module._add_high_fan_in_out_issues(helper)

    assert len(issues) == 1
    assert "high fan-in with 3 readers" in (issues[0].role or "")
    assert "high fan-out with 3 writers" in (issues[0].role or "")

    issues.clear()
    helper._root_design_signal_ids.clear()
    helper.access_graph = SimpleNamespace(
        events=[
            _access_event(("ROOT",), ["Root", "Short"], variable_issue_collection_module.AccessKind.READ),
            _access_event(("ROOT", "SHARED"), ["Root", "Worker"], variable_issue_collection_module.AccessKind.READ),
            _access_event(
                ("ROOT", "SHARED"), ["Root", "Worker", "Nested"], variable_issue_collection_module.AccessKind.WRITE
            ),
        ]
    )
    variable_issue_collection_module._add_global_scope_minimization_issues(helper)

    assert len(issues) == 1
    assert "module subtree Worker" in (issues[0].role or "")
    assert "Worker.Nested" in (issues[0].role or "")


def _mapped_root_variable_read_module(name: str) -> SingleModule:
    return SingleModule(
        header=_hdr(name),
        moduledef=None,
        moduleparameters=[Variable(name="Signal", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Copy", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("Copy"), value=_varref("Signal"))],
                )
            ]
        ),
        parametermappings=[
            ParameterMapping(
                target=_varref("Signal"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("Shared"),
                source_literal=None,
            )
        ],
    )


def test_variables_analyzer_records_root_variable_access_summary_phase_timing():
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[Variable(name="Shared", datatype=ScalarDatatype.INTEGER)],
        submodules=[_mapped_root_variable_read_module("Reader"), _mapped_root_variable_read_module("Writer")],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(
        bp,
        selected_issue_kinds=frozenset({IssueKind.HIDDEN_GLOBAL_COUPLING}),
    )
    analyzer.run()

    phases = [entry.phase for entry in analyzer.phase_timings]
    assert "root-variable-access-summary-build" in phases
    assert "final-issue-synthesis" in phases


def test_variables_analyzer_reuse_resets_access_state_for_limited_rerun():
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[Variable(name="Shared", datatype=ScalarDatatype.INTEGER)],
        submodules=[_mapped_root_variable_read_module("ReaderA"), _mapped_root_variable_read_module("ReaderB")],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(
        bp,
        selected_issue_kinds=frozenset({IssueKind.HIDDEN_GLOBAL_COUPLING}),
    )
    analyzer.run()

    first_paths = {event.use_module_path for event in analyzer.access_graph.events}
    assert first_paths == {("Root", "ReaderA"), ("Root", "ReaderB")}

    analyzer.run(limit_to_module_path=["Root", "ReaderA"])

    second_paths = {event.use_module_path for event in analyzer.access_graph.events}
    assert second_paths == {("Root", "ReaderA")}


def test_variable_issue_collection_collect_module_issue_helper_covers_remaining_branches():
    ui_param = Variable(name="UiParam", datatype=ScalarDatatype.INTEGER)
    effect_param = Variable(name="EffectParam", datatype=ScalarDatatype.INTEGER)
    ui_local = Variable(name="UiLocal", datatype=ScalarDatatype.INTEGER)
    read_only_local = Variable(name="ReadOnlyLocal", datatype=ScalarDatatype.INTEGER)
    usage_by_id = {
        id(ui_param): _UsageStub(is_display_only=True),
        id(effect_param): _UsageStub(read=True, written=True),
        id(ui_local): _UsageStub(is_display_only=True),
        id(read_only_local): _UsageStub(read=True, is_read_only=True),
    }
    issues: list[tuple[IssueKind, tuple[str, ...], str, str, str | None]] = []
    module = SingleModule(
        header=_hdr("Worker"),
        moduledef=None,
        moduleparameters=[ui_param, effect_param],
        localvariables=[ui_local, read_only_local],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )

    def _record_module_issue(issue: VariableIssue) -> None:
        issues.append(
            (
                issue.kind,
                tuple(issue.module_path),
                issue.variable.name if isinstance(issue, VariableTargetIssue) else "",
                issue.role or "",
                issue.field_path if isinstance(issue, FieldPathVariableIssue) else None,
            )
        )

    def _module_usage(variable: Variable) -> _UsageStub:
        return usage_by_id[id(variable)]

    helper = _ns(
        append_issue=_record_module_issue,
        _selected_issue_kinds=None,
        get_usage=_module_usage,
        has_output_effect=_false_flag,
        is_const_candidate=_true_flag,
        _get_usage=_module_usage,
        _has_output_effect=_false_flag,
        _is_const_candidate=_true_flag,
    )

    variable_issue_collection_module._collect_issues_from_module(helper, module, ["Root"])

    assert (
        IssueKind.WRITE_WITHOUT_EFFECT,
        ("Root", "Worker"),
        "EffectParam",
        "moduleparameter",
        None,
    ) not in issues
    assert (IssueKind.READ_ONLY_NON_CONST, ("Root", "Worker"), "UiLocal", "localvariable", None) in issues
    assert (
        IssueKind.READ_ONLY_NON_CONST,
        ("Root", "Worker"),
        "ReadOnlyLocal",
        "localvariable",
        None,
    ) in issues


def _nested_scope_state() -> SimpleNamespace:
    nested_param = Variable(name="NestedParam", datatype="OuterPayload")
    nested_local = Variable(name="NestedLocal", datatype=ScalarDatatype.INTEGER)
    child_local = Variable(name="ChildLocal", datatype=ScalarDatatype.INTEGER)
    whole_access_var = Variable(name="WholeAccess", datatype="WholePayload")
    missing_field_var = Variable(name="MissingField", datatype="MissingFieldPayload")
    detached_var = Variable(name="Detached", datatype="DetachedPayload")

    nested_state = {
        ("", identifier_key("InnerPayload")): variable_issue_collection_module._DatatypeDefinitionState(
            datatype_name="InnerPayload",
            module_path=("Root", "DataType:InnerPayload"),
            index=variable_issue_collection_module.LeafPathIndex.empty(),
            accessed_prefixes=set(),
        )
    }
    outer_payload = DataType(
        name="OuterPayload",
        description=None,
        datecode=None,
        var_list=[Variable(name="Inner", datatype="InnerPayload")],
    )
    missing_field_payload = DataType(name="MissingFieldPayload", description=None, datecode=None, var_list=[])
    detached_payload = DataType(
        name="DetachedPayload",
        description=None,
        datecode=None,
        var_list=[Variable(name="Inner", datatype="DetachedInner")],
    )
    inner_payload = DataType(
        name="InnerPayload",
        description=None,
        datecode=None,
        var_list=[Variable(name="Leaf", datatype=ScalarDatatype.INTEGER)],
    )
    detached_inner = DataType(name="DetachedInner", description=None, datecode=None, var_list=[])
    whole_payload = DataType(
        name="WholePayload",
        description=None,
        datecode=None,
        var_list=[Variable(name="Inner", datatype="InnerPayload")],
    )
    issues: list[VariableIssue] = []

    def _record_issue(issue: VariableIssue) -> None:
        issues.append(issue)

    def _root_origin(*args: object, **kwargs: object) -> bool:
        return True

    def _helper_usage(variable: Variable) -> _UsageStub:
        return {
            id(whole_access_var): _UsageStub(usage_locations=[("Root", "read")]),
        }.get(id(variable), _UsageStub())

    helper = _ns(
        bp=BasePicture(
            header=_hdr("Root"),
            datatype_defs=[whole_payload],
            moduletype_defs=[],
            localvariables=[],
            submodules=[
                SingleModule(
                    header=_hdr("Parent"),
                    moduledef=None,
                    moduleparameters=[nested_param],
                    localvariables=[nested_local],
                    submodules=[
                        SingleModule(
                            header=_hdr("Child"),
                            moduledef=None,
                            moduleparameters=[],
                            localvariables=[child_local],
                            submodules=[],
                            modulecode=None,
                            parametermappings=[],
                        )
                    ],
                    modulecode=None,
                    parametermappings=[],
                )
            ],
            modulecode=None,
            moduledef=None,
        ),
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
        limit_to_module_path=None,
        _selected_issue_kinds=None,
        contexts_by_module_path={},
        is_from_root_origin=_root_origin,
        record_graph=RecordGraph.from_datatypes(
            [
                outer_payload,
                missing_field_payload,
                detached_payload,
                inner_payload,
                detached_inner,
                whole_payload,
            ]
        ),
        _warn_ambiguous_record=_ignore_call,
        get_usage=_helper_usage,
        append_issue=_record_issue,
        trace=_ignore_call,
        site_str=lambda: "Root > Worker",
    )
    return SimpleNamespace(
        helper=helper,
        nested_state=nested_state,
        issues=issues,
        nested_param=nested_param,
        missing_field_var=missing_field_var,
        detached_var=detached_var,
        whole_access_var=whole_access_var,
    )


def test_variable_issue_collection_walks_nested_scope_variables() -> None:
    state = _nested_scope_state()

    collected = variable_issue_collection_module.iter_variables_for_datatype_field_analysis(state.helper)
    collected_names = [entry.variable.name for entry in collected]
    assert collected_names == ["NestedParam", "NestedLocal", "ChildLocal"]


def test_variable_issue_collection_records_nested_datatype_access() -> None:
    state = _nested_scope_state()
    primitive_var = Variable(name="Primitive", datatype=ScalarDatatype.INTEGER)

    variable_issue_collection_module._record_nested_datatype_access(
        state.helper, state.nested_state, state.nested_param, ""
    )
    variable_issue_collection_module._record_nested_datatype_access(
        state.helper, state.nested_state, primitive_var, "Inner"
    )
    variable_issue_collection_module._record_nested_datatype_access(
        state.helper, state.nested_state, state.missing_field_var, "Inner"
    )
    variable_issue_collection_module._record_nested_datatype_access(
        state.helper, state.nested_state, state.detached_var, "Inner"
    )
    variable_issue_collection_module._record_nested_datatype_access(
        state.helper, state.nested_state, state.nested_param, "Inner"
    )
    assert state.nested_state[("", identifier_key("InnerPayload"))].accessed_prefixes == set()
    assert state.nested_state[("", identifier_key("InnerPayload"))].has_whole_access is True

    state.helper.bp.localvariables = [state.whole_access_var]
    state.helper.bp.submodules = []
    variable_issue_collection_module._add_unused_datatype_field_issues(state.helper)
    assert state.issues == []


def test_variable_issue_helpers_without_a_record_graph_leave_usage_unattributed() -> None:
    graphless: Any = SimpleNamespace()
    variable = Variable(name="PayloadVariable", datatype="PayloadRecord")
    datatype_state: dict[Any, Any] = {}

    variable_issue_collection_module._record_nested_datatype_access(
        graphless,
        datatype_state,
        variable,
        "Inner",
    )

    assert datatype_state == {}
    assert variable_issue_collection_module._leaf_index(graphless, "PayloadRecord").leaf_keys == ()
    assert graphless.datatype_leaf_index_cache == {}
    assert variable_issue_collection_module._is_const_field(graphless, variable, "Inner") is False


def test_variable_issue_collection_global_scope_and_magic_number_gates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _nested_scope_state()
    summary_without_modules = variable_issue_collection_module._RootVariableAccessSummary()
    divergent_summary = variable_issue_collection_module._RootVariableAccessSummary(
        access_module_keys={("left", "branch"), ("right", "branch")},
        display_paths={
            ("left", "branch"): ("Left", "Branch"),
            ("right", "branch"): ("Right", "Branch"),
        },
    )
    shared = Variable(name="Shared", datatype=ScalarDatatype.INTEGER)
    state.helper.bp.localvariables = [shared]

    def _summaries(_self: object) -> dict[str, object]:
        return {"shared": summary_without_modules}

    monkeypatch.setattr(
        variable_issue_collection_module,
        "_build_root_variable_access_summaries",
        _summaries,
    )
    variable_issue_collection_module._add_global_scope_minimization_issues(state.helper)
    assert state.issues == []

    def _divergent_summaries(_self: object) -> dict[str, object]:
        return {"shared": divergent_summary}

    monkeypatch.setattr(
        variable_issue_collection_module,
        "_build_root_variable_access_summaries",
        _divergent_summaries,
    )
    variable_issue_collection_module._add_global_scope_minimization_issues(state.helper)
    assert state.issues == []

    variable_issue_collection_module._add_magic_number_issue(state.helper, ["Root", "Worker"], 0, None)
    variable_issue_collection_module._add_magic_number_issue(state.helper, ["Root", "Worker"], 7, None)
    variable_issue_collection_module._add_magic_number_issue(state.helper, ["Root", "Worker"], 42, None)

    assert len(state.issues) == 1
    assert state.issues[0].kind is IssueKind.MAGIC_NUMBER
    assert state.issues[0].literal_value == 42
    assert state.issues[0].site == "Root > Worker"


def test_repeated_moduletype_aliases_are_stored_once_without_changing_issues() -> None:
    shared = Variable(name="Shared", datatype=ScalarDatatype.REAL)
    param = Variable(name="Input", datatype=ScalarDatatype.REAL)
    local = Variable(name="Observed", datatype=ScalarDatatype.REAL)

    def _build_picture(instance_count: int) -> BasePicture:
        moduletype = ModuleTypeDef(
            name="WorkerType",
            moduleparameters=[param],
            localvariables=[local],
            submodules=[],
            moduledef=None,
            modulecode=ModuleCode(
                equationblocks=[
                    Equation(
                        name="Main",
                        position=(0.0, 0.0),
                        size=(1.0, 1.0),
                        code=[Assignment(target=_varref("Observed"), value=_varref("Input"))],
                    )
                ]
            ),
        )
        instances: list[SingleModule | FrameModule | ModuleTypeInstance] = [
            ModuleTypeInstance(
                header=_hdr(f"Worker{index}"),
                moduletype_name="WorkerType",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Input"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("Shared"),
                        source_literal=None,
                    )
                ],
            )
            for index in range(instance_count)
        ]
        return BasePicture(
            header=_hdr("Root"),
            datatype_defs=[],
            moduletype_defs=[moduletype],
            localvariables=[shared],
            submodules=instances,
            modulecode=None,
            moduledef=None,
        )

    def _issue_keys(analyzer: VariablesAnalyzer) -> set[tuple[str, tuple[str, ...], str, str]]:
        keys: set[tuple[str, tuple[str, ...], str, str]] = set()
        for issue in analyzer.issues:
            variable = getattr(issue, "variable", None)
            variable_name = str(getattr(variable, "name", "")) if variable is not None else ""
            keys.add(
                (
                    str(issue.kind.value),
                    tuple(str(segment) for segment in issue.module_path or ()),
                    variable_name,
                    str(getattr(issue, "field_path", "") or ""),
                )
            )
        return keys

    single = VariablesAnalyzer(_build_picture(1))
    single_issues = single.run()
    repeated = VariablesAnalyzer(_build_picture(2))
    repeated_issues = repeated.run()

    assert len(single.alias_links) == 1
    assert len(repeated.alias_links) == 1
    assert {key for key in _issue_keys(single) if key[1] == ("Root", "TypeDef:WorkerType")} == {
        key for key in _issue_keys(repeated) if key[1] == ("Root", "TypeDef:WorkerType")
    }
    assert single_issues and repeated_issues
    assert repeated.get_usage(shared).read is True

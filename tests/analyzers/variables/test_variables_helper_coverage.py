# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from sattline_parser.ast import VarRef
from sattline_parser.models.ast_model import (
    BasePicture,
    ScalarDatatype,
    SingleModule,
    Variable,
)

from sattlint.analyzers import variables as variables_module
from sattlint.analyzers.shared import variable_utils as variable_utils_module
from sattlint.analyzers.variables import IssueKind, VariablesAnalyzer
from sattlint.analyzers.variables import _variable_issue_collection as variable_issue_collection_module
from sattlint.analyzers.variables import _variables_access as variables_access_module
from sattlint.analyzers.variables import _variables_execution as variables_execution_module
from sattlint.analyzers.variables import _variables_mapping_refs as mapping_refs_module
from sattlint.analyzers.variables import _variables_output_bindings as variables_output_bindings_module
from sattlint.analyzers.variables._usage_tracker import UsageTracker
from sattlint.analyzers.variables._variables_analyzer_facade import VariablesAnalyzerFacadeMixin
from sattlint.analyzers.variables._variables_facade_properties import VariablesAnalyzerFacadePropertiesMixin
from sattlint.core.string_inference import contexts as string_contexts_module
from sattlint.reporting.variables_report import (
    FieldPathVariableIssue,
    UnusedDatatypeFieldIssue,
    UnusedIssue,
    VariableIssue,
    VariablesReport,
)
from sattlint.resolution import AccessKind, CanonicalPath, ContextBuilder, ScopeContext
from sattlint.utils.casefolding import identifier_key
from tests.helpers.variable_test_support import UsageStub as _UsageStub
from tests.helpers.variable_test_support import hdr as _hdr
from tests.helpers.variable_test_support import ns as _ns

variable_issue_collection_impl = variable_issue_collection_module
variables_access_impl = variables_access_module
variables_execution_impl = variables_execution_module
variables_output_bindings_impl = variables_output_bindings_module
VariablesAnalyzerType = VariablesAnalyzer


def _returns_false(*_args: object, **_kwargs: object) -> bool:
    return False


def test_variables_output_bindings_and_variables_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)

    assert (
        variables_output_bindings_impl._has_ignorable_output_binding(
            _ns(ignorable_output_variable_ids={id(source)}),
            source,
        )
        is True
    )
    assert (
        variables_output_bindings_impl._has_out_of_origin_consumer(
            _ns(out_of_origin_consumer_variable_ids={id(source)}),
            source,
        )
        is True
    )

    report = VariablesReport(
        basepicture_name="Root",
        issues=[UnusedIssue(module_path=["Root"], variable=source, role="unused")],
        visible_kinds=frozenset({IssueKind.UNUSED}),
        include_empty_sections=True,
    )
    assert variables_module.filter_variable_report(report, set()) is report
    filtered = variables_module.filter_variable_report(report, {IssueKind.IMPLICIT_LATCH})
    assert filtered.issues == []
    assert filtered.visible_kinds == frozenset({IssueKind.IMPLICIT_LATCH})

    warning_log: list[str] = []
    traces: list[tuple[str, dict[str, object]]] = []
    analyzer = VariablesAnalyzer.__new__(VariablesAnalyzer)
    analyzer._analysis_warnings = []
    analyzer.debug = True

    def _trace(action: str, **data: object) -> None:
        traces.append((action, data))

    analyzer._trace = _trace
    monkeypatch.setattr(variables_module.log, "warning", warning_log.append)
    analyzer._warn("demo warning")
    assert analyzer.analysis_warnings == ["demo warning"]
    assert warning_log == ["demo warning"]
    assert traces == [("warning", {"message": "demo warning"})]


def test_variables_analyzer_warn_trace_and_status_helpers_cover_remaining_branches() -> None:
    forwarded_warnings: list[str] = []
    trace_events: list[tuple[str, str, dict[str, object]]] = []
    status_updates: list[str] = []

    analyzer = VariablesAnalyzer.__new__(VariablesAnalyzer)
    analyzer._analysis_warnings = []
    analyzer.debug = False

    def _record_trace_event(category: str, action: str, **data: object) -> None:
        trace_events.append((category, action, data))

    analyzer._trace_recorder = _ns(event=_record_trace_event)
    analyzer._trace_namespace = "variables"
    analyzer._status_update_fn = status_updates.append
    analyzer._status_prefix = "Analyzing variable issues"
    analyzer._last_status_message = None
    analyzer.bp = _ns(header=_ns(name="Root"))

    def _forward_warning(message: str) -> None:
        forwarded_warnings.append(message)

    analyzer._warn = _forward_warning
    analyzer.warn("wrapped warning")
    assert forwarded_warnings == ["wrapped warning"]

    VariablesAnalyzer.trace(analyzer, "custom-action", detail="value")
    assert trace_events == [("variables", "custom-action", {"detail": "value"})]

    analyzer._last_status_message = None
    VariablesAnalyzerType._update_status(analyzer, "building root scope")
    VariablesAnalyzerType._update_status(analyzer, "building root scope")
    assert status_updates == ["Analyzing variable issues for Root: building root scope"]
    assert analyzer._last_status_message == status_updates[0]

    analyzer._status_update_fn = None
    VariablesAnalyzerType._update_status(analyzer, "ignored")


def test_variables_facade_forwarders_and_properties_cover_remaining_branches() -> None:  # noqa: PLR0915
    variable = Variable(name="FacadeVar", datatype=ScalarDatatype.INTEGER)
    other_variable = Variable(name="GlobalVar", datatype=ScalarDatatype.INTEGER)
    issue = UnusedIssue(module_path=["Root"], variable=variable, role="unused")
    mapping = SimpleNamespace(name="Map")
    parent_context = SimpleNamespace(name="parent")
    context = SimpleNamespace(name="ctx")
    forwarded_calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    class FacadeProbe(VariablesAnalyzerFacadeMixin):
        _OPAQUE_BUILTIN_TYPES: ClassVar[set[str]] = {"OPAQUE"}

    def _get_usage(arg: Variable) -> tuple[str, Variable]:
        return ("usage", arg)

    def _append_issue(arg: VariableIssue) -> None:
        forwarded_calls.append(("append_issue", (arg,), {}))

    def _append_param_mapping_issue(arg1: object, arg2: object) -> None:
        forwarded_calls.append(("append_param_mapping_issue", (arg1, arg2), {}))

    def _is_from_root_origin(origin_file: str | None, origin_lib: str | None = None) -> bool:
        return (origin_file, origin_lib) == ("root.mod", "LIB")

    def _has_output_effect(arg: Variable, path: list[str]) -> bool:
        return (arg, path) == (variable, ["Root", "Out"])

    def _has_ignorable_output_binding(arg: Variable) -> bool:
        return arg is variable

    def _analyze_library_dependency_typedef_usage() -> None:
        forwarded_calls.append(("analyze_library_dependency_typedef_usage", (), {}))

    def _check_param_mapping(*args: object, **kwargs: object) -> None:
        forwarded_calls.append(("check_param_mapping", args, dict(kwargs)))

    def _lookup_global_variable(name: str | None) -> Variable | None:
        return other_variable if name == "GlobalVar" else None

    def _walk_moduledef(*args: object) -> None:
        forwarded_calls.append(("walk_moduledef", args, {}))

    def _walk_module_code(*args: object) -> None:
        forwarded_calls.append(("walk_module_code", args, {}))

    facade: Any = FacadeProbe.__new__(FacadeProbe)
    facade.usage_tracker = SimpleNamespace(get_usage=_get_usage, access_graph="graph")
    facade._append_issue = _append_issue
    facade._append_param_mapping_issue = _append_param_mapping_issue
    facade._is_from_root_origin = _is_from_root_origin
    facade._has_output_effect = _has_output_effect
    facade._has_ignorable_output_binding = _has_ignorable_output_binding
    facade._analyze_library_dependency_typedef_usage = _analyze_library_dependency_typedef_usage
    facade._check_param_mapping = _check_param_mapping
    facade._lookup_global_variable = _lookup_global_variable
    facade._walk_moduledef = _walk_moduledef
    facade._walk_module_code = _walk_module_code

    assert facade.get_usage(variable) == ("usage", variable)
    facade.append_issue(issue)
    facade.append_param_mapping_issue(mapping, issue)
    assert facade.is_from_root_origin("root.mod", "LIB") is True
    assert facade.has_output_effect(variable, ["Root", "Out"]) is True
    assert facade.has_ignorable_output_binding(variable) is True
    facade.analyze_library_dependency_typedef_usage()
    facade.check_param_mapping(mapping, variable, {"FacadeVar": variable}, None, ["Root"], owner_contract_id=17)
    assert facade.lookup_global_variable("GlobalVar") is other_variable
    facade.walk_moduledef("moduledef", context, ["Root"])
    facade.walk_module_code("modulecode", context, ["Root"])

    with pytest.raises(AttributeError, match="missing_attr"):
        _ = facade.missing_attr

    class PropertiesProbe(VariablesAnalyzerFacadePropertiesMixin):
        _OPAQUE_BUILTIN_TYPES: ClassVar[set[str]] = {"OPAQUE", "OPAQUE2"}

    properties_probe: Any = PropertiesProbe.__new__(PropertiesProbe)
    properties_probe.usage_tracker = SimpleNamespace(access_graph="graph")
    properties_probe._effect_flow_edges = {("src",): {("z",), ("a",)}}
    properties_probe._contexts_by_module_path = {("Root",): parent_context}
    properties_probe._effect_flow_display_names = {("Root",): "Root.Display"}
    properties_probe._analysis_warnings = ["warning"]
    properties_probe._issues = [issue]

    assert properties_probe.access_graph == "graph"
    assert properties_probe.opaque_builtin_types == {"OPAQUE", "OPAQUE2"}
    assert properties_probe.effect_flow_edges == {("src",): (("a",), ("z",))}
    assert properties_probe.contexts_by_module_path is properties_probe._contexts_by_module_path
    assert properties_probe.effect_flow_display_names == {("Root",): "Root.Display"}
    assert properties_probe.effect_flow_display_names is not properties_probe._effect_flow_display_names
    assert properties_probe.analysis_warnings == ["warning"]
    assert properties_probe.issues == [issue]

    assert forwarded_calls == [
        ("append_issue", (issue,), {}),
        ("append_param_mapping_issue", (mapping, issue), {}),
        ("analyze_library_dependency_typedef_usage", (), {}),
        (
            "check_param_mapping",
            (mapping, variable, {"FacadeVar": variable}, None, ["Root"]),
            {"owner_contract_id": 17},
        ),
        ("walk_moduledef", ("moduledef", context, ["Root"]), {}),
        ("walk_module_code", ("modulecode", context, ["Root"]), {}),
    ]


def test_variable_utils_cover_mapping_and_origin_fallback_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    analyzer = _ns()
    assert (
        variable_utils_module.is_const_candidate(
            analyzer,
            Variable(name="Counter", datatype=ScalarDatatype.INTEGER),
        )
        is True
    )
    assert (
        variable_utils_module.is_const_candidate(
            analyzer,
            Variable(name="Timer", datatype=ScalarDatatype.TIME),
        )
        is False
    )

    assert variable_utils_module.external_mapping_usage("MMSReadWrite", "inputVariable") == (True, False)
    assert variable_utils_module.external_mapping_usage("MMSReadWrite", "outputVariable") == (False, True)
    assert variable_utils_module.external_mapping_usage("MMSReadDevice", "localVariable") == (False, True)
    assert variable_utils_module.external_mapping_usage("MMSWriteDevice", "writeData") == (True, False)
    assert variable_utils_module.external_mapping_usage("Other", "writeData") is None

    assert variable_utils_module.same_origin_file_stem(None, "root.s") is True
    assert variable_utils_module.same_origin_file_stem("root.s", None) is False
    assert variable_utils_module.same_origin_file_stem("Dir/Root.S", "root.g") is True

    original_path = string_contexts_module.Path

    class RaisingPath:
        def __init__(self, path: str) -> None:
            raise ValueError(path)

    monkeypatch.setattr(string_contexts_module, "Path", RaisingPath)
    try:
        assert variable_utils_module.same_origin_file_stem("Root.s", "root.g") is True
        assert (
            variable_utils_module.matches_root_origin(
                "child.s",
                "Root.s",
                analyzed_target_is_library=True,
                origin_lib="LIB_A",
                root_origin_lib="root",
            )
            is False
        )
        assert (
            variable_utils_module.matches_root_origin(
                "child.s",
                "Root.s",
                analyzed_target_is_library=True,
                origin_lib="root",
                root_origin_lib="root",
            )
            is True
        )
    finally:
        monkeypatch.setattr(string_contexts_module, "Path", original_path)

    assert variable_utils_module.matches_root_origin(None, "Root.s") is True
    assert (
        variable_utils_module.matches_root_origin(
            None,
            "Root.s",
            analyzed_target_is_library=False,
            origin_lib="ProjectLib",
            root_origin_lib="ProjectLib",
        )
        is True
    )
    assert (
        variable_utils_module.matches_root_origin(
            None,
            "Root.s",
            analyzed_target_is_library=False,
            origin_lib="SupportLib",
            root_origin_lib="ProjectLib",
        )
        is False
    )
    assert variable_utils_module.matches_root_origin("Root.s", "root.g") is True


def test_variable_issue_collection_and_variables_cover_remaining_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    proc_var = Variable(name="Proc", datatype=ScalarDatatype.INTEGER)
    ui_var = Variable(name="Display", datatype=ScalarDatatype.INTEGER)
    effect_var = Variable(name="Effect", datatype=ScalarDatatype.INTEGER)
    issues: list[tuple[IssueKind, str | None, str | None]] = []

    def _is_from_root_origin(*_args: object) -> bool:
        return True

    def _get_usage(variable: Variable) -> _UsageStub:
        return {
            id(proc_var): _UsageStub(read=True, written=True),
            id(ui_var): _UsageStub(is_display_only=True),
            id(effect_var): _UsageStub(read=True, written=True),
        }[id(variable)]

    def _append_issue(issue: VariableIssue) -> None:
        issues.append(
            (
                issue.kind,
                issue.role,
                issue.field_path if isinstance(issue, FieldPathVariableIssue | UnusedDatatypeFieldIssue) else None,
            )
        )

    helper = _ns(
        bp=SimpleNamespace(),
        unavailable_libraries=set(),
        analyzed_target_is_library=False,
        limit_to_module_path=["Root"],
        _selected_issue_kinds=None,
        is_from_root_origin=_is_from_root_origin,
        get_usage=_get_usage,
        has_output_effect=_returns_false,
        append_issue=_append_issue,
    )

    def _resolve_moduletype_def_strict(*_args: object, **_kwargs: object) -> object:
        return _ns(
            moduleparameters=[proc_var, ui_var, effect_var],
            localvariables=[],
            submodules=[],
            origin_file="Root.s",
            origin_lib=None,
        )

    monkeypatch.setattr(
        variable_issue_collection_module,
        "resolve_moduletype_def_strict",
        _resolve_moduletype_def_strict,
    )
    mod = _ns(header=_ns(name="Worker"), moduletype_name="WorkerType")
    variable_issue_collection_impl._collect_issues_from_module(helper, mod, ["Root"])
    assert issues == []

    report = VariablesReport(
        basepicture_name="Root",
        issues=[
            UnusedIssue(module_path=["Root"], variable=proc_var, role="unused"),
        ],
        visible_kinds=frozenset({IssueKind.UNUSED}),
        include_empty_sections=True,
    )
    assert variables_execution_impl._mapping_target_name(_ns(target="Demo.Field")) == identifier_key("Demo")
    assert variables_execution_impl._mapping_target_name(_ns(target=VarRef(name="Demo.Field"))) == identifier_key(
        "Demo"
    )
    assert variables_execution_impl._mapping_target_name(_ns(target={})) is None
    assert variables_access_impl._site_str(_ns(site_stack=[])) == ""
    assert variables_access_impl._site_str(_ns(site_stack=["A", "B"])) == "A > B"
    assert report.basepicture_name == "Root"


def test_ordered_alias_links_settles_each_hop_before_its_parent() -> None:
    root = Variable(name="Root", datatype=ScalarDatatype.INTEGER)
    middle = Variable(name="Middle", datatype=ScalarDatatype.INTEGER)
    leaf = Variable(name="Leaf", datatype=ScalarDatatype.INTEGER)
    outer = (root, middle, "")
    inner = (middle, leaf, "")

    assert list(mapping_refs_module.ordered_alias_links([outer, inner])) == [inner, outer]
    assert list(mapping_refs_module.ordered_alias_links([inner, outer])) == [inner, outer]
    assert list(mapping_refs_module.ordered_alias_links([outer, outer, inner])) == [inner, outer]
    assert list(mapping_refs_module.ordered_alias_links([outer, (root, middle, "Left"), inner])) == [
        inner,
        outer,
        (root, middle, "Left"),
    ]


def test_alias_back_propagation_reaches_the_root_whatever_the_link_order() -> None:
    root = Variable(name="Root", datatype=ScalarDatatype.INTEGER)
    middle = Variable(name="Middle", datatype=ScalarDatatype.INTEGER)
    leaf = Variable(name="Leaf", datatype=ScalarDatatype.INTEGER)
    usage_by_id: dict[int, _UsageStub] = {id(variable): _UsageStub() for variable in (root, middle, leaf)}
    leaf_field_reads: dict[str, list[object]] = {"Value": [["Root", "LeafModule"]]}
    usage_by_id[id(leaf)].read = True
    usage_by_id[id(leaf)].field_reads = leaf_field_reads

    def _get_usage(variable: Variable) -> _UsageStub:
        return usage_by_id[id(variable)]

    helper = _ns(
        _alias_links=[(root, middle, ""), (middle, leaf, "")],
        _get_usage=_get_usage,
    )

    variables_execution_impl._apply_alias_back_propagation(helper)

    assert usage_by_id[id(root)].read is True
    assert usage_by_id[id(root)].field_reads == {"Value": [["Root", "LeafModule"]]}
    assert usage_by_id[id(middle)].field_reads == {"Value": [["Root", "LeafModule"]]}


def _resolution_context(resolved: Variable | None) -> ScopeContext:
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[] if resolved is None else [resolved],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    return ContextBuilder(base_picture).build_for_basepicture()


def test_output_bindings_cover_status_unresolved_and_ignorable_paths() -> None:
    status = Variable(name="Status", datatype=ScalarDatatype.INTEGER)
    helper = _ns(status_channel_variable_ids=set(), ignorable_output_variable_ids=set())

    variables_output_bindings_impl._record_status_bindings(
        helper,
        "CopyVariable",
        [VarRef("Source"), VarRef("Destination"), VarRef("Status")],
        _resolution_context(status),
    )
    assert helper.status_channel_variable_ids == {id(status)}

    variables_output_bindings_impl._record_status_bindings(
        helper,
        "CopyVariable",
        [VarRef("Source"), VarRef("Destination"), VarRef("Missing")],
        _resolution_context(None),
    )
    assert helper.status_channel_variable_ids == {id(status)}

    variables_output_bindings_impl._bind_ignorable_output(
        helper,
        "Missing",
        context=_resolution_context(None),
    )
    assert helper.ignorable_output_variable_ids == set()

    variables_output_bindings_impl._bind_ignorable_output(
        helper,
        "Status",
        context=_resolution_context(status),
    )
    assert helper.ignorable_output_variable_ids == {id(status)}
    assert variables_output_bindings_impl._has_status_channel_binding(helper, status) is True


def test_status_bindings_propagate_through_alias_links() -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    unrelated = Variable(name="Unrelated", datatype=ScalarDatatype.INTEGER)
    untracked_target = Variable(name="UntrackedTarget", datatype=ScalarDatatype.INTEGER)
    helper = _ns(
        alias_links=[(source, target, ""), (unrelated, target, ""), (source, untracked_target, "")],
        status_channel_variable_ids={id(target)},
    )

    variables_output_bindings_impl._propagate_status_bindings(helper)

    assert helper.status_channel_variable_ids == {id(target), id(source), id(unrelated)}


def test_ignorable_output_bindings_cover_short_and_non_variable_arguments() -> None:
    bound: list[str] = []

    def _bind(full_ref: str, *, context: object) -> None:
        bound.append(full_ref)

    helper = _ns(bind_ignorable_output=_bind)
    context = _resolution_context(None)

    variables_output_bindings_impl._record_ignorable_output_bindings(
        helper,
        "SearchRecComponent",
        [],
        context,
    )
    variables_output_bindings_impl._record_ignorable_output_bindings(
        helper,
        "SearchRecComponent",
        [object()] * 7,
        context,
    )
    variables_output_bindings_impl._record_ignorable_output_bindings(
        helper,
        "SearchRecComponent",
        [object()] * 5 + [VarRef("FoundRec")],
        context,
    )

    assert bound == ["FoundRec"]


def test_usage_tracker_shares_scope_path_tuples_and_peeks_without_creating() -> None:
    variable = Variable(name="Observed", datatype=ScalarDatatype.INTEGER)
    tracker = UsageTracker()

    assert tracker.peek_usage(variable) is None

    fallback_context = _ns(module_path=["Root", "Fallback"], display_module_path=["Root", "Fallback"])
    tracker.record_access(
        AccessKind.READ,
        CanonicalPath(("Root", "Observed")),
        fallback_context,
        "Observed",
    )
    assert tracker.access_graph.events[-1].use_module_path == ("Root", "Fallback")
    assert tracker.access_graph.events[-1].use_display_path == ("Root", "Fallback")

    child = SingleModule(
        header=_hdr("Child"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[child],
        modulecode=None,
        moduledef=None,
    )
    builder = ContextBuilder(base_picture)
    scope_context = builder.build_for_single(
        child,
        builder.build_for_basepicture(),
        ["Root", "Child"],
        ["Root<BP>", "Child<SM>"],
    )
    tracker.record_access(
        AccessKind.WRITE,
        CanonicalPath(("Root", "Observed")),
        scope_context,
        "Observed",
    )
    event = tracker.access_graph.events[-1]
    assert event.use_module_path is scope_context.module_path_tuple
    assert event.use_display_path is scope_context.display_module_path_tuple

    usage = tracker.get_usage(variable)
    assert tracker.peek_usage(variable) is usage


def test_status_propagation_is_a_noop_without_status_channels() -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    helper = _ns(
        alias_links=[(source, target, "")],
        status_channel_variable_ids=set(),
    )

    variables_output_bindings_impl._propagate_status_bindings(helper)

    assert helper.status_channel_variable_ids == set()


def test_alias_back_propagation_skips_absent_and_empty_children() -> None:
    absent_child = Variable(name="AbsentChild", datatype=ScalarDatatype.INTEGER)
    empty_child = Variable(name="EmptyChild", datatype=ScalarDatatype.INTEGER)
    used_child = Variable(name="UsedChild", datatype=ScalarDatatype.INTEGER)
    parent = Variable(name="Parent", datatype=ScalarDatatype.INTEGER)
    tracker = UsageTracker()
    tracker.get_usage(empty_child)
    tracker.get_usage(used_child).mark_field_read("Leaf", ["Root", "Leaf"])

    helper = _ns(
        _alias_links=[
            (parent, absent_child, ""),
            (parent, empty_child, ""),
            (parent, used_child, "Alias"),
        ],
        usage_tracker=tracker,
        _get_usage=tracker.get_usage,
    )

    variables_execution_module._apply_alias_back_propagation(helper)

    assert tracker.get_usage(parent).field_reads == {"Alias.Leaf": [["Root", "Leaf"]]}


def test_alias_links_are_deduplicated_before_storage() -> None:
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    target = Variable(name="Target", datatype=ScalarDatatype.INTEGER)
    links = mapping_refs_module.AliasLinks()

    links.append((source, target, "Alias"))
    links.append((source, target, "Alias"))
    links.append((source, target, "Other"))

    assert list(links) == [
        (source, target, "Alias"),
        (source, target, "Other"),
    ]
    links.clear()
    assert list(links) == []


def test_alias_back_propagation_direct_prefix_marks_ui_whole_reads() -> None:
    parent = Variable(name="Parent", datatype=ScalarDatatype.INTEGER)
    child = Variable(name="Child", datatype=ScalarDatatype.INTEGER)
    parent_usage = _UsageStub()
    child_usage = _UsageStub(
        usage_locations=[(("Root", "Display"), "read")],
        ui_usage_locations=[("Root", "Display")],
    )
    helper = _ns(
        _alias_links=[(parent, child, "")],
        _get_usage=lambda variable: parent_usage if variable is parent else child_usage,
    )

    variables_execution_module._apply_alias_back_propagation(helper)

    assert parent_usage.ui_read is True
    assert parent_usage.read is True

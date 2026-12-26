# pyright: reportPrivateUsage=false
"""Behavior coverage for the remaining variable-analysis helpers.

Each case asserts an observed decision - a reported issue, a rejected
candidate, or a skipped collection pass - so the divergent side of every
guard is visible in the assertion rather than in the execution count.
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    Variable,
)

from sattlint.analyzers.shared import foundation as foundation_module
from sattlint.analyzers.shared._dependency_usage_facts import FactRef, StatementFact
from sattlint.analyzers.shared.statement_sites import BlockKind
from sattlint.analyzers.variables import IssueKind, VariablesAnalyzer, analyze_variables
from sattlint.analyzers.variables import _variable_module_issue_scan as module_issue_scan
from sattlint.analyzers.variables import _variables_effect_sources as effect_sources_module
from sattlint.analyzers.variables import _variables_read_before_write as read_before_write_module
from sattlint.analyzers.variables import _variables_secure_candidates as secure_candidates_module
from sattlint.analyzers.variables import _variables_shadowing as shadowing_module
from sattlint.analyzers.variables._datatype_leaf_index import LeafPathIndex
from sattlint.analyzers.variables._variables_analyzer_facade import VariablesAnalyzerFacadeMixin
from sattlint.analyzers.variables._variables_output_bindings import VariablesOutputBindingMixin
from sattlint.models._variable_issues import (
    DECLARATION_ROLE_LOCAL_VARIABLE,
    UnknownParameterTargetIssue,
    UnusedIssue,
)
from sattlint.parser_api import MappingSource, ParameterMapping, VarRef
from sattlint.reporting.variables_report import (
    ReadBeforeWriteIssue,
    ShadowingIssue,
    UnsafeBooleanDefaultIssue,
    VariableIssue,
)
from sattlint.resolution import ContextBuilder, ScopeContext
from sattlint.utils.casefolding import identifier_key
from tests.helpers.variable_test_support import UsageStub as _UsageStub
from tests.helpers.variable_test_support import hdr as _hdr
from tests.helpers.variable_test_support import ns as _ns


def _picture(*, localvariables: list[Variable]) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=localvariables,
        submodules=[],
        modulecode=None,
        moduledef=None,
    )


def _secure_facts(variable: Variable) -> secure_candidates_module.SecureCandidateFacts:
    facts = secure_candidates_module.SecureCandidateFacts()
    facts.record_write(variable, ["Root", "Unit"], ["Root", "Unit"], "STEP:One")
    facts.record_transition_read(variable, ["Root", "Unit"], ["Root", "Unit"], "TRANSITION:Gate")
    return facts


def _declaring_context(*, moduleparameter_keys: set[str] | None = None) -> ScopeContext:
    child = SingleModule(
        header=_hdr("Unit"),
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
    context = builder.build_for_single(
        child,
        builder.build_for_basepicture(),
        ["Root", "Unit"],
        ["Root", "Unit"],
    )
    if moduleparameter_keys is None:
        return context
    return ScopeContext(
        session=context.session,
        primary=context._primary,
        fallback=context._fallback,
        module_path=context.module_path,
        display_module_path=context.display_module_path,
        current_library=context.current_library,
        current_file=context.current_file,
        parent_context=context.parent_context,
        moduleparameter_keys=frozenset(moduleparameter_keys),
    )


def _read_fact(*, field_path: str = "") -> FactRef:
    return FactRef(
        key=("ROOT", "UNIT", "VALUE"),
        root_key=("ROOT", "UNIT", "VALUE"),
        display_name="Value",
        base_display_name="Value",
        field_path=field_path,
        state_access=None,
        decl_module_path=("Root", "Unit"),
        has_initializer=False,
        is_moduleparameter=False,
    )


def _statement_fact(read: FactRef, *, site: str = "STEP:One") -> StatementFact:
    return StatementFact(
        module_path=("Root", "Unit"),
        site=site,
        block_kind=BlockKind.STEP,
        reads=(read,),
        writes=(),
        calls=(),
    )


def test_secure_candidate_accepts_a_written_and_transition_read_local() -> None:
    variable = Variable(name="MediaTargetVol", datatype=ScalarDatatype.REAL)
    facts = _secure_facts(variable)

    issues = facts.build_issues({("Root", "Unit"): _declaring_context()})

    assert len(issues) == 1
    issue = issues[0]
    assert issue.module_path == ["Root", "Unit"]
    assert issue.variable is variable
    assert issue.site == "TRANSITION:Gate"
    assert issue.write_sites == ("STEP:One",)
    assert issue.transition_sites == ("TRANSITION:Gate",)
    assert issue.role == "Secure candidate at TRANSITION:Gate"


@pytest.mark.parametrize(
    "variable",
    [
        Variable(name="Profile", datatype="RecordPayload"),
        Variable(name="Elapsed", datatype=ScalarDatatype.TIME),
    ],
    ids=["non-scalar-datatype", "unsupported-scalar-datatype"],
)
def test_secure_candidate_rejects_unsupported_datatypes(variable: Variable) -> None:
    facts = _secure_facts(variable)

    assert facts.build_issues({("Root", "Unit"): _declaring_context()}) == []


def test_secure_candidate_rejects_a_declaration_whose_module_has_no_context() -> None:
    variable = Variable(name="MediaTargetVol", datatype=ScalarDatatype.REAL)
    facts = _secure_facts(variable)

    assert facts.build_issues({}) == []


def test_unsafe_default_requires_a_boolean_declaration() -> None:
    integer_flag = Variable(name="BypassCount", datatype=ScalarDatatype.INTEGER, init_value=True)
    boolean_flag = Variable(name="BypassEnabled", datatype=ScalarDatatype.BOOLEAN, init_value=True)

    report = analyze_variables(
        _picture(localvariables=[integer_flag, boolean_flag]),
        selected_issue_kinds=frozenset({IssueKind.UNSAFE_BOOLEAN_DEFAULT}),
    )

    unsafe = [issue for issue in report.issues if isinstance(issue, UnsafeBooleanDefaultIssue)]
    assert [issue.variable.name for issue in unsafe] == ["BypassEnabled"]


def test_read_before_write_still_reports_a_read_of_an_unresolved_value() -> None:
    recorded: list[ReadBeforeWriteIssue] = []

    def _resolve_missing(_name: str) -> tuple[None, None, list[str], list[str]]:
        return (None, None, [], [])

    def _unused_usage(_variable: Variable) -> _UsageStub:
        return _UsageStub()

    context = _ns(resolve_variable=_resolve_missing)
    helper = _ns(
        contexts_by_module_path={("Root", "Unit"): context},
        get_usage=_unused_usage,
        append_issue=recorded.append,
    )

    read_before_write_module._analyze_module(
        helper,
        ("Root", "Unit"),
        [_statement_fact(_read_fact())],
        set(),
        ("Root", "Unit"),
    )

    assert [issue.context for issue in recorded] == ["Value"]
    assert recorded[0].site == "STEP:One"
    assert recorded[0].module_path == ["Root", "Unit"]


@pytest.mark.parametrize(
    ("field_writes", "reported"),
    [
        ({"Leaf": [["Root", "Unit"]]}, False),
        ({"Other": [["Root", "Unit"]]}, True),
    ],
    ids=["matching-field-write", "unrelated-field-write"],
)
def test_read_before_write_accepts_a_matching_field_write(
    field_writes: dict[str, list[object]],
    *,
    reported: bool,
) -> None:
    variable = Variable(name="Value", datatype=ScalarDatatype.INTEGER)
    recorded: list[ReadBeforeWriteIssue] = []

    def _resolve_value(_name: str) -> tuple[Variable, str, list[str], list[str]]:
        return (variable, "", [], [])

    def _field_write_usage(_variable: Variable) -> _UsageStub:
        return _UsageStub(field_writes=field_writes)

    context = _ns(resolve_variable=_resolve_value)
    helper = _ns(
        contexts_by_module_path={("Root", "Unit"): context},
        get_usage=_field_write_usage,
        append_issue=recorded.append,
    )

    read_before_write_module._analyze_module(
        helper,
        ("Root", "Unit"),
        [_statement_fact(_read_fact(field_path="Leaf"))],
        set(),
        ("Root", "Unit"),
    )

    assert bool(recorded) is reported


def test_shadowing_falls_back_to_the_issue_list_without_an_append_hook() -> None:
    outer = Variable(name="Setting", datatype="Payload")
    inner = Variable(name="Setting", datatype="Payload")
    parent_locals = {identifier_key("Setting"): shadowing_module._ShadowedVar(outer, ["Root"])}
    helper = _ns(_issues=[])

    shadowing_module._check_shadowing(helper, [inner], parent_locals, ["Root", "Worker"])

    assert len(helper._issues) == 1
    issue = helper._issues[0]
    assert isinstance(issue, ShadowingIssue)
    assert issue.variable is inner
    assert issue.source_variable is outer
    assert issue.role == "shadows 'Setting' from Root"


def test_shadowing_prefers_the_append_hook_when_it_exists() -> None:
    outer = Variable(name="Setting", datatype="Payload")
    inner = Variable(name="Setting", datatype="Payload")
    parent_locals = {identifier_key("Setting"): shadowing_module._ShadowedVar(outer, ["Root"])}
    appended: list[ShadowingIssue] = []
    helper = _ns(_issues=[], _append_issue=appended.append)

    shadowing_module._check_shadowing(helper, [inner], parent_locals, ["Root", "Worker"])

    assert [issue.variable for issue in appended] == [inner]
    assert helper._issues == []


def test_output_binding_mixin_answers_out_of_origin_consumer_from_recorded_ids() -> None:
    class Probe(VariablesOutputBindingMixin):
        out_of_origin_consumer_variable_ids: set[int]

    probe: Any = Probe.__new__(Probe)
    consumed = Variable(name="Mapped", datatype=ScalarDatatype.INTEGER)
    probe.out_of_origin_consumer_variable_ids = {id(consumed)}

    assert probe._has_out_of_origin_consumer(consumed) is True
    assert probe._has_out_of_origin_consumer(Variable(name="Mapped", datatype=ScalarDatatype.INTEGER)) is False


def test_facade_forwards_out_of_origin_and_typedef_queries() -> None:
    variable = Variable(name="Mapped", datatype=ScalarDatatype.INTEGER)
    moduletype = ModuleTypeDef(name="WorkerType", moduleparameters=[], localvariables=[], submodules=[])
    forwarded: list[tuple[str, object]] = []

    class FacadeProbe(VariablesAnalyzerFacadeMixin):
        _OPAQUE_BUILTIN_TYPES: ClassVar[set[str]] = set()

    facade: Any = FacadeProbe.__new__(FacadeProbe)

    def _has_consumer(candidate: Variable) -> bool:
        return candidate is variable

    def _analyze_typedef(candidate: ModuleTypeDef, path: list[str]) -> None:
        forwarded.append(("typedef", (candidate, path)))

    facade._has_out_of_origin_consumer = _has_consumer
    facade._analyze_typedef = _analyze_typedef

    assert facade.has_out_of_origin_consumer(variable) is True
    assert facade.has_out_of_origin_consumer(Variable(name="Other", datatype=ScalarDatatype.INTEGER)) is False

    facade.analyze_typedef(moduletype, ["Root", "TypeDef:WorkerType"])

    assert forwarded == [("typedef", (moduletype, ["Root", "TypeDef:WorkerType"]))]


def test_leaf_index_without_a_shared_mask_cache_builds_and_caches_its_own() -> None:
    index = LeafPathIndex(("A.B",), ("A.B",), 0b1)

    assert index.mask_for_key(identifier_key("A.B")) == 0b1
    assert index._mask_cache == {"A.B": 0b1}


def test_leaf_index_empty_prefix_does_not_match_the_whole_tree() -> None:
    index = LeafPathIndex.from_paths(["A", "B.C"])

    assert index.mask_for_prefixes(["", "B.C"]) == 0b10
    assert index.mask_for_prefixes(["A"]) == 0b01


def test_artifact_index_skips_moduletype_instances_but_indexes_single_modules() -> None:
    instance = ModuleTypeInstance(header=_hdr("Pump"), moduletype_name="PumpType", parametermappings=[])
    single = SingleModule(
        header=_hdr("Worker"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN)],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )
    index: dict[str, list[Variable]] = {}

    foundation_module._collect_module_vars_for_artifacts(instance, index)
    foundation_module._collect_module_vars_for_artifacts(object(), index)
    assert index == {}

    foundation_module._collect_module_vars_for_artifacts(single, index)
    assert [variable.name for variable in index[identifier_key("Flag")]] == ["Flag"]


def test_selected_issue_kinds_normalizes_known_strings_and_drops_unknown_ones() -> None:
    report = analyze_variables(
        _picture(localvariables=[Variable(name="Lonely", datatype=ScalarDatatype.INTEGER)]),
        selected_issue_kinds={"unused", IssueKind.SHADOWING, "not_a_variable_issue_kind"},
    )

    assert report.selected_issue_kinds == frozenset({IssueKind.UNUSED, IssueKind.SHADOWING})
    assert report.visible_kinds == frozenset({IssueKind.UNUSED, IssueKind.SHADOWING})


def test_param_mapping_dedupe_prefers_the_typedef_location_then_stops_replacing() -> None:
    analyzer = VariablesAnalyzer.__new__(VariablesAnalyzer)
    issues: list[VariableIssue] = []
    traced: list[tuple[str, dict[str, object]]] = []

    def _append_issue(issue: VariableIssue) -> None:
        issues.append(issue)

    def _trace(action: str, **data: object) -> None:
        traced.append((action, dict(data)))

    analyzer._issues = issues
    analyzer._param_mapping_issue_indexes = {}
    analyzer._append_issue = _append_issue
    analyzer._trace = _trace
    mapping = ParameterMapping(
        target=VarRef(name="Map"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
    )

    plain = UnknownParameterTargetIssue(module_path=["Root", "Unit"], role="target missing")
    located = UnknownParameterTargetIssue(module_path=["Root", "TypeDef:Unit"], role="target missing")
    later_plain = UnknownParameterTargetIssue(module_path=["Root", "Unit"], role="target missing")

    analyzer._append_param_mapping_issue(mapping, plain)
    assert issues == [plain]

    analyzer._append_param_mapping_issue(mapping, located)
    assert issues == [located]
    assert traced[-1][0] == "issue-deduped"
    assert traced[-1][1]["replaced_module_path"] == ["Root", "Unit"]

    analyzer._append_param_mapping_issue(mapping, later_plain)
    assert issues == [located]


def test_module_issue_scan_skips_usage_lookups_when_no_relevant_kind_is_selected() -> None:
    looked_up: list[Variable] = []
    variable = Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN)

    def _usage(candidate: Variable) -> _UsageStub:
        looked_up.append(candidate)
        return _UsageStub()

    def _ignore_issue(_issue: object) -> None:
        return None

    helper = _ns(
        _selected_issue_kinds=frozenset(),
        get_usage=_usage,
        append_issue=_ignore_issue,
    )

    module_issue_scan._collect_variable_issues(
        helper,
        [variable],
        ["Root", "Unit"],
        role=DECLARATION_ROLE_LOCAL_VARIABLE,
    )

    assert looked_up == []


def test_module_issue_scan_skips_moduletype_resolution_when_no_relevant_kind_is_selected() -> None:
    resolution_requests: list[str] = []
    module = ModuleTypeInstance(header=_hdr("Worker"), moduletype_name="WorkerType", parametermappings=[])

    def _resolve(*_args: object, moduletype_name: str = "", **_kwargs: object) -> ModuleTypeDef:
        resolution_requests.append(moduletype_name)
        raise AssertionError("resolution must not run")

    helper = _ns(_selected_issue_kinds=frozenset())
    module_issue_scan.collect_issues_from_module(helper, module, ["Root"], resolve_moduletype_def=_resolve)

    assert resolution_requests == []


def test_module_issue_scan_descends_into_moduletype_submodules() -> None:
    parent_flag = Variable(name="ParentFlag", datatype=ScalarDatatype.BOOLEAN)
    child_flag = Variable(name="ChildFlag", datatype=ScalarDatatype.BOOLEAN)
    child = SingleModule(
        header=_hdr("Child"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[child_flag],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[],
        localvariables=[parent_flag],
        submodules=[child],
        origin_file="Root.s",
        origin_lib=None,
    )
    module = ModuleTypeInstance(header=_hdr("Worker"), moduletype_name="WorkerType", parametermappings=[])
    recorded: list[UnusedIssue] = []

    def _resolve(*_args: object, **_kwargs: object) -> ModuleTypeDef:
        return moduletype

    def _get_usage(_variable: Variable) -> _UsageStub:
        return _UsageStub()

    def _is_const_candidate(_variable: Variable) -> bool:
        return True

    def _no_output_effect(_variable: Variable, _path: list[str]) -> bool:
        return False

    def _no_ignorable_binding(_variable: Variable) -> bool:
        return False

    def _from_root_origin(_file: str | None, _lib: str | None) -> bool:
        return True

    helper = _ns(
        bp=_ns(),
        _selected_issue_kinds=None,
        limit_to_module_path=["Root"],
        unavailable_libraries=set(),
        get_usage=_get_usage,
        is_const_candidate=_is_const_candidate,
        has_output_effect=_no_output_effect,
        has_ignorable_output_binding=_no_ignorable_binding,
        is_from_root_origin=_from_root_origin,
        append_issue=recorded.append,
    )

    module_issue_scan.collect_issues_from_module(helper, module, ["Root"], resolve_moduletype_def=_resolve)

    assert [(issue.variable.name, issue.module_path) for issue in recorded] == [
        ("ParentFlag", ["Root", "Worker"]),
        ("ChildFlag", ["Root", "Worker", "Child"]),
    ]
    assert all(issue.kind is IssueKind.UNUSED for issue in recorded)


def test_effect_sources_ignore_values_without_a_variable_reference() -> None:
    def _resolve(_ref: str, _context: object) -> tuple[str, ...]:
        return ("ROOT", "VALUE")

    assert effect_sources_module._var_name_from_mapping(42) is None
    assert (
        effect_sources_module.collect_function_input_effect_keys(
            "CopyVariable",
            [42],
            _ns(),
            resolve_effect_key=_resolve,
        )
        == set()
    )


def test_effect_sources_ignore_an_empty_variable_reference() -> None:
    resolved: list[str] = []

    def _resolve(reference: str, _context: object) -> tuple[str, ...]:
        resolved.append(reference)
        return ("ROOT", "VALUE")

    context = _ns()
    empty_sources = effect_sources_module.collect_expression_effect_sources(
        VarRef(name=""), context, resolve_effect_key=_resolve
    )
    named_sources = effect_sources_module.collect_expression_effect_sources(
        VarRef(name="Value"), context, resolve_effect_key=_resolve
    )

    assert empty_sources == set()
    assert named_sources == {("ROOT", "VALUE")}
    assert resolved == ["Value"]

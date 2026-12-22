# pyright: reportPrivateUsage=false
from __future__ import annotations

from typing import Any, cast

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
    VarRef,
)

from sattlint.analyzers.variables import VariablesAnalyzer
from sattlint.analyzers.variables import _variables_contracts as contracts_module
from sattlint.reporting.variables_report import IssueKind, StringMappingMismatchIssue
from sattlint.resolution import AmbiguousRecordInfo, ContextBuilder, ScopeContext
from sattlint.utils.casefolding import identifier_key
from tests.helpers.variable_test_support import hdr


def _base_picture(
    header: str = "Root",
    *,
    localvariables: list[Variable] | None = None,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
    moduletype_defs: list[ModuleTypeDef] | None = None,
    datatype_defs: list[DataType] | None = None,
) -> BasePicture:
    return BasePicture(
        header=hdr(header),
        datatype_defs=datatype_defs or [],
        moduletype_defs=moduletype_defs or [],
        localvariables=localvariables or [],
        submodules=submodules or [],
        modulecode=None,
        moduledef=None,
    )


def _single_module(
    name: str,
    *,
    moduleparameters: list[Variable] | None = None,
    localvariables: list[Variable] | None = None,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
) -> SingleModule:
    return SingleModule(
        header=hdr(name),
        moduledef=None,
        moduleparameters=moduleparameters or [],
        localvariables=localvariables or [],
        submodules=submodules or [],
        modulecode=None,
        parametermappings=[],
    )


def _context(
    module_path: list[str],
    *,
    env: dict[str, Variable] | None = None,
    param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]] | None = None,
    moduleparameter_keys: frozenset[str] | None = None,
) -> ScopeContext:
    segments = list(module_path)
    variables = list((env or {}).values())
    if len(segments) == 1:
        base_picture = _base_picture(segments[0], localvariables=variables)
        context = ContextBuilder(base_picture).build_for_basepicture()
    else:
        child = _single_module(segments[-1], localvariables=variables)
        for name in reversed(segments[1:-1]):
            child = _single_module(name, submodules=[child])
        base_picture = _base_picture(segments[0], submodules=[child])
        builder = ContextBuilder(base_picture)
        parent = builder.build_for_basepicture()
        path = [segments[0]]
        module = base_picture.submodules[0]
        for segment in segments[1:]:
            path.append(segment)
            if not isinstance(module, SingleModule):
                raise RuntimeError("test context path must contain only single modules")
            context = builder.build_for_single(module, parent, list(path), list(path))
            parent = context
            if module.submodules:
                module = module.submodules[0]
        context = parent
    if moduleparameter_keys is None and not param_mappings:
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
        moduleparameter_keys=moduleparameter_keys,
        mapping_overrides=dict(param_mappings or {}) or None,
    )


def _mapping(
    source: str | None,
    target: str,
    *,
    is_source_global: bool = False,
    source_literal: str | None = None,
) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(name=target),
        source_type=MappingSource.VALUE if source_literal is not None else MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=is_source_global,
        source=VarRef(name=source) if source is not None else None,
        source_literal=source_literal,
    )


def test_collect_module_vars_indexes_single_module_declarations_only() -> None:
    parameter = Variable(name="Param", datatype=ScalarDatatype.INTEGER)
    local = Variable(name="Local", datatype=ScalarDatatype.INTEGER)
    single = _single_module("Child", moduleparameters=[parameter], localvariables=[local])
    frame = FrameModule(header=hdr("Frame"), submodules=[], moduledef=None, modulecode=None)
    instance = ModuleTypeInstance(header=hdr("Inst"), moduletype_name="SomeType", parametermappings=[])

    index: dict[str, list[Variable]] = {}
    contracts_module._collect_module_vars([single, frame, instance], index)

    assert index == {
        identifier_key("Param"): [parameter],
        identifier_key("Local"): [local],
    }

    empty_index: dict[str, list[Variable]] = {}
    contracts_module._collect_module_vars([], empty_index)
    assert empty_index == {}


def test_index_all_variables_collects_locals_submodule_vars_and_typedef_vars() -> None:
    root_local = Variable(name="RootLocal", datatype=ScalarDatatype.INTEGER)
    child_parameter = Variable(name="ChildParam", datatype=ScalarDatatype.INTEGER)
    child_local = Variable(name="ChildLocal", datatype=ScalarDatatype.INTEGER)
    child = _single_module("Child", moduleparameters=[child_parameter], localvariables=[child_local])
    full_type = ModuleTypeDef(
        name="FullType",
        moduleparameters=[Variable(name="TypeParam", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="TypeLocal", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    parameters_only = ModuleTypeDef(
        name="ParametersOnly",
        moduleparameters=[Variable(name="OnlyParam", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    locals_only = ModuleTypeDef(
        name="LocalsOnly",
        moduleparameters=[],
        localvariables=[Variable(name="OnlyLocal", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    empty_type = ModuleTypeDef(
        name="EmptyType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    analyzer = VariablesAnalyzer(
        _base_picture(
            localvariables=[root_local],
            submodules=[child],
            moduletype_defs=[full_type, parameters_only, locals_only, empty_type],
        )
    )
    analyzer._any_var_index.clear()

    contracts_module._index_all_variables(analyzer)

    assert set(analyzer.any_var_index) == {
        identifier_key("RootLocal"),
        identifier_key("ChildParam"),
        identifier_key("ChildLocal"),
        identifier_key("TypeParam"),
        identifier_key("TypeLocal"),
        identifier_key("OnlyParam"),
        identifier_key("OnlyLocal"),
    }
    assert analyzer.any_var_index[identifier_key("RootLocal")] == [root_local]
    assert analyzer.any_var_index[identifier_key("ChildParam")] == [child_parameter]
    assert analyzer.any_var_index[identifier_key("OnlyLocal")] == [locals_only.localvariables[0]]


def test_index_all_variables_handles_a_picture_without_locals_or_typedefs() -> None:
    analyzer = VariablesAnalyzer(_base_picture())
    analyzer._any_var_index.clear()

    contracts_module._index_all_variables(analyzer)

    assert analyzer.any_var_index == {}


def test_index_all_variables_mixin_forwards_to_the_module_helper() -> None:
    root_local = Variable(name="RootLocal", datatype=ScalarDatatype.INTEGER)
    analyzer = VariablesAnalyzer(_base_picture(localvariables=[root_local]))
    analyzer._any_var_index.clear()

    cast(Any, contracts_module.VariablesContractsMixin)._index_all_variables(analyzer)

    assert analyzer.any_var_index == {identifier_key("RootLocal"): [root_local]}


def test_source_issue_metadata_without_context_builds_field_variables() -> None:
    local = Variable(name="Local", datatype=ScalarDatatype.INTEGER)
    analyzer = VariablesAnalyzer(_base_picture())

    field_issue = contracts_module._source_issue_metadata(analyzer, None, VarRef(name="Local.Field"), local)
    assert field_issue.variable is not None
    assert field_issue.variable.name == "Local.Field"
    assert field_issue.declaration_path is None
    assert field_issue.role is None
    assert field_issue.display_name == "Local.Field"

    plain_issue = contracts_module._source_issue_metadata(analyzer, None, VarRef(name="Local"), local)
    assert plain_issue.variable is local
    assert plain_issue.display_name == "Local"

    missing_source = contracts_module._source_issue_metadata(analyzer, None, VarRef(name="Local"), None)
    assert missing_source.variable is None
    assert missing_source.display_name is None

    non_string_ref = contracts_module._source_issue_metadata(analyzer, None, object(), local)
    assert non_string_ref.variable is local
    assert non_string_ref.declaration_path is None
    assert non_string_ref.display_name == "Local"


def test_source_issue_metadata_with_context_classifies_declaration_roles() -> None:
    local = Variable(name="Local", datatype=ScalarDatatype.INTEGER)
    analyzer = VariablesAnalyzer(_base_picture())
    context = _context(
        ["Root", "Child"],
        env={identifier_key("Local"): local},
        param_mappings={identifier_key("Alias"): (local, "", ["Root", "Other"], ["Root", "Other"])},
        moduleparameter_keys=frozenset({identifier_key("Local")}),
    )

    empty_reference = contracts_module._source_issue_metadata(analyzer, context, VarRef(name=""), local)
    assert empty_reference.variable is local
    assert empty_reference.declaration_path is None
    assert empty_reference.role is None

    local_issue = contracts_module._source_issue_metadata(analyzer, context, VarRef(name="Local"), local)
    assert local_issue.declaration_path == ["Root", "Child"]
    assert local_issue.role == "moduleparameter"
    assert local_issue.display_name == "Local"

    analyzer._contexts_by_module_path[("Root", "Child")] = _context(
        ["Root", "Child"],
        env={identifier_key("Local"): local},
    )
    local_variable_issue = contracts_module._source_issue_metadata(analyzer, context, VarRef(name="Local"), local)
    assert local_variable_issue.role == "localvariable"

    dropped_context_issue = contracts_module._source_issue_metadata(analyzer, context, VarRef(name="Alias"), local)
    assert dropped_context_issue.declaration_path == ["Root", "Other"]
    assert dropped_context_issue.role is None

    unresolved = contracts_module._source_issue_metadata(analyzer, context, VarRef(name="Missing"), None)
    assert unresolved.variable is None
    assert unresolved.declaration_path is None


def test_source_issue_metadata_reports_ambiguous_field_record_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local = Variable(name="Local", datatype="AmbigRecord")
    analyzer = VariablesAnalyzer(_base_picture())

    def _raise_ambiguous(*_args: object, **_kwargs: object) -> None:
        raise AmbiguousRecordInfo("AmbigRecord", ("LibA", "LibB"))

    monkeypatch.setattr(contracts_module, "_resolve_variable_field_datatype", _raise_ambiguous)

    first = contracts_module._source_issue_metadata(analyzer, None, VarRef(name="Local.Field"), local)
    second = contracts_module._source_issue_metadata(analyzer, None, VarRef(name="Local.Other"), local)

    assert first.variable is local
    assert second.variable is local
    warnings = [warning for warning in analyzer.analysis_warnings if "AmbigRecord" in warning]
    assert len(warnings) == 1


def test_validation_source_metadata_selects_the_declaration_module_path() -> None:
    root_variable = Variable(name="RootVar", datatype=ScalarDatatype.INTEGER)
    local = Variable(name="Local", datatype=ScalarDatatype.INTEGER)
    analyzer = VariablesAnalyzer(_base_picture(localvariables=[root_variable]))
    context = _context(["Root", "Child"], env={identifier_key("Local"): local})

    missing_source = contracts_module._validation_source_metadata(analyzer, context, VarRef(name="Local"), None)
    assert missing_source.variable is None
    assert missing_source.module_path is None

    empty_name_local = contracts_module._validation_source_metadata(analyzer, None, VarRef(name=""), local)
    assert empty_name_local.variable is local
    assert empty_name_local.module_path == ["Root"]

    empty_name_scoped = contracts_module._validation_source_metadata(analyzer, context, VarRef(name=""), local)
    assert empty_name_scoped.module_path == ["Root", "Child"]

    scoped_local = contracts_module._validation_source_metadata(analyzer, context, VarRef(name="Local"), local)
    assert scoped_local.module_path == ["Root", "Child"]

    unscoped_reference = contracts_module._validation_source_metadata(analyzer, None, VarRef(name="Local"), local)
    assert unscoped_reference.module_path == ["Root"]

    root_reference = contracts_module._validation_source_metadata(
        analyzer, context, VarRef(name="RootVar"), root_variable
    )
    assert root_reference.module_path == ["Root"]

    unresolved = contracts_module._validation_source_metadata(analyzer, context, VarRef(name="Missing"), local)
    assert unresolved.module_path == ["Root", "Child"]


def test_check_param_mapping_honours_the_selected_issue_kinds() -> None:
    source = Variable(name="SourceValue", datatype=ScalarDatatype.STRING)
    target = Variable(name="TargetValue", datatype=ScalarDatatype.IDENTSTRING)
    mapping = _mapping("SourceValue", "TargetValue")
    analyzer = VariablesAnalyzer(
        _base_picture(localvariables=[source]),
        selected_issue_kinds={IssueKind.IMPLICIT_LATCH},
    )

    contracts_module._check_param_mapping(analyzer, mapping, target, analyzer.root_env, None, ["Root"])
    assert analyzer.issues == []

    analyzer._selected_issue_kinds = frozenset({IssueKind.STRING_MAPPING_MISMATCH, IssueKind.MIN_MAX_MAPPING_MISMATCH})
    contracts_module._check_param_mapping(analyzer, mapping, target, analyzer.root_env, None, ["Root"])

    assert [issue.kind for issue in analyzer.issues] == [IssueKind.STRING_MAPPING_MISMATCH]
    issue_variable = getattr(analyzer.issues[0], "variable", None)
    assert isinstance(issue_variable, Variable)
    assert issue_variable.name == "TargetValue"


def test_check_param_mapping_skips_a_global_source() -> None:
    source = Variable(name="SourceValue", datatype=ScalarDatatype.STRING)
    target = Variable(name="TargetValue", datatype=ScalarDatatype.IDENTSTRING)
    mapping = _mapping("SourceValue", "TargetValue", is_source_global=True)
    analyzer = VariablesAnalyzer(
        _base_picture(localvariables=[source]),
        selected_issue_kinds={IssueKind.STRING_MAPPING_MISMATCH, IssueKind.MIN_MAX_MAPPING_MISMATCH},
    )

    contracts_module._check_param_mapping(analyzer, mapping, target, analyzer.root_env, None, ["Root"])

    assert analyzer.issues == []


def test_check_param_mapping_uses_the_declared_source_datatype() -> None:
    source = Variable(name="SourceValue", datatype=ScalarDatatype.STRING)
    target = Variable(name="TargetValue", datatype=ScalarDatatype.IDENTSTRING)
    mapping = _mapping("SourceValue", "TargetValue")
    analyzer = VariablesAnalyzer(
        _base_picture(localvariables=[source]),
        selected_issue_kinds={IssueKind.STRING_MAPPING_MISMATCH, IssueKind.MIN_MAX_MAPPING_MISMATCH},
    )

    contracts_module._check_param_mapping(analyzer, mapping, target, analyzer.root_env, None, ["Root"])

    assert [issue.kind for issue in analyzer.issues] == [IssueKind.STRING_MAPPING_MISMATCH]
    assert getattr(analyzer.issues[0], "source_variable", None) is source


def test_source_issue_metadata_caches_field_datatypes_and_skips_empty_segments() -> None:
    payload = DataType(
        name="Payload",
        description=None,
        datecode=None,
        var_list=[Variable(name="Field", datatype=ScalarDatatype.STRING)],
    )
    analyzer = VariablesAnalyzer(_base_picture(datatype_defs=[payload]))
    local = Variable(name="Local", datatype="Payload")

    first = contracts_module._source_issue_metadata(analyzer, None, VarRef(name="Local.Field"), local)
    second = contracts_module._source_issue_metadata(analyzer, None, VarRef(name="Local.Field"), local)

    assert isinstance(first.variable, Variable)
    assert first.variable.datatype is ScalarDatatype.STRING
    assert isinstance(second.variable, Variable)
    assert second.variable.datatype is ScalarDatatype.STRING
    assert len(analyzer._field_datatype_cache) == 1

    no_segments = contracts_module._source_issue_metadata(analyzer, None, VarRef(name="Local.."), local)

    assert no_segments.variable is local
    assert no_segments.display_name == "Local"


def test_mapping_datatype_helpers_reuse_their_cache_entries() -> None:
    payload = DataType(
        name="Payload",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="Field", datatype=ScalarDatatype.STRING),
            Variable(name="Other", datatype=ScalarDatatype.STRING),
        ],
    )
    analyzer = VariablesAnalyzer(_base_picture(datatype_defs=[payload]))
    target = Variable(name="Target", datatype="Payload")
    source = Variable(name="Source", datatype="Payload")

    target_result = contracts_module._cached_target_mapping_datatype(analyzer, "Target.Field", target)
    assert contracts_module._cached_target_mapping_datatype(analyzer, "Target.Field", target) == target_result
    assert target_result == (ScalarDatatype.STRING, "Field")

    mapping = _mapping("Source.Other", "Target")
    source_result = contracts_module._cached_source_mapping_datatype(analyzer, mapping, source)
    assert contracts_module._cached_source_mapping_datatype(analyzer, mapping, source) == source_result
    assert source_result == (ScalarDatatype.STRING, "Source.Other")

    literal_mapping = _mapping(None, "Target", source_literal="text")
    assert contracts_module._cached_source_mapping_datatype(analyzer, literal_mapping, source) == (
        ScalarDatatype.STRING,
        None,
    )


def test_check_param_mapping_prefers_a_qualified_source_display_name_on_fallback() -> None:
    source = Variable(name="SourceText", datatype=ScalarDatatype.STRING)
    target = Variable(name="TargetText", datatype=ScalarDatatype.IDENTSTRING)
    mapping = _mapping("SourceText.Field", "TargetText")
    analyzer = VariablesAnalyzer(
        _base_picture(localvariables=[source]),
        selected_issue_kinds={IssueKind.STRING_MAPPING_MISMATCH, IssueKind.MIN_MAX_MAPPING_MISMATCH},
    )

    contracts_module._check_param_mapping(analyzer, mapping, target, analyzer.root_env, None, ["Root"])

    assert [issue.kind for issue in analyzer.issues] == [IssueKind.STRING_MAPPING_MISMATCH]
    issue = cast(StringMappingMismatchIssue, analyzer.issues[0])
    assert issue.source_display_name == "SourceText.Field"

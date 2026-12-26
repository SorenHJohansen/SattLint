# pyright: reportPrivateUsage=false
from __future__ import annotations

from typing import cast

import pytest
from sattline_parser.ast import MappingSource, VarRef
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FrameModule,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)

from sattlint.analyzers.variables import VariableIssue, VariablesAnalyzer
from sattlint.analyzers.variables import _variables_submodules as variables_submodules_module
from sattlint.analyzers.variables._variables_effect_flow import MappingPropagation
from sattlint.resolution import ContextBuilder, ScopeContext
from sattlint.utils.casefolding import identifier_key
from tests.helpers.variable_test_support import hdr as _hdr
from tests.helpers.variable_test_support import ns as _ns


def _ignore_call(*args: object, **kwargs: object) -> None:
    """Accept and discard an analyzer callback."""


def _root_origin(*args: object, **kwargs: object) -> bool:
    """Every origin belongs to the root program."""
    return True


def _scope_context(
    *,
    env: dict[str, Variable] | None = None,
    module_path: list[str] | None = None,
    display_module_path: list[str] | None = None,
    current_library: str | None = None,
    current_file: str | None = None,
    parent_context: ScopeContext | None = None,
) -> ScopeContext:
    path = list(module_path or ["Root"])
    display = list(display_module_path or path)
    variables = list((env or {}).values())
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
        module = SingleModule(
            header=_hdr(path[-1]),
            moduledef=None,
            moduleparameters=[],
            localvariables=variables,
            submodules=[],
            modulecode=None,
            parametermappings=[],
        )
        for name in reversed(path[1:-1]):
            module = SingleModule(
                header=_hdr(name),
                moduledef=None,
                moduleparameters=[],
                localvariables=[],
                submodules=[module],
                modulecode=None,
                parametermappings=[],
            )
        base_picture = BasePicture(
            header=_hdr(path[0]),
            datatype_defs=[],
            moduletype_defs=[],
            localvariables=[],
            submodules=[module],
            modulecode=None,
            moduledef=None,
        )
        builder = ContextBuilder(base_picture)
        context = builder.build_for_basepicture()
        walked_path = [path[0]]
        current_module: SingleModule | None = module
        for index, segment in enumerate(path[1:], start=1):
            if current_module is None:
                raise RuntimeError("test context module chain is incomplete")
            walked_path.append(segment)
            context = builder.build_for_single(
                current_module,
                context,
                list(walked_path),
                display[: index + 1],
            )
            next_module = current_module.submodules[0] if current_module.submodules else None
            if next_module is not None and not isinstance(next_module, SingleModule):
                raise RuntimeError("test context module chain contains a non-single module")
            current_module = next_module
    return ScopeContext(
        session=context.session,
        primary=context._primary,
        fallback=context._fallback,
        module_path=path,
        display_module_path=display,
        current_library=current_library if current_library is not None else context.current_library,
        current_file=current_file if current_file is not None else context.current_file,
        parent_context=parent_context,
    )


class _UsageStub:
    def __init__(
        self,
        *,
        read: bool = False,
        written: bool = False,
        is_unused: bool = False,
        is_display_only: bool = False,
        is_read_only: bool = False,
        non_ui_read: bool = False,
        ui_read: bool = False,
        field_reads: dict[str, object] | None = None,
        field_writes: dict[str, object] | None = None,
    ) -> None:
        self.read = read
        self.written = written
        self.is_unused = is_unused
        self.is_display_only = is_display_only
        self.is_read_only = is_read_only
        self.non_ui_read = non_ui_read
        self.ui_read = ui_read
        self.field_reads = field_reads or {}
        self.field_writes = field_writes or {}


def test_submodule_mapping_and_display_helpers() -> None:
    assert variables_submodules_module._mapping_source_full_ref(_ns(source="Signal.Value")) == "Signal.Value"
    assert variables_submodules_module._mapping_source_full_ref(_ns(source=5)) is None

    assert variables_submodules_module._should_walk_submodule_path(_ns(limit_to_module_path=None), ["Root", "Child"])
    assert not variables_submodules_module._should_walk_submodule_path(
        _ns(limit_to_module_path=["Other"]), ["Root", "Child"]
    )

    parent_context = _scope_context(display_module_path=["Root"])
    frame = FrameModule(
        header=ModuleHeader(name="Frame", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduledef=None,
        modulecode=None,
        submodules=[],
    )
    inst = ModuleTypeInstance(
        header=ModuleHeader(name="Pump", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduletype_name="PumpType",
        parametermappings=[],
    )

    assert variables_submodules_module._display_path_for_child(_ns(), frame, parent_context) == [
        "Root",
        variables_submodules_module.decorate_segment("Frame", "FM"),
    ]
    assert variables_submodules_module._display_path_for_child(_ns(), inst, parent_context) == [
        "Root",
        variables_submodules_module.decorate_segment("Pump", "MT", moduletype_name="PumpType"),
    ]


def test_build_header_context_uses_the_parent_scope_as_fallback() -> None:
    analyzer = VariablesAnalyzer(BasePicture(header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))))
    child_context = analyzer.context_builder.build_for_basepicture()
    parent_context = _scope_context(
        module_path=["Other"],
        display_module_path=["Other"],
        current_library="ParentLib",
        current_file="Parent.s",
    )

    context = variables_submodules_module._build_header_context(
        child_context,
        parent_context,
        ["Root", "Child"],
        ["Root<BP>", "Child<SM>"],
    )

    assert context._fallback is parent_context._primary
    assert context.current_library == "ParentLib"
    assert context.current_file == "Parent.s"
    assert context.parent_context is parent_context


def test_frame_module_subtree_walks_code_in_the_frame_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    frame_scope = _scope_context(module_path=["Root", "Frame"], display_module_path=["Root", "Frame"])
    frame_calls: list[tuple[str, object, list[str]]] = []
    frame = FrameModule(
        header=ModuleHeader(name="Frame", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduledef=None,
        modulecode=None,
        submodules=[],
    )

    def _walk_moduledef(moduledef: object, context: object, path: list[str]) -> None:
        frame_calls.append(("def", context, path))

    def _walk_module_code(modulecode: object, context: object, path: list[str]) -> None:
        frame_calls.append(("code", context, path))

    def _walk_submodules(helper: object, children: object, context: object, path: list[str]) -> None:
        frame_calls.append(("subs", context, path))

    frame_helper = _ns(
        walk_moduledef=_walk_moduledef,
        walk_module_code=_walk_module_code,
        contexts_by_module_path={},
        moduletype_resolution_cache={},
    )
    monkeypatch.setattr(variables_submodules_module, "_walk_submodules", _walk_submodules)

    variables_submodules_module._walk_framemodule_subtree(
        frame_helper,
        frame,
        frame_scope,
        ["Root", "Frame"],
    )

    assert frame_calls == [
        ("def", frame_scope, ["Root", "Frame"]),
        ("code", frame_scope, ["Root", "Frame"]),
        ("subs", frame_scope, ["Root", "Frame"]),
    ]


def test_dependency_mapping_distinguishes_program_and_library_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    propagated: list[str | None] = []
    checked: list[tuple[list[str], str | None]] = []
    dependency_typedef = ModuleTypeDef(
        name="DependencyType",
        moduleparameters=[Variable(name="signal", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="DependencyType.s",
        origin_lib="AlphaUnitK",
    )
    child = ModuleTypeInstance(
        header=ModuleHeader(name="Dep", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduletype_name="DependencyType",
        parametermappings=[
            ParameterMapping(
                target=VarRef(name="signal"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=VarRef(name="ProgramVar"),
                source_literal=None,
            ),
            ParameterMapping(
                target=VarRef(name="signal"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=VarRef(name="ProgramVar.Field"),
                source_literal=None,
            ),
        ],
    )

    def _no_external_type(name: str) -> bool:
        return False

    def _not_root_origin(*args: object, **kwargs: object) -> bool:
        return False

    def _empty_env(*args: object, **kwargs: object) -> object:
        return _ns(env={})

    def _resolve_dependency(*args: object, **kwargs: object) -> ModuleTypeDef:
        return dependency_typedef

    def _record_propagation(helper: object, request: MappingPropagation) -> None:
        propagated.append(request.external_typename)

    def _record_mapping_check(
        child: object,
        parent_env: object,
        parent_context: list[str] | None = None,
        parent_path: list[str] | None = None,
        current_library: str | None = None,
    ) -> None:
        resolved_path = parent_path if parent_path is not None else parent_context
        assert resolved_path is not None
        checked.append((resolved_path, current_library))

    helper = _ns(
        is_external_typename=_no_external_type,
        bp=_ns(header=_ns(name="Root")),
        unavailable_libraries=set(),
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
        is_from_root_origin=_not_root_origin,
        check_param_mappings_for_type_instance=_record_mapping_check,
        context_builder=_ns(build_for_typedef=_empty_env),
        param_reads_by_typedef={},
        param_ui_reads_by_typedef={},
        param_non_ui_reads_by_typedef={},
        param_writes_by_typedef={},
        analyzing_typedefs=set(),
        analyze_typedef_with_context=_ignore_call,
        alias_links=[],
        contexts_by_module_path={},
        moduletype_resolution_cache={},
        _typedef_issue_scan_usage_already_recorded=False,
        _dependency_parameter_facts={},
    )
    neutral_context = _scope_context(
        env={"signal": dependency_typedef.moduleparameters[0]},
        module_path=["Root", "Dep"],
        current_library="AlphaUnitK",
        current_file="DependencyType.s",
    )
    parent_context = _scope_context(current_library="ProjectLib")

    def _walk_dependency_once(*_args: object, **_kwargs: object) -> ScopeContext:
        return neutral_context

    monkeypatch.setattr(variables_submodules_module, "walk_dependency_typedef_once", _walk_dependency_once)
    monkeypatch.setattr(variables_submodules_module, "resolve_moduletype_def_strict", _resolve_dependency)
    monkeypatch.setattr(variables_submodules_module, "_propagate_mapping_to_parent", _record_propagation)

    variables_submodules_module._walk_moduletype_instance_subtree(
        helper,
        child,
        parent_context,
        ["Root"],
        ["Root", "Dep"],
        ["Root", "Dep"],
    )

    assert checked == [(["Root", "Dep"], "AlphaUnitK")]
    assert propagated == [None, "DependencyType"]

    propagated.clear()
    helper.analyzed_target_is_library = True
    variables_submodules_module._walk_moduletype_instance_subtree(
        helper,
        child,
        parent_context,
        ["Root"],
        ["Root", "Dep"],
        ["Root", "Dep"],
    )

    assert propagated == ["DependencyType", "DependencyType"]


def test_submodule_lookup_and_duplication_helpers() -> None:
    env_var = Variable(name="Signal", datatype=ScalarDatatype.INTEGER)
    assert (
        variables_submodules_module._lookup_env_var_from_varname_dict(
            _ns(),
            _ns(var_name="Signal.Field"),
            {identifier_key("Signal"): env_var},
        )
        is None
    )
    assert (
        variables_submodules_module._lookup_env_var_from_varname_dict(
            _ns(),
            VarRef(name="Signal.Field"),
            {identifier_key("Signal"): env_var},
        )
        is env_var
    )
    assert (
        variables_submodules_module._lookup_env_var_from_varname_dict(_ns(), {}, {identifier_key("Signal"): env_var})
        is None
    )

    declared_type = DataType(
        name="DeclaredPayload",
        description=None,
        datecode=None,
        var_list=[Variable(name="Leaf", datatype=ScalarDatatype.INTEGER)],
    )
    issues: list[VariableIssue] = []
    variables_submodules_module._detect_datatype_duplications(
        _ns(
            bp=BasePicture(
                header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
                datatype_defs=[declared_type],
                moduletype_defs=[],
                localvariables=[
                    Variable(name="A", datatype="DeclaredPayload"),
                    Variable(name="B", datatype="DeclaredPayload"),
                    Variable(name="OnlyOne", datatype="ExternalPayload"),
                ],
                submodules=[],
                modulecode=None,
                moduledef=None,
            ),
            is_from_root_origin=_root_origin,
            append_issue=issues.append,
        )
    )

    assert issues == []


def test_walk_submodules_respects_limit_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    skipped_calls: list[str] = []
    walked_calls: list[str] = []
    frame = FrameModule(
        header=ModuleHeader(name="Frame", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduledef=None,
        modulecode=None,
        submodules=[],
    )

    def _build_frame_context(*args: object, **kwargs: object) -> ScopeContext:
        return _scope_context(module_path=["Root", "Frame"], display_module_path=["Root", "Frame"])

    def _skip_headers(*args: object, **kwargs: object) -> None:
        skipped_calls.append("headers")

    def _skip_frame(*args: object, **kwargs: object) -> None:
        skipped_calls.append("frame")

    def _walk_headers(*args: object, **kwargs: object) -> None:
        walked_calls.append("headers")

    def _walk_frame(*args: object, **kwargs: object) -> None:
        walked_calls.append("frame")

    walker = _ns(
        limit_to_module_path=["Elsewhere"],
        context_builder=_ns(build_for_frame=_build_frame_context),
    )
    parent_context = _scope_context()
    monkeypatch.setattr(variables_submodules_module, "_walk_submodule_headers", _skip_headers)
    monkeypatch.setattr(variables_submodules_module, "_walk_framemodule_subtree", _skip_frame)
    variables_submodules_module._walk_submodules(walker, [frame], parent_context, ["Root"])

    walker.limit_to_module_path = None
    monkeypatch.setattr(variables_submodules_module, "_walk_submodule_headers", _walk_headers)
    monkeypatch.setattr(variables_submodules_module, "_walk_framemodule_subtree", _walk_frame)
    variables_submodules_module._walk_submodules(walker, [frame], parent_context, ["Root"])

    assert skipped_calls == []
    assert walked_calls == ["headers", "frame"]


def test_missing_typedef_and_singlemodule_branch_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    propagate_calls: list[str | None] = []

    def _no_external_type(name: str) -> bool:
        return False

    def _empty_env(*args: object, **kwargs: object) -> object:
        return _ns(env={})

    def _raise_missing_typedef(*args: object, **kwargs: object) -> ModuleTypeDef:
        raise ValueError("missing")

    def _record_propagation(helper: object, request: MappingPropagation) -> None:
        propagate_calls.append(request.external_typename)

    helper = _ns(
        is_external_typename=_no_external_type,
        bp=_ns(),
        unavailable_libraries=set(),
        analyzed_target_is_library=True,
        include_dependency_moduletype_usage=False,
        is_from_root_origin=_root_origin,
        check_param_mappings_for_type_instance=_ignore_call,
        context_builder=_ns(build_for_typedef=_empty_env),
        param_reads_by_typedef={},
        param_ui_reads_by_typedef={},
        param_non_ui_reads_by_typedef={},
        param_writes_by_typedef={},
        analyzing_typedefs=set(),
        analyze_typedef_with_context=_ignore_call,
        alias_links=[],
        contexts_by_module_path={},
        moduletype_resolution_cache={},
    )
    monkeypatch.setattr(variables_submodules_module, "resolve_moduletype_def_strict", _raise_missing_typedef)
    monkeypatch.setattr(variables_submodules_module, "_propagate_mapping_to_parent", _record_propagation)

    external_child = ModuleTypeInstance(
        header=ModuleHeader(name="Ext", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduletype_name="MissingType",
        parametermappings=[
            ParameterMapping(
                target=VarRef(name="signal"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=VarRef(name="ProgramVar"),
                source_literal=None,
            )
        ],
    )
    variables_submodules_module._walk_moduletype_instance_subtree(
        helper,
        external_child,
        _scope_context(current_library="ProjectLib"),
        ["Root"],
        ["Root", "Ext"],
        ["Root", "Ext"],
    )

    alias_links: list[tuple[Variable, Variable, str]] = []
    single_input = Variable(name="Input", datatype=ScalarDatatype.INTEGER)

    def _build_single_env(*args: object, **kwargs: object) -> ScopeContext:
        return _scope_context(
            env={"input": single_input},
            module_path=["Root", "Single"],
            display_module_path=["Root", "Single"],
        )

    def _single_usage(variable: Variable) -> _UsageStub:
        return _UsageStub()

    single_helper = _ns(
        context_builder=_ns(build_for_single=_build_single_env),
        walk_moduledef=_ignore_call,
        walk_module_code=_ignore_call,
        get_usage=_single_usage,
        alias_links=alias_links,
        check_param_mappings_for_single=_ignore_call,
        contexts_by_module_path={},
        moduletype_resolution_cache={},
    )
    monkeypatch.setattr(variables_submodules_module, "_walk_submodules", _ignore_call)
    monkeypatch.setattr(variables_submodules_module, "_propagate_mapping_to_parent", _ignore_call)

    single = SingleModule(
        header=ModuleHeader(name="Single", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduledef=None,
        moduleparameters=[single_input],
        localvariables=[],
        submodules=[],
        modulecode=None,
        parametermappings=[
            ParameterMapping(
                # Deliberately a mapping-name dict rather than a variable reference.
                target=cast(VarRef, {"var_name": "Input"}),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=None,
                source_literal=None,
            )
        ],
    )
    variables_submodules_module._walk_singlemodule_subtree(
        single_helper,
        single,
        _scope_context(),
        ["Root"],
        ["Root", "Single"],
        ["Root", "Single"],
    )

    assert propagate_calls == ["MissingType"]
    assert alias_links == []


def test_moduletype_instance_unknown_to_the_context_builder_is_treated_as_external() -> None:
    analyzed: list[str] = []

    def _no_external_name(_name: str) -> bool:
        return False

    def _resolve_none(*_args: object, **_kwargs: object) -> None:
        return None

    def _record_analyzed(*_args: object, **_kwargs: object) -> None:
        analyzed.append("typedef")

    helper = _ns(
        is_external_typename=_no_external_name,
        context_builder=_ns(resolve_moduletype=_resolve_none),
        analyze_typedef_with_context=_record_analyzed,
        moduletype_resolution_cache={},
    )
    child = ModuleTypeInstance(
        header=ModuleHeader(name="Unknown", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduletype_name="AbsentType",
        parametermappings=[],
    )

    variables_submodules_module._walk_moduletype_instance_subtree(
        helper,
        child,
        _scope_context(),
        ["Root"],
        ["Root", "Unknown"],
        ["Root", "Unknown"],
    )

    assert analyzed == []


def test_internal_typedef_and_frame_duplication_branch_gaps(monkeypatch: pytest.MonkeyPatch) -> None:
    internal_typedef = ModuleTypeDef(
        name="InternalType",
        moduleparameters=[Variable(name="signal", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
        origin_lib="ProjectLib",
    )

    def _no_external_type(name: str) -> bool:
        return False

    internal_signal = internal_typedef.moduleparameters[0]

    def _internal_env(*args: object, **kwargs: object) -> ScopeContext:
        return _scope_context(
            env={identifier_key("signal"): internal_signal},
            module_path=["Root", "Int"],
            display_module_path=["Root", "Int"],
        )

    def _resolve_internal(*args: object, **kwargs: object) -> ModuleTypeDef:
        return internal_typedef

    internal_helper = _ns(
        is_external_typename=_no_external_type,
        bp=_ns(),
        unavailable_libraries=set(),
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
        is_from_root_origin=_root_origin,
        check_param_mappings_for_type_instance=_ignore_call,
        effect_flow_tracker=_ns(propagate_mapping_to_parent=_ignore_call),
        context_builder=_ns(build_for_typedef=_internal_env),
        param_reads_by_typedef={},
        param_ui_reads_by_typedef={},
        param_non_ui_reads_by_typedef={},
        param_writes_by_typedef={},
        analyzing_typedefs=set(),
        analyze_typedef_with_context=_ignore_call,
        alias_links=[],
        contexts_by_module_path={},
        moduletype_resolution_cache={},
    )
    monkeypatch.setattr(variables_submodules_module, "resolve_moduletype_def_strict", _resolve_internal)

    internal_child = ModuleTypeInstance(
        header=ModuleHeader(name="Int", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduletype_name="InternalType",
        parametermappings=[
            ParameterMapping(
                target=VarRef(name="signal"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=None,
                source_literal=None,
            )
        ],
    )
    variables_submodules_module._walk_moduletype_instance_subtree(
        internal_helper,
        internal_child,
        _scope_context(current_library="ProjectLib"),
        ["Root"],
        ["Root", "Int"],
        ["Root", "Int"],
    )

    frame_bp = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[
            FrameModule(
                header=ModuleHeader(name="Frame", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
                moduledef=None,
                modulecode=None,
                submodules=[
                    SingleModule(
                        header=ModuleHeader(name="Nested", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
                        moduledef=None,
                        moduleparameters=[Variable(name="Payload", datatype="ExternalPayload")],
                        localvariables=[],
                        submodules=[],
                        modulecode=None,
                        parametermappings=[],
                    )
                ],
            )
        ],
        modulecode=None,
        moduledef=None,
    )
    frame_issues: list[VariableIssue] = []
    variables_submodules_module._detect_datatype_duplications(
        _ns(
            bp=frame_bp,
            is_from_root_origin=_root_origin,
            append_issue=frame_issues.append,
        )
    )

    assert internal_helper.alias_links == []
    assert frame_issues == []


def test_missing_typedef_resolution_is_cached_for_the_next_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    propagate_calls: list[str | None] = []
    resolve_calls: list[str] = []

    def _no_external_type(name: str) -> bool:
        return False

    def _empty_env(*_args: object, **_kwargs: object) -> object:
        return _ns(env={})

    def _raise_missing_typedef(*_args: object, **kwargs: object) -> ModuleTypeDef:
        resolve_calls.append(str(kwargs.get("moduletype_name", "")))
        raise ValueError("missing")

    def _record_propagation(_helper: object, request: MappingPropagation) -> None:
        propagate_calls.append(request.external_typename)

    helper = _ns(
        is_external_typename=_no_external_type,
        bp=_ns(),
        unavailable_libraries=set(),
        analyzed_target_is_library=False,
        include_dependency_moduletype_usage=False,
        is_from_root_origin=_root_origin,
        check_param_mappings_for_type_instance=_ignore_call,
        context_builder=_ns(build_for_typedef=_empty_env),
        param_reads_by_typedef={},
        param_ui_reads_by_typedef={},
        param_non_ui_reads_by_typedef={},
        param_writes_by_typedef={},
        analyzing_typedefs=set(),
        analyze_typedef_with_context=_ignore_call,
        alias_links=[],
        contexts_by_module_path={},
        moduletype_resolution_cache={},
    )
    monkeypatch.setattr(variables_submodules_module, "resolve_moduletype_def_strict", _raise_missing_typedef)
    monkeypatch.setattr(variables_submodules_module, "_propagate_mapping_to_parent", _record_propagation)

    child = ModuleTypeInstance(
        header=ModuleHeader(name="Ext", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        moduletype_name="MissingType",
        parametermappings=[
            ParameterMapping(
                target=VarRef(name="signal"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=VarRef(name="ProgramVar"),
                source_literal=None,
            )
        ],
    )
    parent_context = _scope_context(current_library="ProjectLib", current_file="Root.s")
    variables_submodules_module._walk_moduletype_instance_subtree(
        helper,
        child,
        parent_context,
        ["Root"],
        ["Root", "Ext"],
        ["Root", "Ext"],
    )
    variables_submodules_module._walk_moduletype_instance_subtree(
        helper,
        child,
        parent_context,
        ["Root"],
        ["Root", "Ext"],
        ["Root", "Ext"],
    )

    assert len(resolve_calls) == 1
    assert propagate_calls == ["MissingType", "MissingType"]

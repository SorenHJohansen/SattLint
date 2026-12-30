# pyright: reportPrivateUsage=false
from __future__ import annotations

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import VarRef

from sattlint.resolution import ContextBuilder, ScopeContext, SemanticSession
from sattlint.utils.casefolding import identifier_key


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _builder(base_picture: BasePicture) -> tuple[ContextBuilder, list[object]]:
    issues: list[object] = []
    return (
        ContextBuilder(
            base_picture=base_picture,
            issues=issues,
            global_lookup_fn=lambda _name: None,
        ),
        issues,
    )


def test_build_for_single_skips_empty_non_global_sources() -> None:
    module = SingleModule(
        header=_hdr("Worker"),
        moduledef=None,
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        modulecode=None,
        parametermappings=[
            ParameterMapping(
                target=VarRef(name="Input"),
                source_type=MappingSource.VALUE,
                is_duration=False,
                is_source_global=False,
                source=None,
                source_literal=None,
            )
        ],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[Variable(name="Outer", datatype=ScalarDatatype.INTEGER)],
        submodules=[module],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()

    context = builder.build_for_single(
        module,
        parent_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<SM>"],
    )

    assert context.param_mappings == {}
    assert issues == []


def test_build_for_basepicture_registers_moduleparameters() -> None:
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Local", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)

    context = builder.build_for_basepicture()

    parameter, _field_path, _decl_path, _display = context.resolve_variable("Input")
    local, _local_field, _local_decl, _local_display = context.resolve_variable("Local")
    assert parameter is not None and parameter.name == "Input"
    assert local is not None and local.name == "Local"
    assert context.moduleparameter_keys == {identifier_key("Input")}
    assert issues == []


def test_build_for_typedef_without_parent_context_skips_source_resolution() -> None:
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[
            ParameterMapping(
                target=VarRef(name="Input"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=VarRef(name="Outer"),
                source_literal=None,
            )
        ],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[moduletype],
        localvariables=[],
        submodules=[instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, issues = _builder(base_picture)

    context = builder.build_for_typedef(
        moduletype,
        instance,
        parent_context=None,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
    )

    assert context.param_mappings == {}
    assert issues == []


def test_build_for_typedef_uses_typedef_library_for_instance_context() -> None:
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
        origin_lib="TypeLib",
    )
    instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[moduletype],
        localvariables=[],
        submodules=[instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
        origin_lib="ParentLib",
    )
    builder, issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()

    context = builder.build_for_typedef(
        moduletype,
        instance,
        parent_context=parent_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
    )

    assert context.current_library == "TypeLib"
    assert issues == []


def test_build_for_typedef_falls_back_to_parent_library_when_typedef_has_none() -> None:
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[moduletype],
        localvariables=[],
        submodules=[instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
        origin_lib="ParentLib",
    )
    builder, _issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()

    context = builder.build_for_typedef(
        moduletype,
        instance,
        parent_context=parent_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
    )

    assert context.current_library == "ParentLib"


def test_build_for_basepicture_uses_explicit_root_library() -> None:
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[Variable(name="Outer", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder = ContextBuilder(
        base_picture=base_picture,
        issues=[],
        global_lookup_fn=lambda _name: None,
        root_library="ProjectLib",
    )

    context = builder.build_for_basepicture()

    assert context.current_library == "ProjectLib"


def test_build_for_typedef_reuses_cached_template_for_equivalent_mappings() -> None:
    outer = Variable(name="Outer", datatype=ScalarDatatype.INTEGER)
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Buffer", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[
            ParameterMapping(
                target=VarRef(name="Input"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=VarRef(name="Outer"),
                source_literal=None,
            )
        ],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[moduletype],
        localvariables=[outer],
        submodules=[instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()
    parent_context.current_library = "ProjectLib"

    first = builder.build_for_typedef(
        moduletype,
        instance,
        parent_context=parent_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
    )
    second = builder.build_for_typedef(
        moduletype,
        instance,
        parent_context=parent_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
    )

    assert first.env is second.env
    assert first.param_mappings is second.param_mappings
    assert first.param_mappings[identifier_key("Input")][0] is outer
    assert issues == []


def test_resolve_variable_in_scope_uses_parent_scope_context() -> None:
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[
            ModuleTypeDef(
                name="WorkerType",
                moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
                localvariables=[Variable(name="Inner", datatype=ScalarDatatype.INTEGER)],
                submodules=[],
                moduledef=None,
                modulecode=None,
            )
        ],
        localvariables=[Variable(name="Outer", datatype=ScalarDatatype.INTEGER)],
        submodules=[
            SingleModule(
                header=_hdr("Parent"),
                moduleparameters=[Variable(name="ParentValue", datatype=ScalarDatatype.INTEGER)],
                localvariables=[],
                submodules=[
                    ModuleTypeInstance(
                        header=_hdr("Worker"),
                        moduletype_name="WorkerType",
                        parametermappings=[],
                    )
                ],
                moduledef=None,
                modulecode=None,
                parametermappings=[],
            )
        ],
        modulecode=None,
        moduledef=None,
    )

    assert (
        ContextBuilder.resolve_variable_in_scope(base_picture, ["Root", "Parent", "Worker"], "ParentValue") is not None
    )
    assert ContextBuilder.resolve_variable_in_scope(base_picture, ["Root", "Parent", "Worker"], "Outer") is not None
    assert ContextBuilder.resolve_variable_in_scope(base_picture, ["Root", "Parent", "Worker"], "Missing") is None


def _mapping(
    target: str,
    source: str | None,
    *,
    source_type: MappingSource = MappingSource.VARIABLE,
    is_source_global: bool = False,
) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(name=target),
        source_type=source_type,
        is_duration=False,
        is_source_global=is_source_global,
        source=None if source is None else VarRef(name=source),
        source_literal=None,
    )


def test_build_for_frame_registers_declarations_and_shares_the_parent_scope() -> None:
    frame = FrameModule(
        header=_hdr("Area"),
        moduleparameters=[Variable(name="Setpoint", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Actual", datatype=ScalarDatatype.BOOLEAN)],
        submodules=[],
        moduledef=None,
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[Variable(name="Outer", datatype=ScalarDatatype.INTEGER)],
        submodules=[frame],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()

    context = builder.build_for_frame(
        frame,
        parent_context,
        module_path=["Root", "Area"],
        display_module_path=["Root<BP>", "Area<FM>"],
    )

    assert context.env == {
        identifier_key("Setpoint"): frame.moduleparameters[0],
        identifier_key("Actual"): frame.localvariables[0],
    }
    assert context.moduleparameter_keys == {identifier_key("Setpoint")}
    assert context.param_mappings == {}
    assert context.parent_context is parent_context
    assert context.current_library == parent_context.current_library
    assert context.current_file == parent_context.current_file

    assert issues == []


def test_resolve_variable_in_scope_handles_empty_name_root_lookup_and_missing_child() -> None:
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[Variable(name="RootVar", datatype=ScalarDatatype.INTEGER)],
        submodules=[SingleModule(header=_hdr("Child"), moduledef=None)],
        modulecode=None,
        moduledef=None,
    )

    assert ContextBuilder.resolve_variable_in_scope(base_picture, [], "") is None
    assert ContextBuilder.resolve_variable_in_scope(base_picture, [], "RootVar") is base_picture.localvariables[0]
    # A path that does not repeat the BasePicture name still resolves at the root.
    assert (
        ContextBuilder.resolve_variable_in_scope(base_picture, ["Child"], "RootVar") is base_picture.localvariables[0]
    )
    # A missing intermediate module ends the lookup instead of falling back.
    assert ContextBuilder.resolve_variable_in_scope(base_picture, ["Root", "Ghost", "Leaf"], "RootVar") is None


def test_resolve_variable_in_scope_descends_through_a_frame_into_a_moduletype() -> None:
    worker_type = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[Variable(name="WorkerParam", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="WorkerLocal", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_lib="TypeLib",
        origin_file="Root.s",
    )
    worker = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[],
    )
    frame = FrameModule(
        header=_hdr("Area"),
        moduleparameters=[Variable(name="FrameParam", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="FrameLocal", datatype=ScalarDatatype.INTEGER)],
        submodules=[worker],
        moduledef=None,
    )
    decoy = SingleModule(
        header=_hdr("Decoy"),
        localvariables=[Variable(name="DecoyLocal", datatype=ScalarDatatype.INTEGER)],
        moduledef=None,
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[worker_type],
        localvariables=[Variable(name="RootVar", datatype=ScalarDatatype.INTEGER)],
        submodules=[decoy, frame],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    path = ["Root", "Area", "Worker", "Leaf"]

    assert ContextBuilder.resolve_variable_in_scope(base_picture, path, "WorkerLocal") is worker_type.localvariables[0]
    assert (
        ContextBuilder.resolve_variable_in_scope(base_picture, path, "WorkerParam") is worker_type.moduleparameters[0]
    )
    # A frame segment only routes the walk; it does not open its declarations.
    assert ContextBuilder.resolve_variable_in_scope(base_picture, path, "FrameLocal") is None
    assert ContextBuilder.resolve_variable_in_scope(base_picture, path, "RootVar") is base_picture.localvariables[0]


def test_resolve_variable_in_scope_returns_none_when_an_instance_type_is_unknown() -> None:
    unknown = ModuleTypeInstance(
        header=_hdr("Ghost"),
        moduletype_name="MissingType",
        parametermappings=[],
    )
    holder = SingleModule(header=_hdr("Holder"), submodules=[unknown], moduledef=None)
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[Variable(name="RootVar", datatype=ScalarDatatype.INTEGER)],
        submodules=[holder],
        modulecode=None,
        moduledef=None,
    )

    assert (
        ContextBuilder.resolve_variable_in_scope(base_picture, ["Root", "Holder", "Ghost", "Leaf"], "RootVar") is None
    )


def test_build_for_single_skips_mappings_it_cannot_resolve() -> None:
    outer = Variable(name="Outer", datatype=ScalarDatatype.INTEGER)
    module = SingleModule(
        header=_hdr("Worker"),
        moduleparameters=[
            Variable(name="Input", datatype=ScalarDatatype.INTEGER),
            Variable(name="GlobalInput", datatype=ScalarDatatype.INTEGER),
            Variable(name="NoneSource", datatype=ScalarDatatype.INTEGER),
            Variable(name="MissingSource", datatype=ScalarDatatype.INTEGER),
        ],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
        parametermappings=[
            _mapping("", "Outer"),
            _mapping("Undeclared", "Outer"),
            _mapping("GlobalInput", "Outer", is_source_global=True),
            _mapping("NoneSource", None),
            _mapping("MissingSource", "Absent"),
            _mapping("Input", "Outer"),
        ],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[outer],
        submodules=[module],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()

    context = builder.build_for_single(
        module,
        parent_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<SM>"],
    )

    assert list(context.param_mappings) == [identifier_key("Input")]
    assert context.param_mappings[identifier_key("Input")][0] is outer
    assert issues == []


def test_build_for_typedef_skips_mappings_the_template_cannot_resolve() -> None:
    outer = Variable(name="Outer", datatype=ScalarDatatype.INTEGER)
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[
            Variable(name="Input", datatype=ScalarDatatype.INTEGER),
            Variable(name="GlobalInput", datatype=ScalarDatatype.INTEGER),
            Variable(name="BlankSource", datatype=ScalarDatatype.INTEGER),
            Variable(name="MissingSource", datatype=ScalarDatatype.INTEGER),
        ],
        localvariables=[Variable(name="Buffer", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[
            _mapping("", "Outer"),
            _mapping("Undeclared", "Outer"),
            _mapping("GlobalInput", "Outer", is_source_global=True),
            _mapping("BlankSource", ""),
            _mapping("MissingSource", "Absent"),
            _mapping("Input", "Outer"),
        ],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[moduletype],
        localvariables=[outer],
        submodules=[instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()

    context = builder.build_for_typedef(
        moduletype,
        instance,
        parent_context=parent_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
    )

    assert set(context.env) == {
        identifier_key("Input"),
        identifier_key("GlobalInput"),
        identifier_key("BlankSource"),
        identifier_key("MissingSource"),
        identifier_key("Buffer"),
    }
    assert set(context.param_mappings) == {identifier_key("Input"), identifier_key("GlobalInput")}
    assert context.param_mappings[identifier_key("Input")][0] is outer
    assert context.param_mappings[identifier_key("GlobalInput")][0] is outer
    assert issues == []


def test_typedef_context_shares_static_env_across_parent_scopes() -> None:
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Buffer", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    worker_a = ModuleTypeInstance(header=_hdr("Worker"), moduletype_name="WorkerType", parametermappings=[])
    worker_b = ModuleTypeInstance(header=_hdr("Worker"), moduletype_name="WorkerType", parametermappings=[])
    holder_a = SingleModule(header=_hdr("A"), moduledef=None, submodules=[worker_a])
    holder_b = SingleModule(header=_hdr("B"), moduledef=None, submodules=[worker_b])
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[moduletype],
        localvariables=[],
        submodules=[holder_a, holder_b],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, issues = _builder(base_picture)
    root_context = builder.build_for_basepicture()
    parent_a = builder.build_for_single(
        holder_a,
        root_context,
        ["Root", "A"],
        ["Root<BP>", "A<SM>"],
    )
    parent_b = builder.build_for_single(
        holder_b,
        root_context,
        ["Root", "B"],
        ["Root<BP>", "B<SM>"],
    )

    first = builder.build_for_typedef(
        moduletype,
        worker_a,
        parent_context=parent_a,
        module_path=["Root", "A", "Worker"],
        display_module_path=["Root<BP>", "A<SM>", "Worker<MT:WorkerType>"],
    )
    second = builder.build_for_typedef(
        moduletype,
        worker_b,
        parent_context=parent_b,
        module_path=["Root", "B", "Worker"],
        display_module_path=["Root<BP>", "B<SM>", "Worker<MT:WorkerType>"],
    )

    assert first.env is second.env
    assert first.param_mappings == {}
    assert second.param_mappings == {}
    assert first.module_path_tuple == ("Root", "A", "Worker")
    assert issues == []


def test_moduletype_body_paths_reuse_parser_scopes_without_synthetic_sessions(  # noqa: PLR0915
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _var(name: str) -> Variable:
        return Variable(name=name, datatype=ScalarDatatype.INTEGER)

    inner_child = SingleModule(
        header=_hdr("InnerChild"),
        moduledef=None,
        localvariables=[_var("InnerChildLocal")],
    )
    inner_type = ModuleTypeDef(
        name="InnerType",
        moduleparameters=[_var("InnerInput")],
        localvariables=[_var("InnerLocal")],
        submodules=[inner_child],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    inner_instance = ModuleTypeInstance(
        header=_hdr("InnerInstance"),
        moduletype_name="InnerType",
        parametermappings=[],
    )
    grandchild = SingleModule(
        header=_hdr("Grandchild"),
        moduledef=None,
        localvariables=[_var("GrandchildLocal")],
    )
    child = SingleModule(
        header=_hdr("Child"),
        moduledef=None,
        localvariables=[_var("ChildLocal")],
        submodules=[grandchild],
    )
    in_frame = SingleModule(
        header=_hdr("InFrame"),
        moduledef=None,
        localvariables=[_var("InFrameLocal")],
    )
    frame = FrameModule(
        header=_hdr("Area"),
        moduleparameters=[_var("AreaInput")],
        localvariables=[_var("AreaLocal")],
        submodules=[in_frame],
    )
    worker_type = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[_var("WorkerInput")],
        localvariables=[_var("WorkerLocal")],
        submodules=[child, frame, inner_instance],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    worker_instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[
            ParameterMapping(
                target=VarRef(name="WorkerInput"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=VarRef(name="Outer"),
                source_literal=None,
            )
        ],
    )
    outer = Variable(name="Outer", datatype=ScalarDatatype.INTEGER)
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[worker_type, inner_type],
        localvariables=[outer],
        submodules=[worker_instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, _issues = _builder(base_picture)
    session = builder.session

    build_from_picture_calls = 0
    original_build_from_picture = SemanticSession._build_from_picture

    def _counting_build_from_picture(self: SemanticSession) -> None:
        nonlocal build_from_picture_calls
        build_from_picture_calls += 1
        original_build_from_picture(self)

    monkeypatch.setattr(SemanticSession, "_build_from_picture", _counting_build_from_picture)
    base_context = builder.build_for_basepicture()
    worker_context = builder.build_for_typedef(
        worker_type,
        worker_instance,
        base_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
    )
    child_context = builder.build_for_single(
        child,
        worker_context,
        ["Root", "Worker", "Child"],
        ["Root<BP>", "Worker<MT:WorkerType>", "Child<SM>"],
    )
    grandchild_context = builder.build_for_single(
        grandchild,
        child_context,
        ["Root", "Worker", "Child", "Grandchild"],
        ["Root<BP>", "Worker<MT:WorkerType>", "Child<SM>", "Grandchild<SM>"],
    )
    frame_context = builder.build_for_frame(
        frame,
        worker_context,
        ["Root", "Worker", "Area"],
        ["Root<BP>", "Worker<MT:WorkerType>", "Area<FM>"],
    )
    in_frame_context = builder.build_for_single(
        in_frame,
        frame_context,
        ["Root", "Worker", "Area", "InFrame"],
        ["Root<BP>", "Worker<MT:WorkerType>", "Area<FM>", "InFrame<SM>"],
    )
    inner_context = builder.build_for_typedef(
        inner_type,
        inner_instance,
        worker_context,
        module_path=["Root", "Worker", "InnerInstance"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>", "InnerInstance<MT:InnerType>"],
    )
    inner_child_context = builder.build_for_single(
        inner_child,
        inner_context,
        ["Root", "Worker", "InnerInstance", "InnerChild"],
        ["Root<BP>", "Worker<MT:WorkerType>", "InnerInstance<MT:InnerType>", "InnerChild<SM>"],
    )

    assert build_from_picture_calls == 0
    contexts = (
        worker_context,
        child_context,
        grandchild_context,
        frame_context,
        in_frame_context,
        inner_context,
        inner_child_context,
    )
    assert all(context.session is session for context in contexts)
    child_primary = child_context._primary
    grandchild_primary = grandchild_context._primary
    frame_primary = frame_context._primary
    in_frame_primary = in_frame_context._primary
    inner_primary = inner_context._primary
    inner_child_primary = inner_child_context._primary
    assert child_primary is not None
    assert grandchild_primary is not None
    assert frame_primary is not None
    assert in_frame_primary is not None
    assert inner_primary is not None
    assert inner_child_primary is not None
    assert child_primary.kind.value == "single_module"
    assert child_primary.module_path == ("WorkerType", "Child")
    assert grandchild_primary.module_path == ("WorkerType", "Child", "Grandchild")
    assert frame_primary.module_path == ("WorkerType", "Area")
    assert in_frame_primary.module_path == ("WorkerType", "Area", "InFrame")
    assert inner_primary.kind.value == "module_type_instance"
    assert inner_primary.module_path == ("WorkerType", "InnerInstance")
    assert inner_child_primary.kind.value == "single_module"
    assert inner_child_primary.module_path == ("InnerType", "InnerChild")

    child_local, field, decl_path, display_path = child_context.resolve_variable("ChildLocal")
    assert child_local is child.localvariables[0]
    assert field == ""
    assert decl_path == ["Root", "Worker", "Child"]
    assert display_path == ["Root<BP>", "Worker<MT:WorkerType>", "Child<SM>"]
    worker_local, worker_field, worker_decl_path, worker_display_path = child_context.resolve_variable("WorkerLocal")
    assert worker_local is worker_type.localvariables[0]
    assert worker_field == ""
    assert worker_decl_path == ["Root", "Worker"]
    assert worker_display_path == ["Root<BP>", "Worker<MT:WorkerType>"]
    grandchild_local = grandchild_context.resolve_variable("GrandchildLocal")[0]
    assert grandchild_local is grandchild.localvariables[0]
    inner_child_local = inner_child_context.resolve_variable("InnerChildLocal")[0]
    assert inner_child_local is inner_child.localvariables[0]
    assert worker_context.resolve_variable("WorkerInput")[0] is outer
    assert inner_context.resolve_variable("InnerInput")[0] is not None


def test_a_missing_parser_scope_fails_loudly() -> None:
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    detached = SingleModule(
        header=_hdr("Detached"),
        moduledef=None,
        localvariables=[Variable(name="DetachedLocal", datatype=ScalarDatatype.INTEGER)],
    )
    builder, _issues = _builder(base_picture)
    root_context = builder.build_for_basepicture()

    with pytest.raises(RuntimeError, match="parser scope missing for single module 'Detached'"):
        builder.build_for_single(
            detached,
            root_context,
            ["Root", "Detached"],
            ["Root<BP>", "Detached<SM>"],
        )


def test_typedef_fallback_keeps_the_declaration_when_a_field_resolution_is_unproven() -> None:
    list_variable = Variable(name="List", datatype="UnknownRecordType")
    worker_type = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[],
        localvariables=[list_variable],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    worker_instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[worker_type],
        localvariables=[],
        submodules=[worker_instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, _issues = _builder(base_picture)
    base_context = builder.build_for_basepicture()
    context = builder.build_for_typedef(
        worker_type,
        worker_instance,
        base_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
    )

    variable, field, decl_path, display_path = context.resolve_variable("List.StopTime")

    assert variable is list_variable
    assert field == "StopTime"
    assert decl_path == ["Root", "Worker"]
    assert display_path == ["Root<BP>", "Worker<MT:WorkerType>"]


def test_missing_parser_scopes_fail_loudly_for_frame_and_instance_modules() -> None:
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    detached_frame = FrameModule(header=_hdr("DetachedFrame"), moduledef=None)
    detached_instance = ModuleTypeInstance(
        header=_hdr("DetachedInstance"),
        moduletype_name="MissingType",
        parametermappings=[],
    )
    builder, _issues = _builder(base_picture)
    root_context = builder.build_for_basepicture()

    with pytest.raises(RuntimeError, match="parser scope missing for frame module 'DetachedFrame'"):
        builder.build_for_frame(
            detached_frame,
            root_context,
            ["Root", "DetachedFrame"],
            ["Root<BP>", "DetachedFrame<FM>"],
        )
    with pytest.raises(RuntimeError, match="parser scope missing for module type instance 'DetachedInstance'"):
        builder.build_for_unresolved_instance(
            detached_instance,
            root_context,
            ["Root", "DetachedInstance"],
            ["Root<BP>", "DetachedInstance<MT:MissingType>"],
        )


def test_build_for_typedef_without_a_parent_or_scope_fails_loudly() -> None:
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[moduletype],
        localvariables=[],
        submodules=[instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, _issues = _builder(base_picture)

    with pytest.raises(RuntimeError, match="parser scope missing for module type instance 'Worker'"):
        builder.build_for_typedef(moduletype, instance)


def test_build_for_single_finds_a_child_scope_in_the_parent_session() -> None:
    child = SingleModule(
        header=_hdr("Child"),
        moduledef=None,
        localvariables=[Variable(name="Local", datatype=ScalarDatatype.INTEGER)],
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
    parent_builder, _parent_issues = _builder(base_picture)
    parent_context = parent_builder.build_for_basepicture()
    other_builder, _other_issues = _builder(base_picture)

    context = other_builder.build_for_single(
        child,
        parent_context,
        module_path=["Root", "StalePath"],
        display_module_path=["Root<BP>", "Child<SM>"],
    )

    assert context.session is parent_builder.session
    assert context._primary.kind.value == "single_module"
    assert context._primary is not parent_context._primary


def test_build_for_single_resolves_deep_scope_inside_dependency_moduletype() -> None:
    """A SingleModule nested inside frames within a dependency moduletype.

    Dependency-owned moduletypes (from libraries) get their instance contexts
    from ``build_dependency_instance_context``, which sets primary=module_type
    and fallback=None. Repathed frame contexts (``with_path``) inherit those
    scopes with owns_lexical_scopes=False. ``build_for_single`` must walk up
    to the owning expansion point and resolve the scope at the full
    moduletype-relative path, not just the immediate child name.
    """

    def _var(name: str) -> Variable:
        return Variable(name=name, datatype=ScalarDatatype.INTEGER)

    leaf = SingleModule(
        header=_hdr("Leaf"),
        moduledef=None,
        localvariables=[_var("LeafLocal")],
    )
    inner_frame = FrameModule(
        header=_hdr("Inner"),
        moduleparameters=[],
        localvariables=[],
        submodules=[leaf],
        moduledef=None,
    )
    outer_frame = FrameModule(
        header=_hdr("Outer"),
        moduleparameters=[],
        localvariables=[],
        submodules=[inner_frame],
        moduledef=None,
    )
    worker_type = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[],
        localvariables=[_var("WorkerLocal")],
        submodules=[outer_frame],
        moduledef=None,
        modulecode=None,
        origin_file="Lib.s",
        origin_lib="TypeLib",
    )
    worker_instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[worker_type],
        localvariables=[],
        submodules=[worker_instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, _issues = _builder(base_picture)
    root_context = builder.build_for_basepicture()

    # Simulate build_dependency_instance_context: primary=moduletype scope,
    # fallback=None, parent_context=root, owns_lexical_scopes=True.
    moduletype_scope = builder.session.scope_for_moduletype(worker_type)
    neutral_context = builder.build_typedef_declaration(
        worker_type,
        ["Root", "TypeDef:WorkerType"],
        ["Root<BP>", "TypeDef:WorkerType<TD>"],
    )
    instance_context = ScopeContext(
        session=neutral_context.session,
        primary=neutral_context._primary,
        fallback=neutral_context._fallback,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
        current_library=neutral_context.current_library,
        current_file=neutral_context.current_file,
        parent_context=root_context,
    )
    assert instance_context._primary.kind.value == "module_type"
    assert instance_context._fallback is None
    assert instance_context._owns_lexical_scopes is True

    # Simulate repath_context for the intermediate frames (with_path, owns=False).
    outer_context = instance_context.with_path(
        ["Root", "Worker", "Outer"],
        ["Root<BP>", "Worker<MT:WorkerType>", "Outer<FM>"],
    )
    inner_context = outer_context.with_path(
        ["Root", "Worker", "Outer", "Inner"],
        ["Root<BP>", "Worker<MT:WorkerType>", "Outer<FM>", "Inner<FM>"],
    )
    assert inner_context._owns_lexical_scopes is False
    assert inner_context._primary is moduletype_scope

    # build_for_single must resolve Leaf at ('WorkerType', 'Outer', 'Inner', 'Leaf').
    leaf_context = builder.build_for_single(
        leaf,
        inner_context,
        ["Root", "Worker", "Outer", "Inner", "Leaf"],
        ["Root<BP>", "Worker<MT:WorkerType>", "Outer<FM>", "Inner<FM>", "Leaf<SM>"],
    )

    assert leaf_context._primary.kind.value == "single_module"
    assert leaf_context._primary.module_path == ("WorkerType", "Outer", "Inner", "Leaf")
    leaf_local = leaf_context.resolve_variable("LeafLocal")[0]
    assert leaf_local is leaf.localvariables[0]


def test_resolve_scope_in_moduletype_expansion_typedef_shape_and_edge_paths() -> None:
    """Cover the typedef context shape and early-return paths in the expansion resolver.

    The typedef context (build_for_typedef) sets primary=module_type_instance and
    fallback=module_type. This exercises the ``moduletype_scope = fallback`` branch
    plus the three early-return paths: path too short, scope missing, and wrong kind.
    """
    leaf = SingleModule(header=_hdr("Leaf"), moduledef=None, localvariables=[])
    frame = FrameModule(header=_hdr("Frame"), moduledef=None, submodules=[leaf])
    worker_type = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[],
        localvariables=[],
        submodules=[frame],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    worker_instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[worker_type],
        localvariables=[],
        submodules=[worker_instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, _issues = _builder(base_picture)
    root_context = builder.build_for_basepicture()
    typedef_context = builder.build_for_typedef(
        worker_type,
        worker_instance,
        root_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
    )
    assert typedef_context._primary.kind.value == "module_type_instance"
    assert typedef_context._fallback is not None
    assert typedef_context._fallback.kind.value == "module_type"

    # Line 1264: primary=module_type_instance + fallback=module_type
    # means moduletype_scope = fallback. Successful deep resolution.
    scope, moduletype_scope, _ = builder._resolve_scope_in_moduletype_expansion(
        typedef_context,
        ["Root", "Worker", "Frame", "Leaf"],
        "single_module",
    )
    assert scope is not None
    assert scope.kind.value == "single_module"
    assert moduletype_scope is typedef_context._fallback

    # Line 1270: len(module_path) <= ancestor_depth (2 <= 2).
    scope, moduletype_scope, _ = builder._resolve_scope_in_moduletype_expansion(
        typedef_context,
        ["Root", "Worker"],
        "module_type_instance",
    )
    assert scope is None
    assert moduletype_scope is None

    # Line 1276: backend scope lookup returns None (nonexistent child).
    scope, moduletype_scope, _ = builder._resolve_scope_in_moduletype_expansion(
        typedef_context,
        ["Root", "Worker", "Missing"],
        "single_module",
    )
    assert scope is None
    assert moduletype_scope is None

    # Line 1276: backend scope exists but kind does not match (frame, not single).
    scope, moduletype_scope, _ = builder._resolve_scope_in_moduletype_expansion(
        typedef_context,
        ["Root", "Worker", "Frame"],
        "single_module",
    )
    assert scope is None
    assert moduletype_scope is None


def test_build_for_unresolved_instance_resolves_nested_instance_in_moduletype() -> None:
    """build_for_unresolved_instance resolves a nested instance through expansion.

    When a ModuleTypeInstance sits inside a frame within a moduletype, the parser
    does not expand it inline. build_for_unresolved_instance must walk up to the
    typedef expansion point and resolve the instance scope in the moduletype's own
    scope graph, covering the resolved-is-not-None path at lines 1438-1440.
    """
    inner_type = ModuleTypeDef(
        name="InnerType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    inner_instance = ModuleTypeInstance(
        header=_hdr("Inner"),
        moduletype_name="InnerType",
        parametermappings=[],
    )
    frame = FrameModule(header=_hdr("F"), moduledef=None, submodules=[inner_instance])
    outer_type = ModuleTypeDef(
        name="OuterType",
        moduleparameters=[],
        localvariables=[],
        submodules=[frame],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    outer_instance = ModuleTypeInstance(
        header=_hdr("Outer"),
        moduletype_name="OuterType",
        parametermappings=[],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[inner_type, outer_type],
        localvariables=[],
        submodules=[outer_instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, _issues = _builder(base_picture)
    root_context = builder.build_for_basepicture()
    outer_typedef_context = builder.build_for_typedef(
        outer_type,
        outer_instance,
        root_context,
        module_path=["Root", "Outer"],
        display_module_path=["Root<BP>", "Outer<MT:OuterType>"],
    )
    frame_context = outer_typedef_context.with_path(
        ["Root", "Outer", "F"],
        ["Root<BP>", "Outer<MT:OuterType>", "F<FM>"],
    )
    assert frame_context._owns_lexical_scopes is False

    result = builder.build_for_unresolved_instance(
        inner_instance,
        frame_context,
        ["Root", "Outer", "F", "Inner"],
        ["Root<BP>", "Outer<MT:OuterType>", "F<FM>", "Inner<MT:InnerType>"],
    )
    assert result._primary.kind.value == "module_type_instance"


def test_build_for_typedef_resolves_nested_instance_in_moduletype() -> None:
    """build_for_typedef calls the expansion resolver for nested instances.

    When both scope_at_logical and _find_child_scope fail for a nested instance,
    build_for_typedef falls through to _resolve_scope_in_moduletype_expansion.
    Covers lines 1495-1502 including both outcomes of the resolved check.
    """
    inner_type = ModuleTypeDef(
        name="InnerType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    inner_instance = ModuleTypeInstance(
        header=_hdr("Inner"),
        moduletype_name="InnerType",
        parametermappings=[],
    )
    frame = FrameModule(header=_hdr("F"), moduledef=None, submodules=[inner_instance])
    outer_type = ModuleTypeDef(
        name="OuterType",
        moduleparameters=[],
        localvariables=[],
        submodules=[frame],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    outer_instance = ModuleTypeInstance(
        header=_hdr("Outer"),
        moduletype_name="OuterType",
        parametermappings=[],
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[inner_type, outer_type],
        localvariables=[],
        submodules=[outer_instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder, _issues = _builder(base_picture)
    root_context = builder.build_for_basepicture()
    outer_typedef_context = builder.build_for_typedef(
        outer_type,
        outer_instance,
        root_context,
        module_path=["Root", "Outer"],
        display_module_path=["Root<BP>", "Outer<MT:OuterType>"],
    )
    frame_context = outer_typedef_context.with_path(
        ["Root", "Outer", "F"],
        ["Root<BP>", "Outer<MT:OuterType>", "F<FM>"],
    )

    # Success path: resolved is not None (lines 1501-1502).
    inner_typedef_context = builder.build_for_typedef(
        inner_type,
        inner_instance,
        frame_context,
        module_path=["Root", "Outer", "F", "Inner"],
        display_module_path=["Root<BP>", "Outer<MT:OuterType>", "F<FM>", "Inner<MT:InnerType>"],
    )
    assert inner_typedef_context._primary.kind.value == "module_type_instance"

    # Failure path: resolved is None (line 1500 false branch), then RuntimeError.
    with pytest.raises(RuntimeError, match="parser scope missing for module type instance 'Inner'"):
        builder.build_for_typedef(
            inner_type,
            inner_instance,
            frame_context,
            module_path=["Root", "Outer", "F", "Nonexistent"],
            display_module_path=["Root<BP>", "Outer<MT:OuterType>", "F<FM>", "Nonexistent<MT:InnerType>"],
        )

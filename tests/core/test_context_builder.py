from __future__ import annotations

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

from sattlint.models import VariableIssue
from sattlint.resolution.context_builder import ContextBuilder
from sattlint.resolution.scope import ScopeContext
from sattlint.resolution.symbol_table import CanonicalSymbolTable, SymbolKind
from sattlint.resolution.type_graph import TypeGraph
from sattlint.utils.casefolding import identifier_key


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _builder(base_picture: BasePicture) -> tuple[ContextBuilder, list[VariableIssue]]:
    issues: list[VariableIssue] = []
    return (
        ContextBuilder(
            base_picture=base_picture,
            symbol_table=CanonicalSymbolTable(),
            type_graph=TypeGraph.from_basepicture(base_picture),
            issues=issues,
            global_lookup_fn=lambda _name: None,
        ),
        issues,
    )


def test_build_for_single_skips_empty_non_global_sources() -> None:
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[Variable(name="Outer", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()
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
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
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
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)
    parent_context = ScopeContext(
        env={},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root<BP>"],
        current_library="ParentLib",
        parent_context=None,
    )
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_lib="TypeLib",
    )
    instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[],
    )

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
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder, _issues = _builder(base_picture)
    parent_context = ScopeContext(
        env={},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root<BP>"],
        current_library="ParentLib",
        parent_context=None,
    )
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[],
    )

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
        symbol_table=CanonicalSymbolTable(),
        type_graph=TypeGraph.from_basepicture(base_picture),
        issues=[],
        global_lookup_fn=lambda _name: None,
        root_library="ProjectLib",
    )

    context = builder.build_for_basepicture()

    assert context.current_library == "ProjectLib"


def test_build_for_typedef_reuses_cached_template_for_equivalent_mappings() -> None:
    outer = Variable(name="Outer", datatype=ScalarDatatype.INTEGER)
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[outer],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)
    parent_context = ScopeContext(
        env={identifier_key("Outer"): outer},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root<BP>"],
        current_library="ProjectLib",
        parent_context=None,
    )
    calls = {"count": 0}

    def _resolve_variable(_var_ref: str) -> tuple[Variable | None, str, list[str], list[str]]:
        calls["count"] += 1
        return outer, "", ["Root"], ["Root<BP>"]

    parent_context.resolve_variable = _resolve_variable  # type: ignore[method-assign]

    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Buffer", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=None,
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

    assert calls["count"] == 1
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
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[Variable(name="Outer", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()
    frame = FrameModule(
        header=_hdr("Area"),
        moduleparameters=[Variable(name="Setpoint", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Actual", datatype=ScalarDatatype.BOOLEAN)],
        submodules=[],
        moduledef=None,
    )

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

    setpoint_key = (identifier_key("Root"), identifier_key("Area"), identifier_key("Setpoint"))
    actual_key = (identifier_key("Root"), identifier_key("Area"), identifier_key("Actual"))
    assert builder.symbol_table.symbols_by_key[setpoint_key].kind is SymbolKind.PARAMETER
    assert builder.symbol_table.symbols_by_key[actual_key].kind is SymbolKind.LOCAL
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
        origin_file="WorkerType.s",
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
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[outer],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()
    module = SingleModule(
        header=_hdr("Worker"),
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
        parametermappings=[
            _mapping("", "Outer"),
            _mapping("Undeclared", "Outer"),
            _mapping("Input", "Outer", is_source_global=True),
            _mapping("Input", None),
            _mapping("Input", "Absent"),
            _mapping("Input", "Outer"),
        ],
    )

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
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[outer],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)
    parent_context = builder.build_for_basepicture()
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Buffer", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    instance = ModuleTypeInstance(
        header=_hdr("Worker"),
        moduletype_name="WorkerType",
        parametermappings=[
            _mapping("", "Outer"),
            _mapping("Undeclared", "Outer"),
            _mapping("Input", "Outer", is_source_global=True),
            _mapping("Input", ""),
            _mapping("Input", "Absent"),
            _mapping("Input", "Outer"),
        ],
    )

    context = builder.build_for_typedef(
        moduletype,
        instance,
        parent_context=parent_context,
        module_path=["Root", "Worker"],
        display_module_path=["Root<BP>", "Worker<MT:WorkerType>"],
    )

    assert set(context.env) == {identifier_key("Input"), identifier_key("Buffer")}
    assert list(context.param_mappings) == [identifier_key("Input")]
    assert context.param_mappings[identifier_key("Input")][0] is outer
    assert issues == []


def test_typedef_context_shares_static_env_across_parent_scopes() -> None:
    base_picture = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    builder, issues = _builder(base_picture)
    parent_a = ScopeContext(
        env={},
        param_mappings={},
        module_path=["Root", "A"],
        display_module_path=["Root<BP>", "A<SM>"],
    )
    parent_b = ScopeContext(
        env={},
        param_mappings={},
        module_path=["Root", "B"],
        display_module_path=["Root<BP>", "B<SM>"],
    )
    moduletype = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Buffer", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=None,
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

    first = builder.build_for_typedef(
        moduletype,
        instance,
        parent_context=parent_a,
        module_path=["Root", "A", "Worker"],
        display_module_path=["Root<BP>", "A<SM>", "Worker<MT:WorkerType>"],
    )
    second = builder.build_for_typedef(
        moduletype,
        instance,
        parent_context=parent_b,
        module_path=["Root", "B", "Worker"],
        display_module_path=["Root<BP>", "B<SM>", "Worker<MT:WorkerType>"],
    )

    assert first.env is second.env
    assert first.param_mappings == {}
    assert second.param_mappings == {}
    assert first.module_path_tuple == ("Root", "A", "Worker")
    assert issues == []

# pyright: reportPrivateUsage=false
"""Behavior coverage for the analyzer resolution adapter.

These tests pin the adapter's public and analyzer-facing behavior: scope
resolution translation, context building, module-type resolution, strict module
paths, record lookup helpers, and strict parser graph requirements.
"""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sattline_parser.ast import MappingSource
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
from sattline_parser.models.expressions import VarRef

from sattlint.models.project_graph import ProjectFailure, ProjectGraph
from sattlint.parser_api import (
    LeafExpansion,
    LeafExpansionIssue,
    LeafIssueKind,
    LeafPath,
    MappingSourceKind,
    OutcomeKind,
    OutcomeLink,
    OutcomeReason,
    OutcomeSourceKind,
    OutcomeStorage,
    RecordGraph,
    RecordOwner,
    RecordOwnerKind,
    ResolutionOutcome,
    SattLineProgram,
    SattLineProject,
    ScopeDeclaration,
    ScopeGlobalResolution,
    ScopeMapping,
    ScopeVariableResolution,
    StorageExpansionScope,
)
from sattlint.resolution import (
    AmbiguousRecordInfo,
    ContextBuilder,
    ResolvedModulePath,
    ScopeContext,
    SemanticSession,
    expand_leaf_paths_for,
    find_nearest_declaration,
    find_var_in_scope,
    moduletype_label,
    resolve_module_path,
    resolve_moduletype_def,
    resolve_record_field_datatype,
    resolve_record_type,
    varname_base,
    varname_full,
)
from sattlint.resolution import adapter as adapter_module
from sattlint.resolution.adapter import _is_local_origin, _same_stem
from sattlint.utils.casefolding import identifier_key
from tests.helpers.parser_project_graph import project_graph_from_pictures


def _header(name: str = "Root") -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _var(name: str, datatype: ScalarDatatype | str = ScalarDatatype.INTEGER) -> Variable:
    return Variable(name=name, datatype=datatype)


def _single(name: str = "Child", *, submodules: list[Any] | None = None) -> SingleModule:
    return SingleModule(header=_header(name), moduledef=None, submodules=submodules or [])


def _instance(name: str, moduletype_name: str, mappings: list[ParameterMapping] | None = None) -> ModuleTypeInstance:
    return ModuleTypeInstance(
        header=_header(name),
        moduletype_name=moduletype_name,
        parametermappings=mappings or [],
    )


def _moduletype(
    name: str,
    *,
    parameters: list[Variable] | None = None,
    locals_: list[Variable] | None = None,
    submodules: list[Any] | None = None,
    origin_file: str | None = None,
    origin_lib: str | None = None,
) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=parameters or [],
        localvariables=locals_ or [],
        submodules=submodules or [],
        moduledef=None,
        modulecode=None,
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def _picture(
    name: str = "Root",
    *,
    locals_: list[Variable] | None = None,
    datatypes: list[DataType] | None = None,
    moduletypes: list[ModuleTypeDef] | None = None,
    submodules: list[Any] | None = None,
    origin_file: str | None = None,
    origin_lib: str | None = None,
) -> BasePicture:
    return BasePicture(
        header=_header(name),
        name=name,
        datatype_defs=datatypes or [],
        moduletype_defs=moduletypes or [],
        localvariables=locals_ or [],
        submodules=submodules or [],
        modulecode=None,
        moduledef=None,
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def _datatype(
    name: str,
    *,
    fields: list[Variable] | None = None,
    origin_file: str | None = None,
    origin_lib: str | None = None,
) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=fields or [],
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def _mapping(
    target: str,
    source: str,
    *,
    source_type: MappingSource = MappingSource.VARIABLE,
    global_source: bool = False,
    literal: object | None = None,
) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(name=target),
        source_type=source_type,
        is_duration=False,
        is_source_global=global_source,
        source=VarRef(name=source),
        source_literal=cast(Any, literal),
    )


def _declaration(
    name: str,
    variable: Variable | None = None,
    *,
    parameter: bool = False,
) -> ScopeDeclaration:
    return ScopeDeclaration(
        name=name,
        datatype=ScalarDatatype.INTEGER,
        state=None,
        const=None,
        modifiers=(),
        parameter=parameter,
        generated=False,
        declaration=variable,
    )


class _FakeLexicalScope:
    """Small duck-typed lexical scope for adapter translation branches."""

    def __init__(
        self,
        *,
        module_path: tuple[str, ...] = ("Root",),
        declarations: dict[str, ScopeDeclaration] | None = None,
        parameters: Sequence[str] = (),
        kind: str = "base_picture",
        mappings: Sequence[object] = (),
        resolve_variable_fn: Any = None,
        resolve_global_fn: Any = None,
        lookup_fn: Any = None,
    ) -> None:
        self.module_path = module_path
        self.declarations = {} if declarations is None else declarations
        self._parameters = tuple(parameters)
        self.kind = SimpleNamespace(value=kind)
        self.mappings = tuple(mappings)
        self._resolve_variable_fn = resolve_variable_fn
        self._resolve_global_fn = resolve_global_fn
        self._lookup_fn = lookup_fn

    @property
    def parameter_names(self) -> frozenset[str]:
        return frozenset(self._parameters)

    def resolve_variable(self, value: object, *, record_graph: object = None) -> ScopeVariableResolution:
        if self._resolve_variable_fn is not None:
            return cast(ScopeVariableResolution, self._resolve_variable_fn(value, record_graph=record_graph))
        raise AssertionError("unexpected resolve_variable call")

    def resolve_global(self, base_name: str, *, record_graph: object = None) -> ScopeGlobalResolution:
        if self._resolve_global_fn is not None:
            return cast(ScopeGlobalResolution, self._resolve_global_fn(base_name, record_graph=record_graph))
        raise AssertionError("unexpected resolve_global call")

    def lookup(self, name: object) -> object:
        if self._lookup_fn is not None:
            return self._lookup_fn(name)
        return SimpleNamespace(resolved=False, declaration=None, scope=None)


def _unresolved_variable_resolution(
    *,
    path: tuple[str, ...] = (),
    target: str | None = None,
    source_storage: OutcomeStorage | None = None,
    declaration: ScopeDeclaration | None = None,
    mapping: ScopeMapping | None = None,
    field_offset: tuple[str, ...] = (),
) -> ScopeVariableResolution:
    outcome = ResolutionOutcome(
        kind=OutcomeKind.UNRESOLVED,
        reason=OutcomeReason.SOURCE_MISSING,
        target=target,
        path=path,
        source_storage=source_storage,
    )
    return ScopeVariableResolution(
        outcome=outcome,
        declaration=declaration,
        mapping=mapping,
        field_offset=field_offset,
    )


def _variable_resolution(
    *,
    kind: OutcomeKind = OutcomeKind.RESOLVED,
    path: tuple[str, ...] = (),
    target: str | None = None,
    source_storage: OutcomeStorage | None = None,
    declaration: ScopeDeclaration | None = None,
    mapping: ScopeMapping | None = None,
    field_offset: tuple[str, ...] = (),
) -> ScopeVariableResolution:
    outcome = ResolutionOutcome(
        kind=kind,
        reason=OutcomeReason.SOURCE_MISSING if kind is OutcomeKind.UNRESOLVED else OutcomeReason.NONE,
        target=target,
        path=path,
        source_storage=source_storage,
    )
    return ScopeVariableResolution(
        outcome=outcome,
        declaration=declaration,
        mapping=mapping,
        field_offset=field_offset,
    )


def _global_resolution(
    *,
    kind: OutcomeKind = OutcomeKind.RESOLVED,
    path: tuple[str, ...] = (),
    target: str | None = None,
    source_storage: OutcomeStorage | None = None,
    declaration: ScopeDeclaration | None = None,
    scope: object | None = None,
) -> ScopeGlobalResolution:
    outcome = ResolutionOutcome(
        kind=kind,
        reason=OutcomeReason.SOURCE_MISSING if kind is OutcomeKind.UNRESOLVED else OutcomeReason.NONE,
        target=target,
        path=path,
        source_storage=source_storage,
    )
    return ScopeGlobalResolution(
        outcome=outcome,
        declaration=declaration,
        scope=cast(Any, scope),
    )


# ---------------------------------------------------------------------------
# Small translation helpers
# ---------------------------------------------------------------------------


def test_varname_helpers_and_moduletype_labels_cover_all_shapes() -> None:
    ref = VarRef(name="Root.Signal.Value")

    assert varname_full(ref) == "Root.Signal.Value"
    assert varname_full("Root.Signal") == "Root.Signal"
    assert varname_full(None) is None
    assert varname_base(ref) == identifier_key("Root")
    assert varname_base("Root.Signal") == identifier_key("Root")
    assert varname_base("Root") == identifier_key("Root")
    assert varname_base(42) is None
    assert varname_base("") is None

    plain = _moduletype("Plain", origin_file="Plain.s")
    local = _moduletype("Local", origin_file="Local.s")
    library = _moduletype("Library", origin_file="Lib.s", origin_lib="LibA")

    assert moduletype_label(plain) == "Plain"
    assert moduletype_label(local) == "Local"
    assert moduletype_label(library) == "LibA:Library (Lib.s)"
    assert moduletype_label(_moduletype("NoFile", origin_lib="LibA")) == "LibA:NoFile"


def test_origin_matching_helpers_handle_unknown_roots_and_non_path_values() -> None:
    assert _is_local_origin(None, None, None, None) is True
    assert _is_local_origin("A.s", None, "a.s", None) is True
    assert _is_local_origin("A.s", None, "B.s", None) is False
    assert _is_local_origin(None, "LibA", None, "LibA") is True
    assert _is_local_origin(None, "LibA", None, "LibB") is False
    assert _is_local_origin("A.s", None, None, "LibA") is False
    assert _is_local_origin(None, None, None, "LibA") is True

    # Bytes cannot build a Path, so the helper falls back to language identity.
    assert _same_stem(cast(Any, b"A.S"), cast(Any, b"a.s")) is True


# ---------------------------------------------------------------------------
# Record lookup helpers and legacy graph fallbacks
# ---------------------------------------------------------------------------


def test_ambiguous_record_graph_reports_once_and_returns_none() -> None:
    first = _datatype(
        "Shared",
        fields=[_var("Value")],
        origin_file="A.s",
        origin_lib="LibA",
    )
    second = _datatype(
        "Shared",
        fields=[_var("Value", ScalarDatatype.STRING)],
        origin_file="B.s",
        origin_lib="LibB",
    )
    graph = RecordGraph.from_datatypes([first, second])
    warnings: list[AmbiguousRecordInfo] = []
    variable = _var("Payload", "Shared")

    assert resolve_record_type(graph, "Shared", on_ambiguity=warnings.append) is None
    assert len(warnings) == 1
    assert warnings[0].type_name == "Shared"
    assert warnings[0].libraries == ("LibA", "LibB")

    # Without a callback the ambiguity still refuses to select one layout.
    assert resolve_record_type(graph, "Shared") is None
    assert resolve_record_field_datatype(graph, variable, ["Value"]) is None
    assert resolve_record_field_datatype(graph, variable, []) == "Shared"

    warnings.clear()
    assert (
        resolve_record_field_datatype(
            graph,
            variable,
            ["Value"],
            on_ambiguity=warnings.append,
        )
        is None
    )
    assert len(warnings) == 1
    assert warnings[0].type_name == "Shared"


def test_resolve_record_type_requires_parser_graph_and_handles_missing_records() -> None:
    sample = _datatype("Sample", fields=[_var("Field")], origin_file="Sample.s", origin_lib="LibA")
    graph = RecordGraph.from_datatypes([sample])

    record = resolve_record_type(graph, "Sample", library="LibA")
    assert record is not None
    assert record.name == "Sample"
    assert record.owner.library == "LibA"
    assert record.field_names == ("Field",)
    assert record.field("field") is record.fields[0]
    assert record.field("Missing") is None

    assert resolve_record_type(graph, "Missing") is None

    class _LegacyGraph:
        def record(self, _type_name: str, *, library: str | None = None) -> object:
            del library
            return SimpleNamespace(name="Sample")

    for invalid in (_LegacyGraph(), object()):
        with pytest.raises(TypeError, match="record graph must be a parser RecordGraph"):
            resolve_record_type(cast(Any, invalid), "Sample")


def test_resolve_record_field_datatype_requires_parser_graph_and_resolves_fields() -> None:
    inner = _datatype("Inner", fields=[_var("Leaf", ScalarDatatype.BOOLEAN)])
    outer = _datatype("Outer", fields=[_var("A"), _var("Nested", "Inner")])
    graph = RecordGraph.from_datatypes([outer, inner])
    variable = _var("Payload", "Outer")

    assert resolve_record_field_datatype(graph, variable, ["A"]) is ScalarDatatype.INTEGER
    assert resolve_record_field_datatype(graph, variable, ["Nested", "Leaf"]) is ScalarDatatype.BOOLEAN
    assert resolve_record_field_datatype(graph, variable, ["Missing"]) is None
    assert resolve_record_field_datatype(graph, variable, []) == "Outer"

    with pytest.raises(TypeError, match="record graph must be a parser RecordGraph"):
        resolve_record_field_datatype(cast(Any, object()), variable, ["A"])


def test_expand_leaf_paths_for_parser_graph_deduplicates_issue_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = RecordGraph.from_datatypes([_datatype("Sample", fields=[_var("Value")])])
    owner = RecordOwner(unit="Root", kind=RecordOwnerKind.LOCAL)
    expansion = LeafExpansion(
        leaves=(LeafPath(path=("Value",), datatype=ScalarDatatype.INTEGER, owner=owner),),
        issues=(
            LeafExpansionIssue(
                kind=LeafIssueKind.UNKNOWN_FIELD,
                owner=owner,
                path=("Value",),
                cause=OutcomeReason.UNKNOWN_FIELD,
            ),
        ),
    )

    def _expand_to_expansion(*_args: object, **_kwargs: object) -> LeafExpansion:
        return expansion

    monkeypatch.setattr(adapter_module, "expand_leaf_paths", _expand_to_expansion)

    assert expand_leaf_paths_for(graph, "Sample") == [("Value",)]

    missing = LeafExpansion(leaves=(), issues=())

    def _expand_to_missing(*_args: object, **_kwargs: object) -> LeafExpansion:
        return missing

    monkeypatch.setattr(adapter_module, "expand_leaf_paths", _expand_to_missing)
    assert expand_leaf_paths_for(graph, "Missing") == [()]


def test_expand_leaf_paths_for_requires_parser_graph_and_rejects_opaque_policy() -> None:
    inner = _datatype("Inner", fields=[_var("Leaf", ScalarDatatype.BOOLEAN)])
    outer = _datatype("Outer", fields=[_var("A"), _var("Nested", "Inner")])
    graph = RecordGraph.from_datatypes([outer, inner])

    assert expand_leaf_paths_for(graph, "Outer") == [("A",), ("Nested", "Leaf")]
    assert expand_leaf_paths_for(graph, "Inner") == [("Leaf",)]
    assert expand_leaf_paths_for(graph, "Missing") == [()]

    with pytest.raises(TypeError, match="record graph must be a parser RecordGraph"):
        expand_leaf_paths_for(cast(Any, object()), "Outer")

    def _is_opaque(_name: str) -> bool:
        return True

    with pytest.raises(TypeError, match="unexpected keyword argument 'is_opaque'"):
        cast(Any, expand_leaf_paths_for)(graph, "Outer", is_opaque=_is_opaque)


# ---------------------------------------------------------------------------
# SemanticSession construction and target selection
# ---------------------------------------------------------------------------


def _graph_with_pictures(
    *pictures: BasePicture, dependencies: dict[str, tuple[str, ...]] | None = None
) -> ProjectGraph:
    pictures_by_name: dict[str, BasePicture] = {}
    libraries: dict[str, str | None] = {}
    for picture in pictures:
        name = picture.name or picture.program_name or picture.header.name
        pictures_by_name[name] = picture
        libraries[name] = picture.origin_lib
    return project_graph_from_pictures(pictures_by_name, dependencies=dependencies, libraries=libraries)


def test_semantic_session_selects_target_by_exact_name_casefold_and_origin() -> None:
    stored = _picture("Root", origin_file="Root.s")
    stored.program_name = "Stored"
    graph = _graph_with_pictures(stored)
    exact = _picture("Root")
    exact.program_name = "Temp"
    assert SemanticSession(exact, graph=graph).unit_name == "Root"

    folded = _picture("ROOT")
    folded.program_name = "Temp"
    assert SemanticSession(folded, graph=graph).unit_name == "Root"

    origin_stored = _picture("App", origin_file="App.s", origin_lib="AppLib")
    origin_stored.program_name = "App"
    graph = _graph_with_pictures(origin_stored)
    by_origin = _picture("Other", origin_file="App.s", origin_lib="AppLib")
    by_origin.program_name = "Temp"
    assert SemanticSession(by_origin, graph=graph).unit_name == "App"

    unmatched_stored = _picture("App", origin_file="App.s")
    unmatched_stored.program_name = "App"
    graph = _graph_with_pictures(unmatched_stored)
    unmatched = _picture("Other")
    unmatched.program_name = "Temp"
    with pytest.raises(RuntimeError, match="does not contain the base picture's program"):
        SemanticSession(unmatched, graph=graph)

    unmatched_origin = _picture("Other", origin_file="Other.s", origin_lib="OtherLib")
    unmatched_origin.program_name = "Temp"
    with pytest.raises(RuntimeError, match="does not contain the base picture's program"):
        SemanticSession(unmatched_origin, graph=graph)


def test_find_target_name_handles_non_matching_graphs_and_lookup_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picture = _picture("Root")
    without_graph = SemanticSession(picture)
    assert without_graph._find_target_name(accepted_pictures={}) is None

    stored = _picture("Root")
    stored.program_name = "Root"
    graph = _graph_with_pictures(stored)
    session = SemanticSession(_picture("Root"), graph=graph)

    def _broken(_bp: BasePicture) -> str:
        raise KeyError("missing identity")

    monkeypatch.setattr(graph, "program_name_for", _broken)
    assert session._find_target_name(accepted_pictures={"Root": picture}) == "Root"


def test_build_from_graph_requires_loaded_programs() -> None:
    picture = _picture("Root")
    with pytest.raises(RuntimeError, match="project graph has no loaded parser programs"):
        SemanticSession(picture, graph=ProjectGraph())

    graph = project_graph_from_pictures({"Root": picture})
    graph.diagnostics.record_failure(ProjectFailure(name="Root", message="failed"))
    with pytest.raises(RuntimeError, match="does not contain the base picture's program"):
        SemanticSession(picture, graph=graph)


def test_semantic_session_property_guards_raise_when_state_is_missing() -> None:
    session = object.__new__(SemanticSession)
    session._record_graph = None
    session._scope_graph = None
    session._index = None
    session._unit_name = None

    with pytest.raises(RuntimeError, match="no record graph"):
        _ = session.record_graph
    with pytest.raises(RuntimeError, match="no scope graph"):
        _ = session.scope_graph
    with pytest.raises(RuntimeError, match="no unit name"):
        _ = session.unit_name
    with pytest.raises(RuntimeError, match="instance scopes require a parser project index"):
        session.instance_scopes()


def test_session_unit_caches_cover_present_and_missing_index_branches() -> None:
    app = _picture("App", origin_file="App.s", origin_lib="AppLib")
    lib_type = _moduletype("LibType", origin_file="Lib.s", origin_lib="LibLib")
    lib = _picture("Lib", origin_file="Lib.s", origin_lib="LibLib", moduletypes=[lib_type])
    graph = _graph_with_pictures(app, lib)
    session = SemanticSession(app, graph=graph)

    assert session._unit_for_definition("Lib.s", "LibLib") == "Lib"
    assert session._unit_for_definition(None, "LibLib") == "Lib"
    assert session._unit_for_definition(None, "App") == "App"
    assert session._unit_for_definition("Unknown.s", "UnknownLib") is None
    assert session.record_graph_for() is session.record_graph
    unknown_type = _moduletype("UnknownType", origin_file="Unknown.s", origin_lib="UnknownLib")
    assert session.record_graph_for(unknown_type) is session.record_graph

    lib_records = session.record_graph_for(lib_type)
    assert session.index is not None
    assert lib_records is session.index.type_graph("Lib")
    assert session.record_graph_for(lib_type) is lib_records
    with pytest.raises(KeyError):
        session._record_graph_for_unit("Missing")

    lib_scopes = session.scope_graph_for(lib_type)
    assert lib_scopes is session.scope_graph_for(lib_type)
    assert lib_scopes.scope_at(("LibType",)).scope is not None
    with pytest.raises(KeyError):
        session._scope_graph_for_unit("Missing")
    with pytest.raises(RuntimeError, match="no owning loaded unit"):
        session.scope_graph_for(_moduletype("MissingType", origin_file="Unknown.s", origin_lib="UnknownLib"))
    with pytest.raises(RuntimeError, match="no parser scope in unit 'Lib'"):
        session.scope_graph_for(_moduletype("MissingType", origin_file="Lib.s", origin_lib="LibLib"))

    standalone = SemanticSession(_picture("Standalone"))
    with pytest.raises(RuntimeError, match="no owning loaded unit"):
        standalone.scope_graph_for(_moduletype("MissingType", origin_file="Unknown.s", origin_lib="UnknownLib"))

    index = session.index
    session._index = None
    try:
        assert session._unit_for_definition("Lib.s", "LibLib") is None
        with pytest.raises(RuntimeError, match="no parser project index"):
            session._record_graph_for_unit("NoIndexUnit")
        with pytest.raises(RuntimeError, match="no parser project index"):
            session._scope_graph_for_unit("NoIndexUnit")
    finally:
        session._index = index


# ---------------------------------------------------------------------------
# Path translation, display registration, and backend scope lookup
# ---------------------------------------------------------------------------


def test_logical_and_backend_path_translation_covers_root_and_typedef_forms() -> None:
    picture = BasePicture(
        header=_header("BasePicture"),
        name="Prog",
        program_name="Prog",
        origin_file="Root.s",
        localvariables=[_var("A")],
        moduletype_defs=[_moduletype("TypeA", origin_file="Root.s")],
    )
    session = SemanticSession(picture)

    assert session._logical_root == "BasePicture"
    assert session.root_backend_path == ("Prog",)
    assert session.logical_to_backend([]) == ()
    # An alias matching the one-segment backend root still resolves to that root.
    assert session.logical_to_backend(["Prog"]) == ("Prog",)
    assert session.logical_to_backend(["BasePicture", "Child"]) == ("Prog", "Child")
    assert session.logical_to_backend(["Prog", "TypeDef:TypeA", "Child"]) == ("TypeA", "Child")

    assert session.backend_to_logical([]) == ("BasePicture",)
    assert session.backend_to_logical(("Other",)) == ("BasePicture", "TypeDef:Other")
    assert session.backend_to_logical(("Prog", "Child")) == ("BasePicture", "Child")
    assert session.module_tree_path(["BasePicture", "Child"]) == ("Prog", "Child")
    assert session.module_tree_path(["Other"]) == ("Prog", "Other")
    assert session.scope_at_logical([]) is session.scope_graph.root


def test_display_and_storage_translation_cover_registered_and_default_paths() -> None:
    picture = BasePicture(
        header=_header("BasePicture"),
        name="Prog",
        program_name="Prog",
        origin_file="Root.s",
        localvariables=[_var("A")],
    )
    session = SemanticSession(picture)
    session.register_context(["BasePicture", "Child"], ["BasePicture<BP>", "Child<SM>"])

    assert session.display_for_logical([]) == []
    assert session.display_for_logical(["BasePicture", "Child"]) == ["BasePicture<BP>", "Child<SM>"]
    assert session.display_for_logical(["BasePicture", "TypeDef:TypeA", "Child"]) == [
        "BasePicture<BP>",
        "TypeDef:TypeA<TD>",
        "Child",
    ]
    context = ScopeContext(
        session=session,
        primary=session.scope_graph.root,
        module_path=["BasePicture", "Child"],
        display_module_path=["BasePicture<BP>", "Child<SM>"],
    )
    assert session.display_for_logical(["BasePicture", "Child"], current_context=context) == [
        "BasePicture<BP>",
        "Child<SM>",
    ]

    storage = OutcomeStorage(module_path=("Prog", "Child"), segments=("A",))
    assert session.logical_path_for_storage(storage) == ["BasePicture", "Child"]
    logical, display = session.display_for_storage(storage)
    assert logical == ["BasePicture", "Child"]
    assert display == ["BasePicture<BP>", "Child<SM>"]


def test_scope_at_backend_without_index_returns_no_scope() -> None:
    picture = BasePicture(
        header=_header("BasePicture"),
        name="Prog",
        program_name="Prog",
        origin_file="Root.s",
        localvariables=[_var("A")],
    )
    session = SemanticSession(picture)
    session._index = None

    assert session.scope_at_backend(("Missing",)) is None


# ---------------------------------------------------------------------------
# ScopeContext parser-backed construction and defensive guards
# ---------------------------------------------------------------------------


def test_parser_backed_scope_requires_session_and_primary_and_guards_missing_scope() -> None:
    picture = _picture("Root", locals_=[_var("A")])
    session = SemanticSession(picture)
    root = session.scope_graph.root

    with pytest.raises(TypeError, match="session"):
        cast(Any, ScopeContext)(
            primary=root,
            module_path=["Root"],
            display_module_path=["Root<BP>"],
        )

    with pytest.raises(TypeError, match="primary"):
        cast(Any, ScopeContext)(
            session=session,
            module_path=["Root"],
            display_module_path=["Root<BP>"],
        )

    context = ContextBuilder(picture).build_for_basepicture()
    assert context.env[identifier_key("A")].name == "A"
    assert context.param_mappings == {}
    assert context.moduleparameter_keys == frozenset()

    builder = ContextBuilder(picture)
    with pytest.raises(RuntimeError, match="parser scope missing"):
        builder._wrap(
            primary=None,
            module_path=["Root"],
            display_module_path=["Root<BP>"],
            current_library=None,
            current_file=None,
        )


def test_scope_env_ignores_a_declaration_without_a_variable() -> None:
    real = _var("Real")
    primary = _FakeLexicalScope(
        declarations={
            identifier_key("Ghost"): _declaration("Ghost"),
            identifier_key("Real"): _declaration("Real", real),
        }
    )
    session = SemanticSession(_picture("Root"))
    context = ScopeContext(
        session=session,
        primary=cast(Any, primary),
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )

    assert context.env == {identifier_key("Real"): real}


def test_scope_private_helpers_cover_source_field_and_mapping_paths() -> None:
    picture = _picture("Root", locals_=[_var("A")])
    context = ContextBuilder(picture).build_for_basepicture()

    assert context._record_graph() is context.session.record_graph
    assert context._source_variable(OutcomeStorage(module_path=("Root",), segments=()), None) is None
    assert context._source_variable(OutcomeStorage(module_path=("Root",), segments=("Missing",)), None) is None
    assert (
        context._source_variable(OutcomeStorage(module_path=("Root",), segments=("A",)), None)
        is picture.localvariables[0]
    )
    assert (
        context._source_variable(OutcomeStorage(module_path=("Missing",), segments=("A",)), None)
        is picture.localvariables[0]
    )
    assert context._field_path_text(_var("A"), ()) == ""
    assert context._field_path_text(_var("A"), ("Missing",)) == "Missing"
    assert (
        context._field_path_text(
            _var("A"),
            (),
            OutcomeStorage(module_path=("Root",), segments=("A",), field_offset=("Z",)),
        )
        == "Z"
    )
    assert context._build_param_mappings() == {}


def test_source_variable_uses_declaration_lookup_and_env_fallback() -> None:
    real = _var("Real")
    fallback_var = _var("Fallback")

    class _StubSession:
        def __init__(self, backend: object) -> None:
            self._backend = backend

        def register_context(self, *_args: object) -> None:
            return None

        def scope_at_backend(self, *_args: object, **_kwargs: object) -> object:
            return self._backend

    class _BackendScope:
        def __init__(self, lookup_declaration: object, declarations: dict[str, ScopeDeclaration]) -> None:
            self.lookup_declaration = lookup_declaration
            self.declarations = declarations

        def lookup(self, _name: str) -> object:
            return SimpleNamespace(declaration=self.lookup_declaration)

    primary = _FakeLexicalScope(declarations={identifier_key("Root"): _declaration("Root", fallback_var)})
    storage = OutcomeStorage(module_path=("Root",), segments=("Root",))

    declaration_backend = _BackendScope(None, {identifier_key("Root"): _declaration("Root", real)})
    declared_context = ScopeContext(
        session=cast(Any, _StubSession(declaration_backend)),
        primary=cast(Any, primary),
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )
    assert declared_context._source_variable(storage, None) is real

    empty_backend = _BackendScope(None, {identifier_key("Root"): _declaration("Root")})
    env_context = ScopeContext(
        session=cast(Any, _StubSession(empty_backend)),
        primary=cast(Any, primary),
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )
    assert env_context._source_variable(storage, None) is fallback_var


def test_resolution_result_covers_storage_declaration_and_alias_branches() -> None:
    picture = _picture("Root", locals_=[_var("A")], submodules=[_single("Child")])
    session = SemanticSession(picture)
    context = ContextBuilder(picture).build_for_basepicture()
    lexical = context._primary

    missing_storage = OutcomeStorage(module_path=("Root",), segments=("Missing",))
    missing = _variable_resolution(
        path=("Missing", "Field"),
        target="Missing.Field",
        source_storage=missing_storage,
    )
    assert context._resolution_result(missing, lexical) == (None, "Field", ["Root"], ["Root<BP>"])

    root_var = picture.localvariables[0]
    no_path = _variable_resolution(
        kind=OutcomeKind.UNRESOLVED,
        declaration=_declaration("A", root_var),
        field_offset=("Field",),
    )
    assert context._resolution_result(no_path, lexical) == (root_var, "Field", ["Root"], ["Root<BP>"])

    child_scope = session.scope_at_logical(["Root", "Child"])
    assert child_scope is not None
    child_context = ScopeContext(
        session=session,
        primary=child_scope,
        module_path=["Root", "Child"],
        display_module_path=["Root<BP>", "Child<SM>"],
    )
    declaration_result = _variable_resolution(
        kind=OutcomeKind.UNRESOLVED,
        path=("A",),
        target="A",
        declaration=_declaration("A", root_var),
    )
    resolved = child_context._resolution_result(declaration_result, session.scope_graph.root)
    assert resolved == (root_var, "", ["Root"], ["Root<BP>"])


def test_resolution_result_handles_parser_mapping_aliases_and_record_fields() -> None:
    inner = _datatype("Inner", fields=[_var("Leaf", ScalarDatatype.BOOLEAN)])
    outer_type = _datatype("OuterRec", fields=[_var("Field"), _var("Nested", "Inner")])
    outer = _var("Outer", "OuterRec")
    worker = _moduletype(
        "WorkerType",
        parameters=[_var("Signal"), _var("NestedInput")],
        origin_file="Root.s",
    )
    instance = _instance(
        "Inst",
        "WorkerType",
        mappings=[
            _mapping("Signal", "Outer"),
            _mapping("NestedInput", "Outer.Nested"),
        ],
    )
    picture = _picture(
        "Root",
        locals_=[outer],
        datatypes=[outer_type, inner],
        moduletypes=[worker],
        submodules=[instance],
        origin_file="Root.s",
    )
    builder = ContextBuilder(picture)
    root_context = builder.build_for_basepicture()
    context = builder.build_for_typedef(
        worker,
        instance,
        root_context,
        module_path=["Root", "Inst"],
        display_module_path=["Root<BP>", "Inst<MT:WorkerType>"],
    )

    assert context.resolve_variable("Signal.Field") == (outer, "Field", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("NestedInput.Leaf") == (outer, "Nested.Leaf", ["Root"], ["Root<BP>"])

    broken = _variable_resolution(
        kind=OutcomeKind.UNRESOLVED,
        path=("Missing", "Field"),
        target="Missing.Field",
        mapping=cast(Any, SimpleNamespace(target_name="Input")),
    )
    assert context._resolution_result(broken, context._primary) == (
        None,
        "Field",
        ["Root", "Inst"],
        ["Root<BP>", "Inst<MT:WorkerType>"],
    )


def test_resolution_variable_handles_varref_list_and_unresolved_fallback() -> None:
    picture = _picture("Root", locals_=[_var("A")])
    session = SemanticSession(picture)
    context = ContextBuilder(picture).build_for_basepicture()

    var_ref_resolved = context._resolution_variable(VarRef(name="A"))
    assert var_ref_resolved is not None
    assert var_ref_resolved[0].resolved
    assert var_ref_resolved[1] is context._primary

    list_resolved = context._resolution_variable(["A"])
    assert list_resolved is not None
    assert list_resolved[0].resolved

    unresolved = _unresolved_variable_resolution(path=("Thing",), target="Thing")
    fallback_unresolved = _unresolved_variable_resolution(path=("Thing",), target="Thing")

    def _unresolved_value(_value: object, *, record_graph: object = None) -> ScopeVariableResolution:
        return unresolved

    def _fallback_unresolved_value(_value: object, *, record_graph: object = None) -> ScopeVariableResolution:
        return fallback_unresolved

    primary = _FakeLexicalScope(
        resolve_variable_fn=_unresolved_value,
    )
    fallback = _FakeLexicalScope(
        declarations={identifier_key("Thing"): _declaration("Thing", _var("ThingValue"))},
        resolve_variable_fn=_fallback_unresolved_value,
    )
    fallback_context = ScopeContext(
        session=session,
        primary=cast(Any, primary),
        fallback=cast(Any, fallback),
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )
    assert fallback_context._resolution_variable("Thing") == (unresolved, primary)


def test_build_param_mappings_skips_a_source_without_a_variable() -> None:
    picture = _picture("Root")
    session = SemanticSession(picture)
    mapping = SimpleNamespace(
        selected=True,
        source_kind=MappingSourceKind.VARIABLE,
        target_name="Input",
    )
    result = _variable_resolution(
        path=("Missing",),
        target="Missing",
        source_storage=OutcomeStorage(module_path=("Root",), segments=("Missing",)),
    )

    def _missing_variable_source(_value: object, *, record_graph: object = None) -> ScopeVariableResolution:
        return result

    primary = _FakeLexicalScope(
        mappings=[mapping],
        resolve_variable_fn=_missing_variable_source,
    )
    context = ScopeContext(
        session=session,
        primary=cast(Any, primary),
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )

    assert context.param_mappings == {}
    assert context._param_mappings == {}


def test_resolve_variable_reports_unresolved_and_caches_the_parser_result() -> None:
    context = ContextBuilder(_picture("Root")).build_for_basepicture()

    result = context.resolve_variable("Field.Value")

    assert result == (None, "", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("Field.Value") is result


def test_resolve_global_name_translates_storage_scope_and_own_path() -> None:
    picture = _picture("Root", locals_=[_var("Actual")])
    session = SemanticSession(picture)
    actual = picture.localvariables[0]
    root_context = ContextBuilder(picture).build_for_basepicture()

    assert root_context.resolve_global_name("") == (None, ["Root"], ["Root<BP>"])
    assert root_context.resolve_global_name("X") == (None, ["Root"], ["Root<BP>"])

    storage = OutcomeStorage(module_path=("Root",), segments=("Actual",))
    variable_declaration = _declaration("Actual", actual)

    def _context_for(result: ScopeGlobalResolution) -> ScopeContext:
        def _resolve_result(_base_name: str, *, record_graph: object = None) -> ScopeGlobalResolution:
            return result

        primary = _FakeLexicalScope(
            module_path=("Root",),
            declarations={identifier_key("Actual"): _declaration("Actual", actual)},
            resolve_global_fn=_resolve_result,
        )
        return ScopeContext(
            session=session,
            primary=cast(Any, primary),
            module_path=["Root", "Child"],
            display_module_path=["Root<BP>", "Child<SM>"],
        )

    stored = _global_resolution(
        path=("Actual",), target="Actual", source_storage=storage, declaration=variable_declaration
    )
    assert _context_for(stored).resolve_global_name("Actual") == (
        actual,
        ["Root", "Child"],
        ["Root<BP>", "Child<SM>"],
    )

    variable_less = _global_resolution(
        path=("Actual",),
        target="Actual",
        source_storage=storage,
        declaration=_declaration("Actual"),
    )
    assert _context_for(variable_less).resolve_global_name("Actual") == (
        actual,
        ["Root", "Child"],
        ["Root<BP>", "Child<SM>"],
    )

    root_scope = _FakeLexicalScope(module_path=("Root",))
    scoped = _global_resolution(path=("Actual",), target="Actual", declaration=variable_declaration, scope=root_scope)
    assert _context_for(scoped).resolve_global_name("Actual") == (
        actual,
        ["Root", "Child"],
        ["Root<BP>", "Child<SM>"],
    )

    other_scope = _FakeLexicalScope(module_path=("Other",))
    unmapped = _global_resolution(
        path=("Actual",), target="Actual", declaration=variable_declaration, scope=other_scope
    )
    assert _context_for(unmapped).resolve_global_name("Actual") == (
        actual,
        ["Root", "TypeDef:Other"],
        ["Root<BP>", "TypeDef:Other<TD>"],
    )

    own_path = _global_resolution(path=("Actual",), target="Actual", declaration=variable_declaration)
    assert _context_for(own_path).resolve_global_name("Actual") == (
        actual,
        ["Root", "Child"],
        ["Root<BP>", "Child<SM>"],
    )


def test_nearest_declaration_uses_parser_lookup_and_cache() -> None:
    picture = _picture("Root", locals_=[_var("A")])
    context = ContextBuilder(picture).build_for_basepicture()
    variable = picture.localvariables[0]

    first = context.nearest_declaration("A")
    assert first == (variable, ["Root"], ["Root<BP>"])
    assert context.nearest_declaration("a") is first
    assert context.nearest_declaration("Missing") is None
    assert context.nearest_declaration("missing") is None


def test_with_path_preserves_parser_state_and_disables_lexical_ownership() -> None:
    variable = _var("A")
    picture = _picture("Root", locals_=[variable])
    parent = ContextBuilder(picture).build_for_basepicture()
    parent.submodule_mapped_source_keys = {("Root", "Child")}
    child = parent.with_path(["Root", "Child"], ["Root<BP>", "Child<SM>"])

    assert child.session is parent.session
    assert child._primary is parent._primary
    assert child._fallback is parent._fallback
    assert child.env == parent.env
    assert child.moduleparameter_keys == parent.moduleparameter_keys
    assert child.current_library == parent.current_library
    assert child.current_file == parent.current_file
    assert child.parent_context is parent
    assert child.submodule_mapped_source_keys == {("Root", "Child")}
    assert child.resolve_variable("A") == (variable, "", ["Root"], ["Root<BP>"])

    assert child._owns_lexical_scopes is False
    assert child._own_logical_path(("Root",)) is None
    assert child.logical_path_for_backend(("Root",)) == ["Root"]


def test_find_nearest_declaration_uses_scope_context_and_rejects_duck_typed_objects() -> None:
    variable = _var("A")
    context = ContextBuilder(_picture("Root", locals_=[variable])).build_for_basepicture()

    assert find_nearest_declaration(context, "A") == (variable, ["Root"], ["Root<BP>"])
    assert find_nearest_declaration(context, "missing") is None

    duck = SimpleNamespace(env={identifier_key("A"): variable})
    with pytest.raises(AttributeError, match="nearest_declaration"):
        find_nearest_declaration(cast(Any, duck), "A")


# ---------------------------------------------------------------------------
# ContextBuilder synthetic scopes, mappings, and module path resolution
# ---------------------------------------------------------------------------


def test_build_for_typedef_maps_variables_and_globals_and_skips_literal_or_missing() -> None:
    outer = _var("Outer")
    worker = _moduletype(
        "Worker",
        parameters=[
            _var("Input"),
            _var("GlobalInput"),
            _var("LiteralInput"),
            _var("MissingInput"),
        ],
        origin_file="Root.s",
        origin_lib="Lib",
    )
    instance = _instance(
        "Inst",
        "Worker",
        mappings=[
            _mapping("Input", "Outer"),
            _mapping("GlobalInput", "Outer", global_source=True),
            _mapping("MissingInput", "Missing"),
            _mapping("LiteralInput", "Outer", source_type=MappingSource.VALUE, literal="abc"),
        ],
    )
    picture = _picture(
        "Root",
        locals_=[outer],
        moduletypes=[worker],
        submodules=[instance],
        origin_file="Root.s",
        origin_lib="Lib",
    )
    builder = ContextBuilder(picture)
    parent = builder.build_for_basepicture()
    context = builder.build_for_typedef(
        worker,
        instance,
        parent,
        module_path=["Root", "Inst"],
        display_module_path=["Root<BP>", "Inst<MT:Worker>"],
    )

    assert set(context.param_mappings) == {
        identifier_key("Input"),
        identifier_key("GlobalInput"),
    }
    assert context.resolve_variable("Input") == (outer, "", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("GlobalInput") == (outer, "", ["Root"], ["Root<BP>"])
    literal_var = context.resolve_variable("LiteralInput")[0]
    missing_var = context.resolve_variable("MissingInput")[0]
    assert literal_var is not outer
    assert literal_var is not None and literal_var.name == "LiteralInput"
    assert missing_var is not None and missing_var.name == "MissingInput"


def test_context_at_logical_path_accepts_rootless_and_empty_paths() -> None:
    builder = ContextBuilder(_picture("Root", locals_=[_var("A")], submodules=[_single("Child")]))

    root_context = builder.context_at_logical_path([])
    child_context = builder.context_at_logical_path(["Child"])

    assert root_context is not None
    assert root_context.module_path == ["Root"]
    assert child_context is not None
    assert child_context.module_path == ["Root", "Child"]


def test_context_at_logical_path_strips_root_and_descends_frames_and_module_instances() -> None:
    frame = FrameModule(header=_header("Panel"), localvariables=[_var("PanelVar")], submodules=[])
    worker = _moduletype(
        "WorkerType",
        parameters=[_var("Input")],
        locals_=[_var("WorkerLocal")],
        origin_file="Worker.s",
        origin_lib="WorkerLib",
    )
    picture = _picture(
        "Root",
        locals_=[_var("RootVar")],
        moduletypes=[worker],
        submodules=[
            _single("Child"),
            frame,
            _instance("Worker", "WorkerType"),
            _instance("Ghost", "MissingType"),
        ],
    )
    builder = ContextBuilder(picture)

    child = builder.context_at_logical_path(["Root", "Child"])
    panel = builder.context_at_logical_path(["Panel"])
    worker_context = builder.context_at_logical_path(["Root", "Worker"])

    assert child is not None
    assert child.module_path == ["Root", "Child"]
    assert panel is not None
    assert panel.module_path == ["Root", "Panel"]
    assert set(panel.env) == {identifier_key("PanelVar")}
    assert worker_context is not None
    assert worker_context.module_path == ["Root", "Worker"]
    assert set(worker_context.env) == {identifier_key("Input"), identifier_key("WorkerLocal")}
    assert worker_context.current_library == "WorkerLib"
    assert worker_context.current_file == "Worker.s"
    assert builder.context_at_logical_path(["Root", "Missing"]) is None
    assert builder.context_at_logical_path(["Ghost"]) is None


def test_semantic_session_exposes_concrete_instance_scopes_and_mappings() -> None:
    outer = _var("Outer")
    worker = _moduletype("Worker", parameters=[_var("Input")], origin_file="Root.s")
    instance = _instance("Inst", "Worker", mappings=[_mapping("Input", "Outer")])
    picture = _picture(
        "Root",
        locals_=[outer],
        moduletypes=[worker],
        submodules=[instance],
        origin_file="Root.s",
    )
    project = SattLineProject.from_programs({"Root": SattLineProgram(name="Root", code=picture)})
    session = SemanticSession(picture, graph=ProjectGraph(project=project))

    scopes = session.instance_scopes()
    assert scopes is session.instance_scopes()
    targeted = session.instance_scopes(
        scope=StorageExpansionScope(paths=(("Root", "Inst"),)),
    )
    assert targeted is not scopes
    assert targeted is session.instance_scopes(
        scope=StorageExpansionScope(paths=(("Root", "Inst"),)),
    )
    resolved = session.resolve_instance_mapping(["Root", "Inst"], "Input", occurrence_index=0)
    assert resolved.resolved
    assert resolved.formal_name == "Input"
    assert resolved.declaration_path == ("Root", "Inst")
    assert resolved.mapping is not None
    assert resolved.mapping.target_name == "Input"
    assert resolved.mapping.source_path == ("Outer",)
    assert resolved.mapping_text == "Outer"
    assert resolved.source_name == "Outer"
    assert resolved.datatype == "integer"
    assert resolved.parameter_binding is not None
    assert resolved.parameter_binding.source_text == "Outer"
    assert session.resolve_instance_mapping(["Root", "Inst"], "Missing").resolved is False


def test_moduletype_resolution_and_module_path_validation_failures() -> None:
    picture = _picture("Root")

    with pytest.raises(ValueError, match="unknown module type"):
        resolve_moduletype_def(picture, "Missing")
    with pytest.raises(ValueError, match="Invalid module path syntax"):
        resolve_module_path(picture, "Child. .Leaf")
    with pytest.raises(ValueError, match="Empty module path"):
        resolve_module_path(picture, "")


def test_resolve_module_path_lists_candidate_details_and_rejects_ambiguity() -> None:
    known_type = _moduletype("KnownType", origin_lib="LibA", origin_file="LibA.s")
    picture = _picture(
        "Root",
        moduletypes=[known_type],
        submodules=[
            _instance("Known", "KnownType"),
            _instance("Broken", "BrokenType"),
            _single("Plain"),
        ],
    )

    with pytest.raises(ValueError) as excinfo:
        resolve_module_path(picture, "Missing")

    message = str(excinfo.value)
    assert "Valid next segments: ['Known (LibA:KnownType (LibA.s))', 'Broken (BrokenType)', 'Plain']" in message

    ambiguous = _picture(
        "Root",
        submodules=[_single("Dup"), _single("dup")],
    )
    with pytest.raises(ValueError, match="Ambiguous module path segment 'Dup'"):
        resolve_module_path(ambiguous, "Dup")

    unknown_child = _picture(
        "Root",
        submodules=[_instance("Ghost", "Missing")],
    )
    with pytest.raises(ValueError, match="Unknown moduletype 'Missing'"):
        resolve_module_path(unknown_child, "Ghost.Child")

    resolved_unknown = resolve_module_path(unknown_child, "Ghost")
    assert resolved_unknown.path == ["Root", "Ghost"]
    assert resolved_unknown.current_library is None
    assert resolved_unknown.current_file is None


@pytest.mark.parametrize(
    ("origin_lib", "origin_file", "expected_lib", "expected_file"),
    [
        ("LibNested", "Nested.s", "LibNested", "Nested.s"),
        (None, None, None, None),
        ("LibNested", None, "LibNested", None),
        (None, "Nested.s", None, "Nested.s"),
    ],
)
def test_resolve_module_path_updates_library_and_file_for_nested_picture(
    origin_lib: str | None,
    origin_file: str | None,
    expected_lib: str | None,
    expected_file: str | None,
) -> None:
    nested = BasePicture(
        header=_header("Nested"),
        origin_lib=origin_lib,
        origin_file=origin_file,
        submodules=[],
    )
    picture = _picture("Root", submodules=[nested])
    session = cast(SemanticSession, SimpleNamespace())

    resolved = resolve_module_path(picture, "Nested", session=session)

    assert isinstance(resolved, ResolvedModulePath)
    assert resolved.node is nested
    assert resolved.path == ["Root", "Nested"]
    assert resolved.current_library == expected_lib
    assert resolved.current_file == expected_file


def test_resolution_result_resolves_storage_field_paths_and_own_path() -> None:
    inner = _datatype("Inner", fields=[_var("Leaf", ScalarDatatype.BOOLEAN)])
    outer_type = _datatype("OuterRec", fields=[_var("Field"), _var("Nested", "Inner")])
    payload = _var("Payload", "OuterRec")
    picture = _picture("Root", locals_=[payload], datatypes=[outer_type, inner])
    context = ContextBuilder(picture).build_for_basepicture()
    lexical = context._primary

    resolution = lexical.resolve_variable("Payload.Nested.Leaf", record_graph=context._record_graph())
    assert context._resolution_result(resolution, lexical) == (
        payload,
        "Nested.Leaf",
        ["Root"],
        ["Root<BP>"],
    )

    own_path = _variable_resolution(
        kind=OutcomeKind.UNRESOLVED,
        path=("Payload",),
        target="Payload",
        declaration=_declaration("Payload", payload),
    )
    assert context._resolution_result(own_path, lexical) == (payload, "", ["Root"], ["Root<BP>"])


def test_field_path_text_caches_parser_lookup_per_datatype_offset_and_library() -> None:
    inner = _datatype("Inner", fields=[_var("Leaf", ScalarDatatype.BOOLEAN)])
    outer_type = _datatype("OuterRec", fields=[_var("Nested", "Inner")])
    payload = _var("Payload", "OuterRec")
    picture = _picture("Root", locals_=[payload], datatypes=[outer_type, inner])
    context = ContextBuilder(picture).build_for_basepicture()
    record_graph = context.session.record_graph
    calls: list[tuple[object, tuple[str, ...], str | None]] = []

    class _CountingRecordGraph:
        def lookup_field_path(
            self,
            datatype: ScalarDatatype | str,
            fields: Sequence[str],
            *,
            library: str | None = None,
        ) -> object:
            calls.append((datatype, tuple(fields), library))
            return record_graph.lookup_field_path(datatype, tuple(fields), library=library)

    context.session._record_graph = cast(Any, _CountingRecordGraph())

    assert context._field_path_text(payload, ("Nested", "Leaf")) == "Nested.Leaf"
    assert context._field_path_text(payload, ("Nested", "Leaf")) == "Nested.Leaf"
    assert len(calls) == 1

    assert context._field_path_text(payload, ("Missing",)) == "Missing"
    assert context._field_path_text(payload, ("Missing",)) == "Missing"
    assert len(calls) == 2

    context.current_library = "Lib"
    assert context._field_path_text(payload, ("Nested", "Leaf")) == "Nested.Leaf"
    assert len(calls) == 3
    assert calls[-1][2] == "Lib"

    context.current_library = None
    other_context = ContextBuilder(picture, session=context.session).build_for_basepicture()
    other_payload = _var("OtherPayload", "OuterRec")
    assert other_context._field_path_text(other_payload, ("Nested", "Leaf")) == "Nested.Leaf"
    assert len(calls) == 3

    class _MinimalSession:
        def __init__(self, graph: object) -> None:
            self.record_graph = graph

        def register_context(self, *_args: object) -> None:
            return None

    fallback_context = ScopeContext(
        session=cast(Any, _MinimalSession(record_graph)),
        primary=context._primary,
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )
    assert fallback_context._field_path_text(payload, ("Nested", "Leaf")) == "Nested.Leaf"


def test_semantic_session_reuses_the_loaded_project_index_and_rejects_missing_units() -> None:
    root_picture = _picture("Root")
    other_picture = _picture("Other")
    project = SattLineProject.from_programs({"Root": SattLineProgram(name="Root", code=root_picture)})
    graph = ProjectGraph(project=project)

    reused = SemanticSession(root_picture, graph=graph)

    assert reused.index is project.index
    with pytest.raises(RuntimeError, match="does not contain the base picture's program"):
        SemanticSession(other_picture, graph=graph)


def test_semantic_session_resolves_an_unknown_moduletype_through_the_target_view() -> None:
    picture = _picture("Root")
    session = SemanticSession(picture, graph=_graph_with_pictures(picture))

    result = session.resolve_moduletype("Missing")

    assert result.resolved is False
    assert result.moduletype is None
    assert result.outcome.detail == "unknown module type 'Missing'"


def test_semantic_session_resolves_inherited_moduletype_through_the_target_view() -> None:
    app = _picture("App", origin_file="App.s", origin_lib="AppLib")
    lib_type = _moduletype("LibType", origin_file="Lib.s", origin_lib="LibLib")
    lib = _picture("Lib", origin_file="Lib.s", origin_lib="LibLib", moduletypes=[lib_type])
    graph = project_graph_from_pictures(
        {"App": app, "Lib": lib},
        dependencies={"App": ("Lib",)},
        libraries={"App": "AppLib", "Lib": "LibLib"},
    )
    session = SemanticSession(app, graph=graph)

    result = session.resolve_moduletype("LibType", current_library="AppLib", current_file="App.s")

    assert result.resolved is True
    assert result.moduletype is not None
    assert result.moduletype.name == "LibType"
    assert result.moduletype.origin_file == "Lib.s"
    assert result.moduletype.origin_lib == "LibLib"
    assert result.outcome.kind is OutcomeKind.INHERITED
    assert result.outcome.detail == "target_view"
    assert result.outcome.inherited_from is not None
    assert result.outcome.inherited_from.library == "LibLib"
    assert tuple(result.outcome.provenance) == (result.outcome.inherited_from,)


def test_scope_at_backend_finds_a_scope_in_another_index_unit() -> None:
    app = _picture("App", origin_file="App.s", origin_lib="AppLib")
    lib = _picture(
        "Lib",
        origin_file="Lib.s",
        origin_lib="LibLib",
        moduletypes=[_moduletype("LibType", origin_file="Lib.s", origin_lib="LibLib")],
    )
    session = SemanticSession(app, graph=_graph_with_pictures(app, lib))
    _ = session.scope_graph

    scope = session.scope_at_backend(("LibType",))

    assert scope is not None
    assert scope.kind.value == "module_type"


def test_logical_path_for_storage_falls_back_when_context_does_not_own_the_path() -> None:
    picture = _picture("Root", locals_=[_var("A")])
    session = SemanticSession(picture)
    context = ContextBuilder(picture).build_for_basepicture()
    storage = OutcomeStorage(module_path=("Other",), segments=("A",))

    assert session.logical_path_for_storage(storage, current_context=context) == ["Root", "TypeDef:Other"]


def test_resolution_result_resolves_an_unresolved_field_on_a_mapped_alias() -> None:
    outer_type = _datatype("OuterRec", fields=[_var("Field")])
    outer = _var("Outer", "OuterRec")
    worker = _moduletype("WorkerType", parameters=[_var("Signal")], origin_file="Root.s")
    instance = _instance("Inst", "WorkerType", mappings=[_mapping("Signal", "Outer")])
    picture = _picture(
        "Root",
        locals_=[outer],
        datatypes=[outer_type],
        moduletypes=[worker],
        submodules=[instance],
        origin_file="Root.s",
    )
    builder = ContextBuilder(picture)
    context = builder.build_for_typedef(
        worker,
        instance,
        parent_context=None,
        module_path=["Root", "Inst"],
        display_module_path=["Root<BP>", "Inst<MT:WorkerType>"],
    )

    assert context.resolve_variable("Signal.Missing") == (outer, "Missing", ["Root"], ["Root<BP>"])


def test_find_var_in_scope_resolves_through_the_context_builder() -> None:
    variable = _var("A")
    picture = _picture("Root", locals_=[variable], submodules=[_single("Child")])

    assert find_var_in_scope(picture, ["Root", "Child", "Leaf"], "A") is variable
    assert find_var_in_scope(picture, [], "Missing") is None


def test_resolve_moduletype_def_returns_a_resolved_definition() -> None:
    worker = _moduletype("Worker", origin_file="Root.s")
    picture = _picture("Root", moduletypes=[worker])

    assert resolve_moduletype_def(picture, "Worker") is worker


def test_resolve_module_path_descends_into_resolved_moduletype_submodules() -> None:
    leaf = _single("Leaf")
    worker = _moduletype("WorkerType", submodules=[leaf], origin_file="Worker.s", origin_lib="WorkerLib")
    instance = _instance("Worker", "WorkerType")
    picture = _picture("Root", moduletypes=[worker], submodules=[instance])

    resolved = resolve_module_path(picture, "Worker.Leaf")

    assert resolved.node is leaf
    assert resolved.path == ["Root", "Worker", "Leaf"]
    assert resolved.current_library == "WorkerLib"
    assert resolved.current_file == "Worker.s"


def test_resolve_module_path_reports_syntax_depth_and_close_match_failures() -> None:
    picture = _picture("Root", submodules=[_single("Dilute")])

    with pytest.raises(ValueError, match="Invalid module path syntax"):
        resolve_module_path(picture, ".Child")
    with pytest.raises(ValueError, match="Invalid module path syntax"):
        resolve_module_path(picture, "Child..Leaf")
    with pytest.raises(ValueError, match="cannot continue past 'Dilute'"):
        resolve_module_path(picture, "Dilute.Leaf")
    with pytest.raises(ValueError, match="Close matches"):
        resolve_module_path(picture, "Delute")


def test_concrete_param_mappings_continues_past_parent_scopes_without_an_instance_scope() -> None:
    moduletype = _moduletype("WorkerType")
    picture = _picture("Root", locals_=[_var("A")], moduletypes=[moduletype])
    session = SemanticSession(picture)
    type_scope = session.scope_for_moduletype(moduletype)
    parent = ScopeContext(
        session=session,
        primary=session.scope_graph.root,
        fallback=type_scope,
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )
    builder = ContextBuilder(picture)

    assert builder._concrete_param_mappings(moduletype, _instance("MissingInst", "WorkerType"), parent) is None


def test_resolution_result_falls_back_to_the_formal_declaration_when_an_alias_root_has_no_declaration() -> None:
    formal = _var("Formal")
    base_outcome = ResolutionOutcome(
        kind=OutcomeKind.UNRESOLVED,
        reason=OutcomeReason.SOURCE_MISSING,
        target="Base",
        path=("Base",),
        alias_chain=(
            OutcomeLink(
                target="Base",
                source_path=("Missing",),
                source_kind=OutcomeSourceKind.VARIABLE,
            ),
        ),
    )
    base_resolution = ScopeVariableResolution(outcome=base_outcome)

    def _resolve_base(value: object, *, record_graph: object = None) -> ScopeVariableResolution:
        assert value == "Base"
        return base_resolution

    primary = _FakeLexicalScope(
        module_path=("Root",),
        resolve_variable_fn=_resolve_base,
    )
    context = ScopeContext(
        session=SemanticSession(_picture("Root")),
        primary=cast(Any, primary),
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )
    outer = _variable_resolution(
        kind=OutcomeKind.UNRESOLVED,
        path=("Base", "Field"),
        target="Base.Field",
        declaration=_declaration("Base", formal),
        mapping=cast(Any, SimpleNamespace(target_name="Base")),
    )

    assert context._resolution_result(outer, cast(Any, primary)) == (
        formal,
        "Field",
        ["Root"],
        ["Root<BP>"],
    )

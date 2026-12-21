# pyright: reportPrivateUsage=false
"""Behavior coverage for the analyzer resolution adapter.

These tests pin the adapter's public and analyzer-facing behavior: scope
resolution translation, context building, module-type resolution, strict module
paths, record lookup helpers, and the legacy graph fallbacks.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import VarRef

from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    LeafExpansion,
    LeafExpansionIssue,
    LeafIssueKind,
    LeafPath,
    MappingSourceKind,
    OutcomeKind,
    OutcomeReason,
    OutcomeStorage,
    RecordGraph,
    RecordOwner,
    RecordOwnerKind,
    ResolutionOutcome,
    SattLineProgram,
    ScopeDeclaration,
    ScopeGlobalResolution,
    ScopeMapping,
    ScopeVariableResolution,
)
from sattlint.resolution import (
    AmbiguousRecordInfo,
    ContextBuilder,
    ResolvedModulePath,
    ScopeContext,
    SemanticSession,
    expand_leaf_paths_for,
    find_nearest_declaration,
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


def test_resolve_record_type_wraps_legacy_records_and_handles_lookup_errors() -> None:
    field = SimpleNamespace(name="Field", datatype=ScalarDatatype.INTEGER, state=None, const=None)
    legacy = SimpleNamespace(name="Sample", fields_by_key={identifier_key("Field"): field})

    class _LegacyGraph:
        def __init__(self, result: object) -> None:
            self._result = result

        def record(self, _type_name: str, *, library: str | None = None) -> object:
            del library
            return self._result

    wrapped = resolve_record_type(_LegacyGraph(legacy), "Sample", library="LibA")
    assert wrapped is not None
    assert wrapped.name == "Sample"
    assert wrapped.owner.library == "LibA"
    assert wrapped.field_names == ("Field",)
    assert wrapped.field("field") is field
    assert wrapped.field("Missing") is None

    non_mapping = SimpleNamespace(name="Blank", fields_by_key=["not", "a", "mapping"])
    wrapped_blank = resolve_record_type(_LegacyGraph(non_mapping), "Blank")
    assert wrapped_blank is not None
    assert wrapped_blank.fields == ()
    assert wrapped_blank.field_names == ()

    passthrough = SimpleNamespace(field=object(), owner=object())
    assert resolve_record_type(_LegacyGraph(passthrough), "Pass") is passthrough
    assert resolve_record_type(_LegacyGraph(None), "Missing") is None
    assert resolve_record_type(object(), "Missing") is None

    class _AmbiguityError(ValueError):
        def __init__(self, libraries: tuple[str, ...]) -> None:
            super().__init__("ambiguous")
            self.libraries = libraries

    class _RaisingGraph:
        def __init__(self, error: Exception) -> None:
            self._error = error

        def record(self, _type_name: str, *, library: str | None = None) -> object:
            del library
            raise self._error

    warnings: list[AmbiguousRecordInfo] = []
    assert (
        resolve_record_type(
            _RaisingGraph(_AmbiguityError(("LibA", "LibB"))),
            "Shared",
            on_ambiguity=warnings.append,
        )
        is None
    )
    assert len(warnings) == 1
    assert warnings[0].libraries == ("LibA", "LibB")

    assert resolve_record_type(_RaisingGraph(ValueError("plain")), "Shared", on_ambiguity=warnings.append) is None
    assert len(warnings) == 1


def test_resolve_record_field_datatype_uses_legacy_field_graphs_and_translates_errors() -> None:
    variable = _var("Payload", "Record")

    class _FieldGraph:
        def __init__(self, *, fail: Exception | None = None) -> None:
            self._fail = fail

        def field(self, record_type: str, field_name: str) -> object:
            if self._fail is not None:
                raise self._fail
            if record_type == "Record" and field_name == "Leaf":
                return SimpleNamespace(datatype=ScalarDatatype.INTEGER)
            return None

    assert resolve_record_field_datatype(_FieldGraph(), variable, ["Leaf"]) is ScalarDatatype.INTEGER
    assert resolve_record_field_datatype(_FieldGraph(), variable, ["Missing"]) is None

    class _AmbiguityError(ValueError):
        def __init__(self, libraries: tuple[str, ...]) -> None:
            super().__init__("ambiguous")
            self.libraries = libraries

    warnings: list[AmbiguousRecordInfo] = []
    assert (
        resolve_record_field_datatype(
            _FieldGraph(fail=_AmbiguityError(("LibA", "LibB"))),
            variable,
            ["Leaf"],
            on_ambiguity=warnings.append,
        )
        is None
    )
    assert len(warnings) == 1
    assert warnings[0].type_name == "Record"
    assert warnings[0].libraries == ("LibA", "LibB")

    assert (
        resolve_record_field_datatype(
            _FieldGraph(fail=ValueError("plain")),
            variable,
            ["Leaf"],
            on_ambiguity=warnings.append,
        )
        is None
    )
    assert len(warnings) == 1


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


def test_expand_leaf_paths_for_legacy_policy_and_fallback_signatures() -> None:
    issues: list[Any] = []
    opaque_checks: list[bool] = []

    class _LegacyExpandGraph:
        def __init__(self, issues_in: list[SimpleNamespace]) -> None:
            self._issues = issues_in

        def expand_leaf_paths(
            self,
            _root_type: object,
            *,
            library: str | None = None,
            policy: Any = None,
        ) -> Iterable[Sequence[str]]:
            del library
            opaque_checks.append(bool(policy.is_opaque("Opaque")))
            for issue in self._issues:
                policy.on_issue(issue)
            return [["Outer", "Leaf"], ("Direct",)]

    known_issue = SimpleNamespace(kind="unknown_field", type_name="Record", libraries=("LibA",))
    unknown_issue = SimpleNamespace(kind="mystery", type_name=None, libraries=None)
    rows = expand_leaf_paths_for(
        _LegacyExpandGraph([known_issue, unknown_issue]),
        "Root",
        library="LibA",
        is_opaque=lambda _name: True,
        on_issue=issues.append,
    )

    assert rows == [("Outer", "Leaf"), ("Direct",)]
    assert opaque_checks == [True]
    assert [(item.kind, item.record, item.path) for item in issues] == [
        (LeafIssueKind.UNKNOWN_FIELD, "Record", ()),
        (LeafIssueKind.UNKNOWN_RECORD, None, ()),
    ]
    assert [tuple(candidate.library for candidate in item.candidates) for item in issues] == [
        ("LibA",),
        (),
    ]

    # A graph without an issue callback still exercises the policy's no-op arms.
    pretty = expand_leaf_paths_for(
        _LegacyExpandGraph([known_issue]),
        "Root",
        is_opaque=None,
        on_issue=None,
    )
    assert pretty == [("Outer", "Leaf"), ("Direct",)]
    assert opaque_checks == [True, False]

    class _OldSignatureGraph:
        def expand_leaf_paths(self, _root_type: object) -> list[tuple[str, ...]]:
            return [("Old",)]

    class _IterGraph:
        def iter_leaf_field_paths(self, root_type: object, *, library: str | None = None) -> list[list[str]]:
            assert root_type == "Root"
            assert library == "LibB"
            return [["Iter", "Leaf"]]

    assert expand_leaf_paths_for(_OldSignatureGraph(), "Root") == [("Old",)]
    assert expand_leaf_paths_for(_IterGraph(), "Root", library="LibB") == [("Iter", "Leaf")]
    assert expand_leaf_paths_for(object(), "Root") == []
    assert expand_leaf_paths_for(SimpleNamespace(expand_leaf_paths=None, iter_leaf_field_paths=None), "Root") == []


# ---------------------------------------------------------------------------
# SemanticSession construction and target selection
# ---------------------------------------------------------------------------


def _graph_with_pictures(*pictures: BasePicture) -> ProjectGraph:
    graph = ProjectGraph()
    for picture in pictures:
        name = picture.program_name or picture.name or picture.header.name
        graph.ast_by_name[name] = picture
        graph.source_dependencies[name.upper()] = set()
    return graph


def test_semantic_session_selects_target_by_exact_name_casefold_and_origin() -> None:
    stored = _picture("Root", origin_file="Root.s")
    stored.program_name = "Stored"
    graph = ProjectGraph()
    graph.ast_by_name["Root"] = stored
    exact = _picture("Root")
    exact.program_name = "Temp"
    assert SemanticSession(exact, graph=graph).unit_name == "Root"

    stored_case = _picture("Root", origin_file="Root.s")
    stored_case.program_name = "Stored"
    graph = ProjectGraph()
    graph.ast_by_name["Root"] = stored_case
    folded = _picture("ROOT")
    folded.program_name = "Temp"
    assert SemanticSession(folded, graph=graph).unit_name == "Root"

    origin_stored = _picture("App", origin_file="App.s", origin_lib="AppLib")
    origin_stored.program_name = "App"
    graph = ProjectGraph()
    graph.ast_by_name["App"] = origin_stored
    by_origin = _picture("Other", origin_file="App.s", origin_lib="AppLib")
    by_origin.program_name = "Temp"
    assert SemanticSession(by_origin, graph=graph).unit_name == "App"

    unmatched_stored = _picture("App", origin_file="App.s")
    unmatched_stored.program_name = "App"
    graph = ProjectGraph()
    graph.ast_by_name["App"] = unmatched_stored
    unmatched = _picture("Other")
    unmatched.program_name = "Temp"
    session = SemanticSession(unmatched, graph=graph)
    assert session.unit_name == "Temp"
    assert set(session._program_pictures) == {"Temp"}


def test_find_target_name_handles_non_matching_graphs_and_lookup_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picture = _picture("Root")
    without_graph = SemanticSession(picture)
    assert without_graph._find_target_name(programs={}) is None

    stored = _picture("Root")
    stored.program_name = "Root"
    graph = _graph_with_pictures(stored)
    session = SemanticSession(_picture("Root"), graph=graph)

    def _broken(_bp: BasePicture) -> str:
        raise KeyError("missing identity")

    monkeypatch.setattr(graph, "program_name_for", _broken)
    assert session._find_target_name(programs={"Root": SattLineProgram(name="Root", code=picture)}) == "Root"


def test_build_from_graph_falls_back_when_project_index_rejects_program_data() -> None:
    bad_picture = _picture("Root", origin_file=cast(Any, b"Root.s"))
    local_datatype = _datatype("Dup", fields=[_var("A")], origin_file="Root.s", origin_lib="Lib")
    new_datatype = _datatype("New", origin_file="New.s", origin_lib="Lib")
    local_type = _moduletype("DupType", origin_file="Root.s", origin_lib="Lib")
    new_type = _moduletype("NewType", origin_file="New.s", origin_lib="Lib")
    picture = _picture(
        "Root",
        locals_=[_var("A")],
        datatypes=[local_datatype],
        moduletypes=[local_type],
        origin_file="Root.s",
        origin_lib="Lib",
    )
    graph = ProjectGraph()
    graph.ast_by_name["Root"] = bad_picture
    graph.datatype_defs[("lib", "dup", "root.s")] = local_datatype
    graph.datatype_defs[("lib", "new", "new.s")] = new_datatype
    graph.moduletype_defs[("lib", "duptype", "root.s")] = local_type
    graph.moduletype_defs[("lib", "newtype", "new.s")] = new_type

    session = SemanticSession(picture, graph=graph)

    assert session.unit_name == "Root"
    assert session.index is not None
    assert session.record_graph.lookup_record("Dup").resolved
    assert session.record_graph.lookup_record("New").resolved
    assert session.resolve_moduletype("DupType").moduletype is local_type
    assert session.resolve_moduletype("NewType").moduletype is new_type


def test_semantic_session_property_guards_raise_when_state_is_missing() -> None:
    session = object.__new__(SemanticSession)
    session._record_graph = None
    session._scope_graph = None
    session._unit_name = None

    with pytest.raises(RuntimeError, match="no record graph"):
        _ = session.record_graph
    with pytest.raises(RuntimeError, match="no scope graph"):
        _ = session.scope_graph
    with pytest.raises(RuntimeError, match="no unit name"):
        _ = session.unit_name


def test_session_unit_caches_cover_present_and_missing_index_branches() -> None:
    app = _picture("App", origin_file="App.s", origin_lib="AppLib")
    lib = _picture("Lib", origin_file="Lib.s", origin_lib="LibLib")
    graph = _graph_with_pictures(app, lib)
    session = SemanticSession(app, graph=graph)
    lib_type = _moduletype("LibType", origin_file="Lib.s", origin_lib="LibLib")

    assert session._unit_for_definition("Lib.s", "LibLib") == "Lib"
    assert session._unit_for_definition("Unknown.s", "UnknownLib") is None
    assert session.record_graph_for() is session.record_graph

    lib_records = session.record_graph_for(lib_type)
    assert session.index is not None
    assert lib_records is session.index.type_graph("Lib")
    assert session.record_graph_for(lib_type) is lib_records
    assert session._record_graph_for_unit("Missing") is session.record_graph

    lib_scopes = session.scope_graph_for(lib_type)
    assert lib_scopes is session.scope_graph_for(lib_type)
    assert lib_scopes.scope_at(("LibType",)).scope is not None
    assert session._scope_graph_for_unit("Missing") is session.scope_graph

    index = session.index
    session._index = None
    try:
        assert session._unit_for_definition("Lib.s", "LibLib") is None
        assert session._record_graph_for_unit("NoIndexUnit") is session.record_graph
        assert session._scope_graph_for_unit("NoIndexUnit") is session.scope_graph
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
        env={},
        param_mappings={},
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


def test_scope_at_backend_falls_back_to_raw_picture_graph_without_index() -> None:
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
    assert session._raw_scope_graph is not None
    assert session.scope_at_backend(("Missing",)) is None


# ---------------------------------------------------------------------------
# ScopeContext parser-backed construction and defensive guards
# ---------------------------------------------------------------------------


def test_parser_backed_scope_requires_session_and_guards_missing_primary() -> None:
    picture = _picture("Root", locals_=[_var("A")])
    session = SemanticSession(picture)
    root = session.scope_graph.root

    with pytest.raises(RuntimeError, match="parser-backed scope requires a semantic session"):
        ScopeContext(
            primary=root,
            module_path=["Root"],
            display_module_path=["Root<BP>"],
        )

    context = ContextBuilder(picture).build_for_basepicture()
    assert context.env[identifier_key("A")].name == "A"
    assert context.param_mappings == {}
    assert context.moduleparameter_keys == frozenset()

    context._primary = None
    context._param_mappings = None
    with pytest.raises(RuntimeError, match="scope context has no lexical scope"):
        _ = context.param_mappings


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


def test_scope_private_helpers_cover_legacy_guards_and_fallbacks() -> None:
    picture = _picture("Root", locals_=[_var("A")])
    context = ContextBuilder(picture).build_for_basepicture()
    legacy = ScopeContext(
        env={identifier_key("A"): picture.localvariables[0]},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )
    fallback_legacy = ScopeContext(
        primary=None,
        fallback=context._primary,
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )

    assert context._some_scope() is context._primary
    assert legacy._some_scope() is None
    assert fallback_legacy._some_scope() is context._primary
    with pytest.raises(RuntimeError, match="scope context has no semantic session"):
        legacy._record_graph()
    assert legacy._source_variable(OutcomeStorage(module_path=("Root",), segments=("A",)), None) is None
    assert legacy._build_param_mappings() == {}
    assert context._source_variable(OutcomeStorage(module_path=("Root",), segments=()), None) is None
    assert context._source_variable(OutcomeStorage(module_path=("Root",), segments=("Missing",)), None) is None
    assert (
        context._source_variable(OutcomeStorage(module_path=("Missing",), segments=("A",)), None)
        is picture.localvariables[0]
    )
    assert context._field_path_text(_var("A"), ("Missing",)) == "Missing"
    assert legacy._field_path_text(_var("A"), ("Z",)) == "Z"
    assert (
        context._field_path_text(
            _var("A"),
            (),
            OutcomeStorage(module_path=("Root",), segments=("A",), field_offset=("Z",)),
        )
        == "Z"
    )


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


def test_legacy_from_resolution_covers_storage_declaration_and_alias_branches() -> None:
    picture = _picture("Root", locals_=[_var("A")], submodules=[_single("Child")])
    session = SemanticSession(picture)
    context = ContextBuilder(picture).build_for_basepicture()
    lexical = cast(Any, context._primary)

    missing_storage = OutcomeStorage(module_path=("Root",), segments=("Missing",))
    missing = _variable_resolution(
        path=("Missing", "Field"),
        target="Missing.Field",
        source_storage=missing_storage,
    )
    assert context._legacy_from_resolution(missing, lexical) == (None, "Field", ["Root"], ["Root<BP>"])

    root_var = picture.localvariables[0]
    no_path = _variable_resolution(
        kind=OutcomeKind.UNRESOLVED,
        declaration=_declaration("A", root_var),
        field_offset=("Field",),
    )
    assert context._legacy_from_resolution(no_path, lexical) == (root_var, "Field", ["Root"], ["Root<BP>"])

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
    resolved = child_context._legacy_from_resolution(declaration_result, session.scope_graph.root)
    assert resolved == (root_var, "", ["Root"], ["Root<BP>"])


def test_legacy_from_resolution_handles_alias_base_branches() -> None:
    picture = _picture("Root", locals_=[_var("Outer")])
    context = ContextBuilder(picture).build_for_basepicture()
    lexical = cast(Any, context._primary)

    mapping = cast(Any, SimpleNamespace(target_name="Input"))
    base_not_resolved = _variable_resolution(
        kind=OutcomeKind.UNRESOLVED,
        path=("Missing", "Field"),
        target="Missing.Field",
        mapping=mapping,
    )
    assert context._legacy_from_resolution(base_not_resolved, lexical) == (None, "Field", ["Root"], ["Root<BP>"])

    base_result = _variable_resolution(
        kind=OutcomeKind.UNRESOLVED,
        path=("Base", "Field"),
        target="Base.Field",
        source_storage=OutcomeStorage(module_path=("Root",), segments=("Base",)),
    )

    def _base_result(_value: object, *, record_graph: object = None) -> ScopeVariableResolution:
        return base_result

    fake_lexical = _FakeLexicalScope(resolve_variable_fn=_base_result)
    base_var_none = _variable_resolution(
        kind=OutcomeKind.UNRESOLVED,
        path=("Base", "Field"),
        target="Outer.Field",
        mapping=mapping,
    )
    assert context._legacy_from_resolution(base_var_none, cast(Any, fake_lexical)) == (
        None,
        "Field",
        ["Root"],
        ["Root<BP>"],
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


def test_resolve_variable_reports_unresolved_when_primary_scope_is_absent() -> None:
    context = ContextBuilder(_picture("Root")).build_for_basepicture()
    context._primary = None

    result = context.resolve_variable("Field.Value")

    assert result == (None, "Value", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("Field.Value") is result


def test_resolve_global_name_translates_storage_scope_and_own_path() -> None:
    picture = _picture("Root", locals_=[_var("Actual")])
    session = SemanticSession(picture)
    actual = picture.localvariables[0]
    root_context = ContextBuilder(picture).build_for_basepicture()

    assert root_context.resolve_global_name("") == (None, ["Root"], ["Root<BP>"])
    root_context.session = None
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


def test_nearest_declaration_covers_session_guard_and_parser_lookup() -> None:
    picture = _picture("Root", locals_=[_var("A")])
    context = ContextBuilder(picture).build_for_basepicture()
    variable = picture.localvariables[0]

    assert context.nearest_declaration("A") == (variable, ["Root"], ["Root<BP>"])
    assert context.nearest_declaration("Missing") is None

    context.session = None
    assert context.nearest_declaration("A") is None


def test_with_path_preserves_legacy_state_and_disables_lexical_ownership() -> None:
    variable = _var("A")
    legacy = ScopeContext(
        env={identifier_key("A"): variable},
        param_mappings={identifier_key("A"): (variable, "Suffix", ["Root"], ["Root<BP>"])},
        moduleparameter_keys=frozenset({identifier_key("A")}),
        module_path=["Root"],
        display_module_path=["Root<BP>"],
        current_library="LibA",
        current_file="Root.s",
    )
    legacy.submodule_mapped_source_keys = {("Root",)}
    child = legacy.with_path(["Root", "Child"], ["Root<BP>", "Child<SM>"])

    assert child.env is legacy.env
    assert child.param_mappings is legacy.param_mappings
    assert child.moduleparameter_keys == legacy.moduleparameter_keys
    assert child.current_library == "LibA"
    assert child.current_file == "Root.s"
    assert child.parent_context is legacy
    assert child.submodule_mapped_source_keys == {("Root",)}
    assert child.resolve_variable("A")[0] is variable

    parser_context = ContextBuilder(_picture("Root", locals_=[variable])).build_for_basepicture()
    parser_context.submodule_mapped_source_keys = {("Root", "Child")}
    parser_child = parser_context.with_path(["Root", "Child"], ["Root<BP>", "Child<SM>"])

    assert parser_child._owns_lexical_scopes is False
    assert parser_child._own_logical_path(("Root",)) is None
    assert parser_child.logical_path_for_backend(("Root",)) == ["Root"]
    assert parser_child.submodule_mapped_source_keys == {("Root", "Child")}


def test_find_nearest_declaration_skips_non_mapping_env_and_continues_upward() -> None:
    variable = _var("A")
    parent = SimpleNamespace(
        env={identifier_key("A"): variable},
        module_path=["Root"],
        display_module_path=["Root<BP>"],
        parent_context=None,
    )
    child = SimpleNamespace(env=["not", "a", "mapping"], parent_context=parent)
    child_without_paths = SimpleNamespace(env={identifier_key("A"): variable}, parent_context=None)

    assert find_nearest_declaration(child, "A") == (variable, ["Root"], ["Root<BP>"])
    assert find_nearest_declaration(SimpleNamespace(env=None), "A") is None
    assert find_nearest_declaration(child_without_paths, "A") == (variable, [], [])


# ---------------------------------------------------------------------------
# ContextBuilder synthetic scopes, mappings, and module path resolution
# ---------------------------------------------------------------------------


def test_context_builder_synthetic_scope_deduplicates_locals_and_builds_fallback() -> None:
    builder = ContextBuilder(_picture("Root", locals_=[_var("RootOnly")]))

    lexical, fallback = builder._synthetic_scope(
        module_path=["Root", "Child"],
        submodules=[_single("Child")],
        moduletype_defs=[],
        parent_context=None,
    )
    assert lexical is not None
    assert lexical.kind.value == "single_module"
    assert fallback is None

    duplicated = _var("X")
    legacy = ScopeContext(
        env={"A": duplicated, "B": duplicated},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )
    worker = _moduletype("Worker")
    rewritten, worker_scope = builder._synthetic_scope(
        module_path=["Wrong", "Child"],
        submodules=[_single("Child")],
        moduletype_defs=[worker],
        parent_context=legacy,
    )
    assert rewritten is not None
    assert rewritten.kind.value == "single_module"
    assert worker_scope is not None
    assert worker_scope.kind.value == "module_type"


def test_adopt_synthetic_scope_deduplicates_legacy_environment_values() -> None:
    duplicated = _var("X")
    legacy = ScopeContext(
        env={"A": duplicated, "B": duplicated},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )
    builder = ContextBuilder(_picture("Root"))

    lexical, session = builder._adopt_synthetic_scope(
        module_path=["Root"],
        submodules=[],
        moduletype_defs=[],
        parent_context=legacy,
    )

    assert lexical is not None
    assert list(lexical.declarations) == [identifier_key("X")]
    assert session.unit_name == "Root"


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


def test_legacy_from_resolution_uses_own_path_without_a_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picture = _picture("Root", locals_=[_var("Actual")])
    actual = picture.localvariables[0]
    context = ContextBuilder(picture).build_for_basepicture()
    lexical = cast(Any, context._primary)

    def _source(_storage: OutcomeStorage, _lexical: object) -> Variable:
        return actual

    monkeypatch.setattr(context, "_source_variable", _source)
    context.session = None
    storage = OutcomeStorage(module_path=("Root",), segments=("Actual",))
    resolution = _variable_resolution(path=("Actual",), target="Actual", source_storage=storage)

    assert context._legacy_from_resolution(resolution, lexical) == (
        actual,
        "",
        ["Root"],
        ["Root<BP>"],
    )


def test_legacy_from_resolution_updates_logical_path_without_session_display() -> None:
    picture = _picture("Root", locals_=[_var("RootVar")], submodules=[_single("Child")])
    root_var = picture.localvariables[0]
    session = SemanticSession(picture)
    root_context = ContextBuilder(picture).build_for_basepicture()
    child_context = root_context.with_path(["Root", "Child"], ["Root<BP>", "Child<SM>"])
    child_context.session = None
    lexical = cast(Any, session.scope_graph.root)
    resolution = _variable_resolution(
        kind=OutcomeKind.UNRESOLVED,
        path=("RootVar",),
        target="RootVar",
        declaration=_declaration("RootVar", root_var),
    )

    assert child_context._legacy_from_resolution(resolution, lexical) == (
        root_var,
        "",
        ["Root"],
        ["Root<BP>", "Child<SM>"],
    )

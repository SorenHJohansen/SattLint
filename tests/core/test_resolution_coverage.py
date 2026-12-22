"""Behavior coverage for scope lookup, aliases, and module-type resolution.

Each test pins the divergent result of a lookup rule: what a scope finds, what
it must not find, and which definition a module-type or module-path lookup
selects when several candidates exist.
"""

from __future__ import annotations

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

from sattlint.resolution import CanonicalPath, ContextBuilder, ScopeContext, SemanticSession, find_nearest_declaration
from sattlint.resolution import resolve_module_path as resolve_module_by_strict_path
from sattlint.utils.casefolding import identifier_key
from tests.helpers.alias_links import find_all_aliases, find_all_aliases_upstream


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _var(name: str, datatype: ScalarDatatype | str = ScalarDatatype.INTEGER) -> Variable:
    return Variable(name=name, datatype=datatype)


def _single(name: str, *, locals_: list[Variable] | None = None) -> SingleModule:
    return SingleModule(header=_header(name), moduledef=None, localvariables=locals_ or [])


def _datatype(name: str, fields: list[Variable]) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=fields,
    )


def _mapping(target: str, source: str) -> ParameterMapping:
    return ParameterMapping(
        target=VarRef(name=target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=VarRef(name=source),
        source_literal=None,
    )


def _worker_instance_context(
    *,
    parameters: list[Variable],
    mappings: list[ParameterMapping],
    root_variables: list[Variable],
    datatypes: list[DataType] | None = None,
) -> tuple[ContextBuilder, ScopeContext, ModuleTypeDef, ScopeContext]:
    worker = ModuleTypeDef(
        name="WorkerType",
        moduleparameters=parameters,
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    instance = ModuleTypeInstance(
        header=_header("Inst"),
        moduletype_name="WorkerType",
        parametermappings=mappings,
    )
    picture = BasePicture(
        header=_header("Root"),
        datatype_defs=datatypes or [],
        moduletype_defs=[worker],
        localvariables=root_variables,
        submodules=[instance],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )
    builder = ContextBuilder(picture)
    root = builder.build_for_basepicture()
    context = builder.build_for_typedef(
        worker,
        instance,
        root,
        module_path=["Root", "Inst"],
        display_module_path=["Root<BP>", "Inst<MT:WorkerType>"],
    )
    return builder, root, worker, context


def test_canonical_path_key_is_cached_and_matches_segment_identity() -> None:
    path = CanonicalPath(("BasePicture", "StartMaster", "Record"))

    expected = tuple(identifier_key(segment) for segment in path.segments)
    assert path.key() == expected
    assert path.key() is path.key()
    assert path.join("Field").key() == (*expected, identifier_key("Field"))


# ---------------------------------------------------------------------------
# ScopeContext: parameter mappings, shadowing, and ancestry
# ---------------------------------------------------------------------------


def test_parameter_mapping_rebuilds_the_field_prefix_in_every_combination() -> None:
    source = _var("Dv")
    session = SemanticSession(BasePicture(header=_header("Root"), localvariables=[source]))
    declaration = ["Root"], ["Root<BP>"]
    context = ScopeContext(
        session=session,
        primary=session.scope_graph.root,
        mapping_overrides={
            identifier_key("Signal"): (source, "I.WT001", *declaration),
            identifier_key("Whole"): (source, "I.Mapped", *declaration),
            identifier_key("Bare"): (source, "", *declaration),
        },
        module_path=["Root", "Child"],
        display_module_path=["Root<BP>", "Child<SM>"],
    )

    mapped_with_field = context.resolve_variable("Signal.Comp.value")
    assert mapped_with_field == (source, "I.WT001.Comp.value", ["Root"], ["Root<BP>"])
    # A second lookup is served from the resolution cache and keeps the tuple.
    assert context.resolve_variable("Signal.Comp.value") is mapped_with_field

    assert context.resolve_variable("Whole") == (source, "I.Mapped", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("Bare.Comp.value") == (source, "Comp.value", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("Bare") == (source, "", ["Root"], ["Root<BP>"])


def test_single_module_scope_shadows_its_own_declarations_and_blocks_ancestors() -> None:
    outer = _var("Shared")
    inner = _var("Shared")
    local = _var("Local")
    ancestor_only = _var("AncestorOnly")
    child_module = _single("Child", locals_=[inner, local])
    picture = BasePicture(
        header=_header("Root"),
        localvariables=[outer, ancestor_only],
        submodules=[child_module],
    )
    builder = ContextBuilder(picture)
    root = builder.build_for_basepicture()
    child = builder.build_for_single(
        child_module,
        root,
        ["Root", "Child"],
        ["Root<BP>", "Child<SM>"],
    )

    assert root.resolve_variable("Shared") == (outer, "", ["Root"], ["Root<BP>"])
    assert root.resolve_variable("Missing") == (None, "", ["Root"], ["Root<BP>"])

    assert child.resolve_variable("Shared") == (inner, "", ["Root", "Child"], ["Root<BP>", "Child<SM>"])
    assert child.resolve_variable("Local") == (local, "", ["Root", "Child"], ["Root<BP>", "Child<SM>"])
    # A single module is a lookup boundary: parent locals are not visible.
    assert child.resolve_variable("AncestorOnly") == (
        None,
        "",
        ["Root", "Child"],
        ["Root<BP>", "Child<SM>"],
    )


def test_frame_scope_lookup_delegates_to_the_parent_and_ignores_frame_locals() -> None:
    outer = _var("Outer")
    frame_parameter = _var("FrameParam")
    frame_local = _var("FrameLocal")
    frame = FrameModule(
        header=_header("Area"),
        moduleparameters=[frame_parameter],
        localvariables=[frame_local],
        submodules=[],
    )
    picture = BasePicture(
        header=_header("Root"),
        localvariables=[outer],
        submodules=[frame],
    )
    builder = ContextBuilder(picture)
    root = builder.build_for_basepicture()
    context = builder.build_for_frame(
        frame,
        root,
        ["Root", "Area"],
        ["Root<BP>", "Area<FM>"],
    )

    assert context.resolve_variable("Outer") == (outer, "", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("FrameParam") == (None, "", ["Root", "Area"], ["Root<BP>", "Area<FM>"])
    assert context.resolve_variable("FrameLocal") == (None, "", ["Root", "Area"], ["Root<BP>", "Area<FM>"])


def test_moduletype_instance_mapping_resolves_formal_references_to_caller_storage() -> None:
    inner = _datatype("Inner", [_var("Leaf", ScalarDatatype.BOOLEAN)])
    outer_type = _datatype("OuterRec", [_var("Field"), _var("Nested", "Inner")])
    outer = _var("Outer", "OuterRec")
    _builder, _root, _worker, context = _worker_instance_context(
        parameters=[_var("Signal"), _var("NestedInput"), _var("Whole")],
        mappings=[
            _mapping("Signal", "Outer"),
            _mapping("NestedInput", "Outer.Nested"),
            _mapping("Whole", "Outer"),
        ],
        root_variables=[outer],
        datatypes=[outer_type, inner],
    )

    assert context.param_mappings[identifier_key("Signal")][:2] == (outer, "")
    assert context.param_mappings[identifier_key("NestedInput")][:2] == (outer, "Nested")

    assert context.resolve_variable("Signal") == (outer, "", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("Signal.Field") == (outer, "Field", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("Whole.Leaf") == (outer, "Leaf", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("NestedInput.Leaf") == (outer, "Nested.Leaf", ["Root"], ["Root<BP>"])
    assert context.resolve_variable("Signal.Missing") == (outer, "Missing", ["Root"], ["Root<BP>"])


def test_scope_context_without_a_module_path_reports_empty_own_paths() -> None:
    outer = _var("Outer")
    session = SemanticSession(BasePicture(header=_header("Root"), localvariables=[outer]))
    context = ScopeContext(
        session=session,
        primary=session.scope_graph.root,
        module_path=[],
        display_module_path=[],
    )

    assert context.resolve_variable("Outer") == (outer, "", [], [])
    assert context.resolve_variable("Outer.Inner") == (outer, "Inner", [], [])
    assert context.resolve_variable("Missing") == (None, "", [], [])


def test_nearest_declaration_returns_the_declaring_parser_scope_and_skips_mapping_sources() -> None:
    root_only = _var("RootOnly")
    _builder, root, worker, context = _worker_instance_context(
        parameters=[_var("Signal")],
        mappings=[_mapping("Signal", "RootOnly")],
        root_variables=[root_only],
    )
    formal = worker.moduleparameters[0]

    assert find_nearest_declaration(context, "Signal") == (
        formal,
        ["Root", "Inst"],
        ["Root<BP>", "Inst<MT:WorkerType>"],
    )
    assert find_nearest_declaration(context, "signal") == (
        formal,
        ["Root", "Inst"],
        ["Root<BP>", "Inst<MT:WorkerType>"],
    )
    # A mapping source is not a declaration in the instance scope.
    assert find_nearest_declaration(context, "RootOnly") is None
    assert find_nearest_declaration(root, "RootOnly") == (root_only, ["Root"], ["Root<BP>"])
    assert find_nearest_declaration(context, "Missing") is None

    assert context.nearest_declaration("Signal") == (formal, ["Root", "Inst"], ["Root<BP>", "Inst<MT:WorkerType>"])
    assert context.nearest_declaration("Missing") is None


def test_resolve_global_name_climbs_declaration_scopes_and_ignores_mappings() -> None:
    root_only = _var("RootOnly")
    mapped_source = _var("Mapped")
    _builder, root, worker, context = _worker_instance_context(
        parameters=[_var("Signal")],
        mappings=[_mapping("Signal", "Mapped")],
        root_variables=[root_only, mapped_source],
    )
    formal = worker.moduleparameters[0]

    assert root.resolve_global_name("") == (None, ["Root"], ["Root<BP>"])
    assert root.resolve_global_name("RootOnly") == (root_only, ["Root"], ["Root<BP>"])
    # GLOBAL climbs from a module-type instance to the caller scope.
    assert context.resolve_global_name("RootOnly") == (root_only, ["Root"], ["Root<BP>"])
    # The formal declaration wins; the mapping source is not returned.
    assert context.resolve_global_name("Signal") == (
        formal,
        ["Root", "Inst"],
        ["Root<BP>", "Inst<MT:WorkerType>"],
    )
    assert context.resolve_global_name("Mapped") == (mapped_source, ["Root"], ["Root<BP>"])
    assert context.resolve_global_name("Missing") == (None, ["Root", "Inst"], ["Root<BP>", "Inst<MT:WorkerType>"])


# ---------------------------------------------------------------------------
# Module lookup and module paths
# ---------------------------------------------------------------------------


def test_strict_path_strips_the_basepicture_prefix() -> None:
    bp = BasePicture(
        header=_header("BasePicture"),
        submodules=[SingleModule(header=_header("Child"), moduledef=None)],
    )

    resolved = resolve_module_by_strict_path(bp, "basepicture.Child")

    assert resolved.path == ["BasePicture", "Child"]
    assert resolved.display_path_str == "BasePicture.Child"


def test_strict_path_rejects_a_prefix_that_leaves_no_segment() -> None:
    bp = BasePicture(header=_header("BasePicture"), submodules=[])

    with pytest.raises(ValueError, match="cannot point to BasePicture itself"):
        resolve_module_by_strict_path(bp, "BasePicture.")


def test_strict_path_without_details_reports_a_plain_missing_segment() -> None:
    bp = BasePicture(
        header=_header("Root"),
        submodules=[SingleModule(header=_header("Child"), moduledef=None)],
    )

    with pytest.raises(ValueError, match=r"Unknown module path segment 'Absent' under 'Root'"):
        resolve_module_by_strict_path(bp, "Absent", detailed=False)


# ---------------------------------------------------------------------------
# Alias traversal
# ---------------------------------------------------------------------------


def _alias_names(aliases: list[tuple[Variable, str]]) -> set[tuple[str, str]]:
    return {(variable.name, prefix) for variable, prefix in aliases}


def test_find_all_aliases_stops_a_self_link_after_one_prefixed_alias() -> None:
    root = _var("Root")
    child = _var("Child")

    # A mapping whose source is its own target must not extend the prefix forever.
    aliases = find_all_aliases(root, [(root, root, "Loop"), (root, child, "Next")])

    assert _alias_names(aliases) == {("Child", "Next"), ("Child", "Loop.Next")}


def test_find_all_aliases_deduplicates_repeated_links_and_keeps_accumulated_prefixes() -> None:
    root = _var("Root")
    middle = _var("Middle")
    leaf = _var("Leaf")
    sibling = _var("Sibling")
    shared = _var("Shared")

    # The same mapping link twice must still yield one alias.
    assert find_all_aliases(root, [(root, middle, "M"), (root, middle, "M")]) == [(middle, "M")]

    # An empty mapping name keeps the prefix the walk already accumulated.
    assert _alias_names(find_all_aliases(root, [(root, middle, "Outer"), (middle, leaf, "")])) == {
        ("Middle", "Outer"),
        ("Leaf", "Outer"),
    }

    # A diamond must converge on the shared descendant once.
    diamond = find_all_aliases(
        root,
        [
            (root, middle, "X"),
            (root, sibling, "X"),
            (middle, shared, "X"),
            (sibling, shared, "X"),
        ],
    )
    assert _alias_names(diamond) == {
        ("Middle", "X"),
        ("Sibling", "X"),
        ("Shared", "X.X"),
    }
    assert len(diamond) == 3


def test_find_all_aliases_upstream_deduplicates_and_handles_empty_prefixes() -> None:
    root = _var("Root")
    child = _var("Child")
    leaf = _var("Leaf")

    assert find_all_aliases_upstream(child, [(root, child, "M"), (root, child, "M")]) == [(root, "M")]
    assert find_all_aliases_upstream(child, [(root, child, "")]) == [(root, "")]
    assert find_all_aliases_upstream(leaf, [(root, child, "A"), (child, leaf, "B")]) == [
        (child, "B"),
        (root, "A.B"),
    ]


def test_scope_context_caches_path_tuples_and_nearest_declaration_lookups() -> None:
    shared = _var("Shared")
    child_module = _single("Child", locals_=[shared])
    picture = BasePicture(
        header=_header("Root"),
        submodules=[child_module],
    )
    builder = ContextBuilder(picture)
    root = builder.build_for_basepicture()
    context = builder.build_for_single(
        child_module,
        root,
        ["Root", "Child"],
        ["Root<BP>", "Child<SM>"],
    )

    assert context.module_path_tuple == ("Root", "Child")
    assert context.display_module_path_tuple == ("Root<BP>", "Child<SM>")

    first = find_nearest_declaration(context, "Shared")
    second = find_nearest_declaration(context, "shared")
    assert first == (shared, ["Root", "Child"], ["Root<BP>", "Child<SM>"])
    assert second is first

    assert find_nearest_declaration(context, "Missing") is None
    assert find_nearest_declaration(context, "missing") is None

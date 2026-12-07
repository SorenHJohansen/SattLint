"""Behavior coverage for scope lookup, aliases, and module-type resolution.

Each test pins the divergent result of a lookup rule: what a scope finds, what
it must not find, and which definition a module-type or module-path lookup
selects when several candidates exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    Variable,
)

from sattlint.models.project_graph import ProjectGraph
from sattlint.resolution._alias_utils import find_all_aliases, find_all_aliases_upstream
from sattlint.resolution.common import (
    ModuleTypeResolutionCache,
    find_module_by_name,
    get_module_path,
    resolve_module_by_strict_path,
    select_moduletype_def_strict,
)
from sattlint.resolution.moduletype_index import build_moduletype_index
from sattlint.resolution.scope import ScopeContext, find_nearest_declaration
from sattlint.utils.casefolding import identifier_key


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _var(name: str) -> Variable:
    return Variable(name=name, datatype=ScalarDatatype.INTEGER)


def _scope(
    *,
    env: dict[str, Variable] | None = None,
    param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]] | None = None,
    module_path: list[str],
    display_module_path: list[str] | None = None,
    parent_context: ScopeContext | None = None,
) -> ScopeContext:
    return ScopeContext(
        env={} if env is None else env,
        param_mappings={} if param_mappings is None else param_mappings,
        module_path=module_path,
        display_module_path=module_path if display_module_path is None else display_module_path,
        parent_context=parent_context,
    )


def _as_submodules(
    nodes: list[object],
) -> list[SingleModule | FrameModule | ModuleTypeInstance]:
    return cast(list[SingleModule | FrameModule | ModuleTypeInstance], nodes)


# ---------------------------------------------------------------------------
# ScopeContext: parameter mappings, shadowing, and ancestry
# ---------------------------------------------------------------------------


def test_parameter_mapping_rebuilds_the_field_prefix_in_every_combination() -> None:
    source = _var("Dv")
    declaration = ["Root"], ["Root<BP>"]
    context = _scope(
        param_mappings={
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


def test_scope_env_shadows_parent_and_unknown_names_walk_to_the_root() -> None:
    outer = _var("Shared")
    inner = _var("Shared")
    root = _scope(env={identifier_key("Shared"): outer}, module_path=["Root"], display_module_path=["Root<BP>"])
    child = _scope(
        env={identifier_key("Shared"): inner, identifier_key("Local"): _var("Local")},
        module_path=["Root", "Child"],
        display_module_path=["Root<BP>", "Child<SM>"],
        parent_context=root,
    )

    resolved, field_path, module_path, display_path = child.resolve_variable("Shared")
    assert resolved is inner
    assert field_path == ""
    assert module_path == ["Root", "Child"]
    assert display_path == ["Root<BP>", "Child<SM>"]

    # Not declared anywhere: the unresolved result propagates from the root.
    assert child.resolve_variable("Missing") == (None, "", ["Root"], ["Root<BP>"])


def test_absolute_module_path_reference_resolves_against_the_matching_ancestor() -> None:
    root_var = _var("RootVar")
    mid_var = _var("MidVar")
    root = _scope(env={identifier_key("RootVar"): root_var}, module_path=["Root"])
    mid = _scope(env={identifier_key("MidVar"): mid_var}, module_path=["Root", "Mid"], parent_context=root)
    leaf = _scope(module_path=["Root", "Mid", "Leaf"], parent_context=mid)

    assert leaf.resolve_variable("Root.Mid.MidVar")[0] is mid_var
    assert leaf.resolve_variable("Root.RootVar")[0] is root_var

    # A prefix that matches nothing falls through to the ordinary parent walk.
    assert leaf.resolve_variable("Nope.LeafVar")[0] is None

    # A matching prefix whose remainder is unresolved continues to the next
    # ancestor instead of stopping.
    unresolved = leaf.resolve_variable("Root.UnknownVar")
    assert unresolved[0] is None
    assert unresolved[1] == "UnknownVar"


def test_scope_without_a_module_path_does_not_recurse_on_its_own_absolute_reference() -> None:
    context = _scope(module_path=[], display_module_path=[])

    assert context.resolve_variable("Outer.Inner") == (None, "Inner", [], [])


def test_nearest_declaration_returns_the_declaring_scope_and_ignores_aliases() -> None:
    outer = _var("RootOnly")
    shadow_root = _var("Shared")
    shadow_child = _var("Shared")
    root = _scope(
        env={identifier_key("RootOnly"): outer, identifier_key("Shared"): shadow_root},
        module_path=["Root"],
        display_module_path=["Root<BP>"],
    )
    alias_source = _var("AliasSource")
    child = _scope(
        env={identifier_key("Shared"): shadow_child},
        param_mappings={identifier_key("Signal"): (alias_source, "", ["Root"], ["Root<BP>"])},
        module_path=["Root", "Child"],
        display_module_path=["Root<BP>", "Child<SM>"],
        parent_context=root,
    )

    assert find_nearest_declaration(child, "Shared") == (shadow_child, ["Root", "Child"], ["Root<BP>", "Child<SM>"])
    assert find_nearest_declaration(child, "rootonly") == (outer, ["Root"], ["Root<BP>"])
    # An alias is not a declaration, so the nearest declaration lookup skips it
    # while the mapping-aware resolution still follows it.
    assert find_nearest_declaration(child, "Signal") is None
    assert child.resolve_variable("Signal")[0] is alias_source
    assert find_nearest_declaration(child, "Missing") is None

    assert child.nearest_declaration("RootOnly") == (outer, ["Root"], ["Root<BP>"])
    assert child.nearest_declaration("Missing") is None


def test_resolve_global_name_searches_env_only_and_reports_its_own_location() -> None:
    root_var = _var("RootOnly")
    local_var = _var("Local")
    mapping_source = _var("Mapped")
    root = _scope(env={identifier_key("RootOnly"): root_var}, module_path=["Root"], display_module_path=["Root<BP>"])
    child = _scope(
        env={identifier_key("Local"): local_var},
        param_mappings={identifier_key("Signal"): (mapping_source, "", ["Root"], ["Root<BP>"])},
        module_path=["Root", "Child"],
        display_module_path=["Root<BP>", "Child<SM>"],
        parent_context=root,
    )

    assert child.resolve_global_name("") == (None, ["Root", "Child"], ["Root<BP>", "Child<SM>"])
    assert child.resolve_global_name("Local")[0] is local_var
    assert child.resolve_global_name("RootOnly")[0] is root_var
    # GLOBAL lookup ignores parameter mappings.
    assert child.resolve_global_name("Signal")[0] is None
    assert child.resolve_global_name("Missing")[0] is None


# ---------------------------------------------------------------------------
# Module lookup and module paths
# ---------------------------------------------------------------------------


def _nested_picture() -> tuple[BasePicture, SingleModule, FrameModule, ModuleTypeInstance, SingleModule]:
    deep = SingleModule(header=_header("Deep"), moduledef=None)
    frame = FrameModule(header=_header("Frame"), submodules=[deep])
    instance = ModuleTypeInstance(header=_header("Inst"), moduletype_name="AnyType")
    middle = SingleModule(header=_header("Middle"), submodules=[instance, frame])
    bp = BasePicture(header=_header("Root"), submodules=[middle])
    return bp, middle, frame, instance, deep


def test_find_module_by_name_searches_single_and_frame_descendants() -> None:
    bp, middle, frame, instance, deep = _nested_picture()

    assert find_module_by_name(bp, "middle") is middle
    assert find_module_by_name(bp, "frame") is frame
    assert find_module_by_name(bp, "deep") is deep
    # An instance has no submodules to search, but is still found itself.
    assert find_module_by_name(bp, "inst") is instance
    assert find_module_by_name(bp, "absent") is None


def test_get_module_path_walks_nested_modules_and_returns_empty_when_absent() -> None:
    bp, middle, frame, instance, deep = _nested_picture()

    assert get_module_path(bp, middle) == ["Root", "Middle"]
    assert get_module_path(bp, instance) == ["Root", "Middle", "Inst"]
    assert get_module_path(bp, frame) == ["Root", "Middle", "Frame"]
    assert get_module_path(bp, deep) == ["Root", "Middle", "Frame", "Deep"]
    assert get_module_path(bp, SingleModule(header=_header("Detached"), moduledef=None)) == []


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


def test_strict_path_rejects_a_blank_segment() -> None:
    bp = BasePicture(
        header=_header("BasePicture"),
        submodules=[SingleModule(header=_header("Child"), moduledef=None)],
    )

    with pytest.raises(ValueError, match="Invalid module path syntax"):
        resolve_module_by_strict_path(bp, "Child. .Leaf")


def test_strict_path_rejects_ambiguous_sibling_segments() -> None:
    bp = BasePicture(
        header=_header("Root"),
        submodules=[
            SingleModule(header=_header("Dup"), moduledef=None),
            SingleModule(header=_header("Dup"), moduledef=None),
        ],
    )

    with pytest.raises(ValueError, match="Ambiguous module path segment 'Dup'"):
        resolve_module_by_strict_path(bp, "Dup")


def test_unknown_segment_details_resolve_instance_labels_and_fall_back() -> None:
    worker_type = ModuleTypeDef(name="WorkerType", origin_lib="Lib", origin_file="Worker.s")
    bp = BasePicture(
        header=_header("Root"),
        moduletype_defs=[worker_type],
        submodules=[
            ModuleTypeInstance(header=_header("Known"), moduletype_name="WorkerType"),
            ModuleTypeInstance(header=_header("Broken"), moduletype_name="NoSuchType"),
        ],
    )

    with pytest.raises(ValueError, match="Valid next segments") as exc_info:
        resolve_module_by_strict_path(bp, "Absent")

    message = str(exc_info.value)
    assert "Known (Lib:WorkerType (Worker.s))" in message
    assert "Broken (NoSuchType)" in message


@pytest.mark.parametrize(
    ("typedef_lib", "typedef_file", "expected_lib", "expected_file"),
    [
        ("TypeLib", "Type.s", "TypeLib", "Type.s"),
        ("TypeLib", None, "TypeLib", "Root.s"),
        (None, "Type.s", "RootLib", "Type.s"),
        (None, None, "RootLib", "Root.s"),
    ],
)
def test_strict_path_tracks_the_resolved_typedef_origin(
    typedef_lib: str | None,
    typedef_file: str | None,
    expected_lib: str,
    expected_file: str,
) -> None:
    moduletype = ModuleTypeDef(
        name="WorkerType",
        origin_lib=typedef_lib,
        origin_file=typedef_file,
        submodules=[SingleModule(header=_header("Leaf"), moduledef=None)],
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="RootLib",
        origin_file="Root.s",
        moduletype_defs=[moduletype],
        submodules=[ModuleTypeInstance(header=_header("Worker"), moduletype_name="WorkerType")],
    )

    resolved = resolve_module_by_strict_path(bp, "Worker.Leaf")

    assert resolved.node.header.name == "Leaf"
    assert resolved.current_library == expected_lib
    assert resolved.current_file == expected_file


@pytest.mark.parametrize(
    ("node_lib", "node_file", "expected_lib", "expected_file"),
    [
        ("NestedLib", "Nested.s", "NestedLib", "Nested.s"),
        ("NestedLib", None, "NestedLib", "Root.s"),
        (None, "Nested.s", "RootLib", "Nested.s"),
        (None, None, "RootLib", "Root.s"),
    ],
)
def test_strict_path_tracks_a_nested_picture_origin(
    node_lib: str | None,
    node_file: str | None,
    expected_lib: str,
    expected_file: str,
) -> None:
    nested = BasePicture(
        header=_header("Nested"),
        origin_lib=node_lib,
        origin_file=node_file,
        submodules=[SingleModule(header=_header("Leaf"), moduledef=None)],
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="RootLib",
        origin_file="Root.s",
        submodules=_as_submodules([nested]),
    )

    resolved = resolve_module_by_strict_path(bp, "Nested.Leaf")

    assert resolved.node.header.name == "Leaf"
    assert resolved.current_library == expected_lib
    assert resolved.current_file == expected_file


@dataclass(frozen=True)
class _OpaqueChild:
    header: ModuleHeader


def test_strict_path_rejects_a_child_that_is_not_a_module_node() -> None:
    bp = BasePicture(
        header=_header("Root"),
        submodules=_as_submodules([_OpaqueChild(_header("Opaque"))]),
    )

    with pytest.raises(TypeError, match="Unexpected module node _OpaqueChild"):
        resolve_module_by_strict_path(bp, "Opaque.Child")


# ---------------------------------------------------------------------------
# Module-type selection
# ---------------------------------------------------------------------------


def test_dependency_with_two_definitions_is_ambiguous() -> None:
    first = ModuleTypeDef(name="CIP", origin_lib="Lib2", origin_file="First.txt")
    second = ModuleTypeDef(name="CIP", origin_lib="Lib2", origin_file="Second.txt")
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="Lib1",
        origin_file="Root.txt",
        moduletype_defs=[first, second],
    )

    with pytest.raises(ValueError, match="Ambiguous moduletype 'CIP'") as exc_info:
        select_moduletype_def_strict(
            bp,
            "CIP",
            [first, second],
            current_library="Lib1",
            library_dependencies={"LIB1": ["Lib2"]},
        )

    message = str(exc_info.value)
    assert "Lib2:CIP (First.txt)" in message
    assert "Lib2:CIP (Second.txt)" in message


def test_dependency_without_a_match_is_skipped_for_the_next_dependency() -> None:
    dependency_definition = ModuleTypeDef(name="CIP", origin_lib="Lib3", origin_file="Third.s")
    unrelated_definition = ModuleTypeDef(name="CIP", origin_lib="Lib4", origin_file="Fourth.s")
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="Lib1",
        origin_file="Root.s",
        moduletype_defs=[dependency_definition, unrelated_definition],
    )

    resolved = select_moduletype_def_strict(
        bp,
        "CIP",
        [dependency_definition, unrelated_definition],
        current_library="Lib1",
        library_dependencies={"LIB1": ["Lib2", "Lib3"]},
    )

    assert resolved is dependency_definition


def test_lookup_without_library_context_narrows_by_source_extension() -> None:
    official = ModuleTypeDef(name="CIP", origin_file="ModullLib.x")
    draft = ModuleTypeDef(name="CIP", origin_file="DiluteLib.s")
    bp = BasePicture(header=_header("Root"), origin_file="Root.s", moduletype_defs=[official, draft])

    resolved = select_moduletype_def_strict(bp, "CIP", [official, draft])

    assert resolved is draft


def test_unit_dependency_sidecar_without_a_declaring_unit_keeps_public_matches() -> None:
    other_s = ModuleTypeDef(name="CIP", origin_lib="LibB", origin_file="Other.s")
    other_x = ModuleTypeDef(name="CIP", origin_lib="LibB", origin_file="Other.x")
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="LibA",
        origin_file="UnitA.s",
        moduletype_defs=[other_s, other_x],
    )

    resolved = select_moduletype_def_strict(
        bp,
        "CIP",
        [other_s, other_x],
        current_library="LibA",
        current_file="UnitA.s",
        source_dependencies={"UNITA": ["UnitB"]},
    )

    assert resolved is other_s


def test_lookup_fails_when_every_definition_is_private_to_another_unit() -> None:
    first_private = ModuleTypeDef(
        name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitF.x", is_private=True
    )
    second_private = ModuleTypeDef(
        name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitH.x", is_private=True
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="ProjectLib",
        origin_file="AlphaUnitE.s",
        moduletype_defs=[first_private, second_private],
    )

    with pytest.raises(ValueError, match="private to another unit") as exc_info:
        select_moduletype_def_strict(
            bp,
            "Stop_Drain",
            [first_private, second_private],
            current_library="ProjectLib",
            current_file="AlphaUnitE.s",
        )

    message = str(exc_info.value)
    assert "ProjectLib:Stop_Drain (AlphaUnitF.x)" in message
    assert "ProjectLib:Stop_Drain (AlphaUnitH.x)" in message


def test_runtime_lookup_can_select_a_private_definition_from_another_unit() -> None:
    private = ModuleTypeDef(name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitF.x", is_private=True)
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="ProjectLib",
        origin_file="AlphaUnitE.s",
        moduletype_defs=[private],
    )

    resolved = select_moduletype_def_strict(
        bp,
        "Stop_Drain",
        [private],
        current_library="ProjectLib",
        current_file="AlphaUnitE.s",
        respect_privacy=False,
    )

    assert resolved is private


def test_runtime_lookup_still_prefers_a_public_definition() -> None:
    private = ModuleTypeDef(name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitF.x", is_private=True)
    public = ModuleTypeDef(name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitG.x")
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="ProjectLib",
        origin_file="AlphaUnitE.s",
        moduletype_defs=[private, public],
    )

    resolved = select_moduletype_def_strict(
        bp,
        "Stop_Drain",
        [private, public],
        current_library="ProjectLib",
        current_file="AlphaUnitE.s",
        respect_privacy=False,
    )

    assert resolved is public


def test_two_dependencies_each_declaring_the_type_are_ambiguous() -> None:
    dependency_b = ModuleTypeDef(name="CIP", origin_lib="Lib2", origin_file="Second.s")
    dependency_c = ModuleTypeDef(name="CIP", origin_lib="Lib3", origin_file="Third.s")
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="Lib1",
        origin_file="Root.txt",
        moduletype_defs=[dependency_b, dependency_c],
    )

    with pytest.raises(ValueError, match="Ambiguous moduletype 'CIP'") as exc_info:
        select_moduletype_def_strict(
            bp,
            "CIP",
            [dependency_b, dependency_c],
            current_library="Lib1",
            library_dependencies={"LIB1": ["Lib2", "Lib3"]},
        )

    message = str(exc_info.value)
    assert "Lib2:CIP (Second.s)" in message
    assert "Lib3:CIP (Third.s)" in message


def test_strict_path_without_details_reports_a_plain_missing_segment() -> None:
    bp = BasePicture(
        header=_header("Root"),
        submodules=[SingleModule(header=_header("Child"), moduledef=None)],
    )

    with pytest.raises(ValueError, match=r"Unknown module path segment 'Absent' under 'Root'"):
        resolve_module_by_strict_path(bp, "Absent", detailed=False)


def test_strict_path_reuses_the_instance_resolution_cache() -> None:
    worker_type = ModuleTypeDef(
        name="WorkerType",
        submodules=[SingleModule(header=_header("Leaf"), moduledef=None)],
    )
    wrapper_type = ModuleTypeDef(
        name="WrapperType",
        submodules=[ModuleTypeInstance(header=_header("Worker"), moduletype_name="WorkerType")],
    )
    bp = BasePicture(
        header=_header("Root"),
        moduletype_defs=[worker_type, wrapper_type],
        submodules=[ModuleTypeInstance(header=_header("Wrapper"), moduletype_name="WrapperType")],
    )
    index = {
        identifier_key("WrapperType"): [wrapper_type],
        identifier_key("WorkerType"): [worker_type],
    }
    resolution_cache: ModuleTypeResolutionCache = {}

    first = resolve_module_by_strict_path(
        bp,
        "Wrapper.Worker.Leaf",
        moduletype_index=index,
        resolution_cache=resolution_cache,
    )
    second = resolve_module_by_strict_path(
        bp,
        "Wrapper.Worker.Leaf",
        moduletype_index=index,
        resolution_cache=resolution_cache,
    )

    assert first.node is second.node
    assert first.path == ["Root", "Wrapper", "Worker", "Leaf"]
    assert len(resolution_cache) == 2


def test_index_candidates_and_library_filter_replace_collected_sources() -> None:
    kept = ModuleTypeDef(name="Pump", origin_lib="LibB", origin_file="Pump.s")
    dropped = ModuleTypeDef(name="Pump", origin_lib="LibA", origin_file="Pump.s")

    index = build_moduletype_index(None, None, candidates=[dropped, kept], libraries=["libb"])

    assert index == {identifier_key("Pump"): [kept]}


def test_graph_only_index_collects_graph_definitions_without_a_picture() -> None:
    graph = ProjectGraph()
    dependency = BasePicture(
        header=_header("Dependency"),
        moduletype_defs=[ModuleTypeDef(name="Pump", origin_lib="LibB", origin_file="Pump.s")],
    )
    graph.index_from_basepic(dependency, source_path=Path("Pump.s"), library_name="LibB")

    index = build_moduletype_index(None, graph)

    collected = index[identifier_key("Pump")]
    assert [(moduletype.name, moduletype.origin_lib, moduletype.origin_file) for moduletype in collected] == [
        ("Pump", "LibB", "Pump.s")
    ]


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

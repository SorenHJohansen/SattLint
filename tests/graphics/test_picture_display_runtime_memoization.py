# pyright: reportPrivateUsage=false
"""Memoization behavior for PictureDisplay runtime expansion.

The cases pin placeholder ordering, record indexes, local-instance resolution
paths, and runtime-tree shape across repeated and shared module-type instances,
and check that the resolver and expansion templates are reused.
"""

from __future__ import annotations

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    GraphObject,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
)

from sattlint.graphics import picture_display_runtime as runtime_module
from sattlint.graphics.picture_display_runtime import (
    build_runtime_tree,
    collect_concrete_composite_placeholders,
    find_suffix_nodes,
)
from sattlint.parser_api import ScopeModuleTypeResolution
from sattlint.resolution import SemanticSession


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def _module(
    name: str,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
    *,
    graph_objects: list[GraphObject] | None = None,
) -> SingleModule:
    return SingleModule(
        header=_header(name),
        moduledef=ModuleDef(graph_objects=graph_objects or []),
        submodules=submodules or [],
    )


def _instance(name: str, moduletype_name: str) -> ModuleTypeInstance:
    return ModuleTypeInstance(header=_header(name), moduletype_name=moduletype_name, parametermappings=[])


def _moduletype(
    name: str,
    *,
    library: str | None = None,
    file: str | None = None,
    moduledef: ModuleDef | None = None,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[],
        localvariables=[],
        submodules=submodules or [],
        moduledef=moduledef if moduledef is not None else ModuleDef(),
        modulecode=None,
        origin_file=file,
        origin_lib=library,
    )


def _composite_moduledef() -> ModuleDef:
    return ModuleDef(graph_objects=[GraphObject("CompositeObject")])


def _count_session_resolves(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, str | None, str | None]]:
    calls: list[tuple[str, str | None, str | None]] = []
    original = SemanticSession.resolve_moduletype

    def counting_resolve(
        self: SemanticSession,
        name: str,
        *,
        current_library: str | None = None,
        current_file: str | None = None,
    ) -> ScopeModuleTypeResolution:
        calls.append((name, current_library, current_file))
        return original(
            self,
            name,
            current_library=current_library,
            current_file=current_file,
        )

    monkeypatch.setattr(SemanticSession, "resolve_moduletype", counting_resolve)
    return calls


def _shared_dependency_picture() -> BasePicture:
    leaf = _moduletype(
        "Leaf",
        library="DepLib",
        file="Leaf.s",
        moduledef=_composite_moduledef(),
        submodules=[
            _module("Detail", graph_objects=[GraphObject("CompositeObject")]),
        ],
    )
    left = _moduletype(
        "Left",
        library="DepLib",
        file="Left.s",
        moduledef=_composite_moduledef(),
        submodules=[_instance("LeafSlot", "Leaf")],
    )
    right = _moduletype(
        "Right",
        library="DepLib",
        file="Right.s",
        moduledef=_composite_moduledef(),
        submodules=[_instance("LeafSlot", "Leaf")],
    )
    shared = _moduletype(
        "Shared",
        library="DepLib",
        file="Shared.s",
        moduledef=_composite_moduledef(),
        submodules=[_instance("LeftSlot", "Left"), _instance("RightSlot", "Right")],
    )
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[leaf, left, right, shared],
        submodules=[_instance("First", "Shared"), _instance("Second", "Shared")],
    )
    base_picture.origin_file = "Root.s"
    base_picture.origin_lib = "RootLib"
    return base_picture


def test_shared_moduletype_instances_keep_placeholder_order_and_reuse_templates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_picture = _shared_dependency_picture()
    calls = _count_session_resolves(monkeypatch)
    scanned_moduledefs: list[object] = []
    original_count = runtime_module._composite_object_count

    def counting_count(moduledef: object) -> int:
        scanned_moduledefs.append(moduledef)
        return original_count(moduledef)

    monkeypatch.setattr(runtime_module, "_composite_object_count", counting_count)

    placeholders = collect_concrete_composite_placeholders(base_picture, graph=None)

    first_prefix = ("Root", "First")
    second_prefix = ("Root", "Second")
    relative_paths = (
        ("LeftSlot", "LeafSlot", "Detail"),
        ("LeftSlot", "LeafSlot"),
        ("LeftSlot",),
        ("RightSlot", "LeafSlot", "Detail"),
        ("RightSlot", "LeafSlot"),
        ("RightSlot",),
        (),
    )
    expected_paths = [
        *[(*first_prefix, *relative_path) for relative_path in relative_paths],
        *[(*second_prefix, *relative_path) for relative_path in relative_paths],
    ]
    assert [placeholder.record_index for placeholder in placeholders] == list(range(1, len(expected_paths) + 1))
    assert [placeholder.module_path for placeholder in placeholders] == expected_paths
    assert all(placeholder.parent_step_adjustment == 0 for placeholder in placeholders)
    assert len(calls) == 5
    moduletype_defs = base_picture.moduletype_defs or []
    assert moduletype_defs
    leaf_definition = moduletype_defs[0]
    assert sum(1 for moduledef in scanned_moduledefs if moduledef is leaf_definition.moduledef) == 1


def test_diamond_moduletype_dag_expands_every_path_with_bounded_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    depth = 4
    leaf = _moduletype(
        "Leaf",
        library="DepLib",
        file="Leaf.s",
        moduledef=_composite_moduledef(),
    )
    moduletypes = [leaf]
    child_name = "Leaf"
    for level in range(depth - 1, -1, -1):
        node = _moduletype(
            f"Node{level}",
            library="DepLib",
            file=f"Node{level}.s",
            submodules=[_instance("L", child_name), _instance("R", child_name)],
        )
        moduletypes.append(node)
        child_name = node.name
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=list(reversed(moduletypes)),
        submodules=[_instance("EntryA", "Node0"), _instance("EntryB", "Node0")],
    )
    base_picture.origin_file = "Root.s"
    base_picture.origin_lib = "RootLib"

    calls = _count_session_resolves(monkeypatch)
    scanned_leaf = 0
    original_count = runtime_module._composite_object_count

    def counting_count(moduledef: object) -> int:
        nonlocal scanned_leaf
        if moduledef is leaf.moduledef:
            scanned_leaf += 1
        return original_count(moduledef)

    monkeypatch.setattr(runtime_module, "_composite_object_count", counting_count)

    def expected_paths(prefix: tuple[str, ...], level: int) -> list[tuple[str, ...]]:
        if level == depth:
            return [prefix]
        return [
            *expected_paths((*prefix, "L"), level + 1),
            *expected_paths((*prefix, "R"), level + 1),
        ]

    expected = [
        *expected_paths(("Root", "EntryA"), 0),
        *expected_paths(("Root", "EntryB"), 0),
    ]
    placeholders = collect_concrete_composite_placeholders(base_picture, graph=None)

    assert [placeholder.record_index for placeholder in placeholders] == list(range(1, len(expected) + 1))
    assert [placeholder.module_path for placeholder in placeholders] == expected
    assert calls and len(calls) == depth + 1
    assert scanned_leaf == 1

    calls.clear()
    tree = build_runtime_tree(base_picture, graph=None)
    assert calls and len(calls) == depth + 1

    actual_nodes: list[tuple[tuple[str, ...], str | None]] = []

    def collect_nodes(node: runtime_module.RuntimeModuleNode) -> None:
        actual_nodes.append((node.path, node.resolved_moduletype_name))
        for child in node.children:
            collect_nodes(child)

    expected_nodes: list[tuple[tuple[str, ...], str | None]] = [(("Root",), None)]

    def expected_subtree(prefix: tuple[str, ...], level: int) -> None:
        resolved_name = "Leaf" if level == depth else f"Node{level}"
        expected_nodes.append((prefix, resolved_name))
        if level < depth:
            expected_subtree((*prefix, "L"), level + 1)
            expected_subtree((*prefix, "R"), level + 1)

    expected_subtree(("Root", "EntryA"), 0)
    expected_subtree(("Root", "EntryB"), 0)
    collect_nodes(tree.root)
    assert actual_nodes == expected_nodes


def test_shared_dependency_keeps_first_local_instance_resolution_path() -> None:
    local_template = _moduletype(
        "UdDisp",
        moduledef=_composite_moduledef(),
        submodules=[_module("Panel", graph_objects=[GraphObject("CompositeObject")])],
    )
    container = _moduletype(
        "Container",
        library="DepLib",
        file="Dep.s",
        submodules=[_module("Holder", [_instance("Slot", "UdDisp")])],
    )
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[local_template, container],
        submodules=[_instance("First", "Container"), _instance("Second", "Container")],
    )
    base_picture.origin_file = "Root.s"

    placeholders = collect_concrete_composite_placeholders(base_picture, graph=None)

    assert [placeholder.record_index for placeholder in placeholders] == [1, 2]
    panel_placeholder, template_placeholder = placeholders
    assert panel_placeholder.module_path == ("Root", "UdDisp", "Panel")
    assert panel_placeholder.moduletype_name == "UdDisp"
    assert panel_placeholder.moduletype_relative_path == ("Panel",)
    assert panel_placeholder.resolution_module_path == ("Root", "First", "Holder", "Slot", "Panel")
    assert panel_placeholder.resolution_parent_step_adjustment == -1
    assert template_placeholder.module_path == ("Root", "UdDisp")
    assert template_placeholder.moduletype_name == "UdDisp"
    assert template_placeholder.moduletype_relative_path == ()
    assert template_placeholder.resolution_module_path == ("Root", "First", "Holder", "Slot")
    assert template_placeholder.resolution_parent_step_adjustment == -1


def test_repeated_local_moduletype_instances_reuse_their_descriptor_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    template = _moduletype("UdDisp", moduledef=_composite_moduledef())
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[template],
        submodules=[_instance("First", "UdDisp"), _instance("Second", "UdDisp")],
    )
    base_picture.origin_file = "Root.s"
    scans: list[ModuleTypeDef] = []
    original = runtime_module._local_registration_descriptors

    def counting_descriptors(
        moduletype: ModuleTypeDef,
    ) -> tuple[tuple[tuple[str, ...], tuple[str, ...]], ...]:
        scans.append(moduletype)
        return original(moduletype)

    monkeypatch.setattr(runtime_module, "_local_registration_descriptors", counting_descriptors)

    placeholders = collect_concrete_composite_placeholders(base_picture, graph=None)

    assert scans == [template]
    assert [placeholder.module_path for placeholder in placeholders] == [("Root", "UdDisp")]
    assert placeholders[0].resolution_module_path == ("Root", "First")


def test_dependency_template_skips_an_unresolved_nested_moduletype() -> None:
    dependency = _moduletype(
        "Container",
        library="DepLib",
        file="Container.s",
        moduledef=_composite_moduledef(),
        submodules=[_instance("MissingSlot", "NoSuchType")],
    )
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[dependency],
        submodules=[_instance("Entry", "Container")],
    )
    base_picture.origin_file = "Root.s"
    base_picture.origin_lib = "RootLib"

    placeholders = collect_concrete_composite_placeholders(base_picture, graph=None)

    assert [placeholder.module_path for placeholder in placeholders] == [("Root", "Entry")]


def test_runtime_suffix_lookup_collapses_duplicate_module_paths() -> None:
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        submodules=[_module("Panel"), _module("Panel")],
    )

    tree = build_runtime_tree(base_picture, graph=None)
    matches = find_suffix_nodes(tree, ("Root", "Panel"))

    assert len(matches) == 1
    assert matches[0].path == ("Root", "Panel")


def test_runtime_suffix_lookup_orders_shared_suffix_candidates() -> None:
    left = _module("A", [_module("X", [_module("L1", [_module("L2")])])])
    right = _module("B", [_module("L1", [_module("L2")])])
    longer = _module("C", [_module("Y", [_module("L1", [_module("L2")])])])
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        submodules=[left, longer, right],
    )

    tree = build_runtime_tree(base_picture, graph=None)
    matches = find_suffix_nodes(tree, ("X", "L1", "L2"))

    assert [match.path for match in matches] == [
        ("Root", "A", "X", "L1", "L2"),
        ("Root", "B", "L1", "L2"),
        ("Root", "C", "Y", "L1", "L2"),
    ]


def test_repeated_instances_of_mutually_recursive_types_still_cut_cycles() -> None:
    first = _moduletype(
        "First",
        library="DepLib",
        file="First.s",
        moduledef=_composite_moduledef(),
        submodules=[_instance("SecondSlot", "Second")],
    )
    second = _moduletype(
        "Second",
        library="DepLib",
        file="Second.s",
        moduledef=_composite_moduledef(),
        submodules=[_instance("FirstSlot", "First")],
    )
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
        moduletype_defs=[first, second],
        submodules=[_instance("A", "First"), _instance("B", "First")],
    )
    base_picture.origin_file = "Root.s"
    base_picture.origin_lib = "RootLib"

    placeholders = collect_concrete_composite_placeholders(base_picture, graph=None)

    assert [(placeholder.record_index, placeholder.module_path) for placeholder in placeholders] == [
        (1, ("Root", "A", "SecondSlot")),
        (2, ("Root", "A")),
        (3, ("Root", "B", "SecondSlot")),
        (4, ("Root", "B")),
    ]

    tree = build_runtime_tree(base_picture, graph=None)

    assert [child.path for child in tree.root.children] == [("Root", "A"), ("Root", "B")]
    for branch in tree.root.children:
        second_slot = branch.children[0]
        assert second_slot.path == (*branch.path, "SecondSlot")
        assert second_slot.resolved_moduletype_name == "Second"
        first_slot = second_slot.children[0]
        assert first_slot.path == (*branch.path, "SecondSlot", "FirstSlot")
        assert first_slot.resolved_moduletype_name == "First"
        assert first_slot.children == ()

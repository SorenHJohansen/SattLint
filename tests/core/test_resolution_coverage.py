"""Behavior coverage for scope lookup, aliases, and module-type resolution.

Each test pins the divergent result of a lookup rule: what a scope finds, what
it must not find, and which definition a module-type or module-path lookup
selects when several candidates exist.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    ModuleHeader,
    ScalarDatatype,
    SingleModule,
    Variable,
)

from sattlint.resolution import CanonicalPath, ScopeContext, find_nearest_declaration
from sattlint.resolution import resolve_module_path as resolve_module_by_strict_path
from sattlint.utils.casefolding import identifier_key
from tests.helpers.alias_links import find_all_aliases, find_all_aliases_upstream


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


@pytest.mark.parametrize(
    ("typedef_lib", "typedef_file", "expected_lib", "expected_file"),
    [
        ("TypeLib", "Type.s", "TypeLib", "Type.s"),
        ("TypeLib", None, "TypeLib", "Root.s"),
        (None, "Type.s", "RootLib", "Type.s"),
        (None, None, "RootLib", "Root.s"),
    ],
)
@pytest.mark.parametrize(
    ("node_lib", "node_file", "expected_lib", "expected_file"),
    [
        ("NestedLib", "Nested.s", "NestedLib", "Nested.s"),
        ("NestedLib", None, "NestedLib", "Root.s"),
        (None, "Nested.s", "RootLib", "Nested.s"),
        (None, None, "RootLib", "Root.s"),
    ],
)
@dataclass(frozen=True)
class _OpaqueChild:
    header: ModuleHeader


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
    context = _scope(
        env={identifier_key("Shared"): shared},
        module_path=["Root", "Child"],
        display_module_path=["Root<BP>", "Child<SM>"],
    )

    assert context.module_path_tuple == ("Root", "Child")
    assert context.display_module_path_tuple == ("Root<BP>", "Child<SM>")

    first = find_nearest_declaration(context, "Shared")
    second = find_nearest_declaration(context, "shared")
    assert first == (shared, ["Root", "Child"], ["Root<BP>", "Child<SM>"])
    assert second is first

    assert find_nearest_declaration(context, "Missing") is None
    assert find_nearest_declaration(context, "missing") is None

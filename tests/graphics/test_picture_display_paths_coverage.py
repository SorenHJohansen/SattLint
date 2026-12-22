# pyright: reportPrivateUsage=false
"""Resolution outcomes for every path shape a PictureDisplay row can contain.

The cases cover blank paths, program prefixes, a module path that has to be
recovered from a suffix, zero-based restarts, implicit descent, wildcard
searches, and the failure kinds each shape produces.
"""

from __future__ import annotations

from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    ModuleDef,
    ModuleHeader,
    ModuleTypeInstance,
    SingleModule,
)

from sattlint.graphics.picture_display_paths import (
    PictureDisplayPathResolution,
    _ascend_parent_steps,
    resolve_picture_display_path,
)
from sattlint.graphics.picture_display_runtime import RuntimeModuleNode, build_runtime_tree
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import SattLineProgram, SattLineProject
from tests.helpers.picture_display_paths_support import base_picture_with_single_chain, module


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def _picture(
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance],
    *,
    name: str = "Root",
) -> BasePicture:
    return BasePicture(
        header=_header(name),
        name=name,
        moduledef=ModuleDef(),
        submodules=submodules,
    )


def _resolve(
    path_text: str,
    base_picture: BasePicture,
    declaring_module_path: tuple[str, ...],
    *,
    graph: ProjectGraph | None = None,
    parent_step_adjustment: int = 0,
) -> PictureDisplayPathResolution:
    return resolve_picture_display_path(
        path_text,
        base_picture=base_picture,
        declaring_module_path=declaring_module_path,
        graph=graph,
        parent_step_adjustment=parent_step_adjustment,
    )


def _retry_picture() -> BasePicture:
    """A short exact branch and two longer branches that share its suffix."""
    return _picture(
        [
            module("A", [module("L1", [module("L2")])]),
            module("B", [module("Leaf"), module("W", [module("X", [module("L1", [module("L2")])])])]),
            module("C", [module("Y", [module("L1", [module("L2")])])]),
        ]
    )


def test_blank_path_resolves_to_the_declaring_module() -> None:
    for path_text in ("", "   "):
        resolution = _resolve(path_text, base_picture_with_single_chain(), ("Root", "L1"))

        assert resolution.ok is True
        assert resolution.resolved_module_path == ("Root", "L1")
        assert resolution.path_text == path_text


def test_unknown_declaring_module_reports_a_missing_named_child() -> None:
    resolution = _resolve("+Panel", base_picture_with_single_chain(), ("Root", "Ghost"))

    assert resolution.ok is False
    assert resolution.failure_reason == "missing_named_child"
    assert resolution.detail == "declaring module 'Root.Ghost' is not present in the resolved module tree"


def test_step_above_the_root_retries_a_deeper_suffix_branch() -> None:
    resolution = _resolve("----Leaf", _retry_picture(), ("Root", "A", "L1", "L2"))

    assert resolution.ok is True
    assert resolution.resolved_module_path == ("Root", "B", "Leaf")
    assert resolution.failure_reason is None


def test_exhausted_suffix_retries_keep_the_original_parent_failure() -> None:
    resolution = _resolve("----Nope", _retry_picture(), ("Root", "A", "L1", "L2"))

    assert resolution.ok is False
    assert resolution.failure_reason == "missing_parent"
    assert resolution.detail == "path stepped above BasePicture"
    assert resolution.resolved_module_path is None


def test_negative_parent_step_adjustment_retries_the_best_suffix_branch() -> None:
    resolution = _resolve(
        "----Nope",
        _retry_picture(),
        ("Root", "A", "L1", "L2"),
        parent_step_adjustment=-1,
    )

    assert resolution.ok is False
    assert resolution.failure_reason == "missing_parent"
    assert resolution.resolved_module_path is None


def test_named_child_failure_does_not_retry_a_suffix_branch() -> None:
    resolution = _resolve("-Nope", _retry_picture(), ("Root", "A", "L1", "L2"))

    assert resolution.ok is False
    assert resolution.failure_reason == "missing_named_child"
    assert resolution.detail == "module 'Nope' was not found under 'Root.A'"


def test_suffix_recovery_prefers_the_longest_matching_suffix() -> None:
    base_picture = _picture(
        [
            module("A", [module("X", [module("L1", [module("L2", [module("Child")])])])]),
            module("B", [module("L1", [module("L2")])]),
        ]
    )

    resolution = _resolve("+Child", base_picture, ("X", "L1", "L2"))

    assert resolution.ok is True
    assert resolution.resolved_module_path == ("Root", "A", "X", "L1", "L2", "Child")


def test_suffix_recovery_accepts_a_declaring_path_shorter_than_the_tree_path() -> None:
    base_picture = _picture([module("A", [module("L1", [module("L2", [module("Panel")])])])])

    resolution = _resolve("+Panel", base_picture, ("L1", "L2"))

    assert resolution.ok is True
    assert resolution.resolved_module_path == ("Root", "A", "L1", "L2", "Panel")


def test_zero_prefix_restarts_at_the_program_root() -> None:
    resolution = _resolve("0+A+L1", _retry_picture(), ("Root", "B", "W"))

    assert resolution.ok is True
    assert resolution.resolved_module_path == ("Root", "A", "L1")


def test_zero_prefix_alone_resolves_to_the_program_root() -> None:
    resolution = _resolve("0", _retry_picture(), ("Root", "B", "W"))

    assert resolution.ok is True
    assert resolution.resolved_module_path == ("Root",)


def test_implicit_descent_without_a_child_is_a_missing_named_child() -> None:
    resolution = _resolve("++", base_picture_with_single_chain(), ("Root", "L1", "Panel"))

    assert resolution.ok is False
    assert resolution.failure_reason == "missing_named_child"
    assert resolution.detail == "implicit '+' descent has no child under 'Root.L1.Panel'"


def test_wildcard_finds_a_deep_descendant() -> None:
    base_picture = _picture([module("A", [module("B", [module("Deep")])])])

    resolution = _resolve("+A*Deep", base_picture, ("Root",))

    assert resolution.ok is True
    assert resolution.resolved_module_path == ("Root", "A", "B", "Deep")


def test_wildcard_without_a_descendant_reports_a_wildcard_miss() -> None:
    base_picture = _picture([module("A", [module("B", [module("Deep")])])])

    resolution = _resolve("*Missing", base_picture, ("Root",))

    assert resolution.ok is False
    assert resolution.failure_reason == "wildcard_miss"
    assert resolution.detail == "wildcard '*Missing' found no descendant under 'Root'"


def test_duplicate_child_names_are_reported_as_ambiguous() -> None:
    base_picture = _picture([module("Panel"), module("Panel")])

    resolution = _resolve("+Panel", base_picture, ("Root",))

    assert resolution.ok is False
    assert resolution.failure_reason == "ambiguous_named_child"
    assert resolution.detail == "module 'Panel' is ambiguous under 'Root'"


def test_blank_program_prefix_keeps_the_default_program() -> None:
    resolution = _resolve(":+L1+Panel", base_picture_with_single_chain(), ("Root",))

    assert resolution.ok is True
    assert resolution.program_name == "Root"
    assert resolution.resolved_module_path == ("Root", "L1", "Panel")


def test_unknown_program_prefix_without_a_graph_is_missing_program() -> None:
    resolution = _resolve("Other:+Panel", base_picture_with_single_chain(), ("Root",))

    assert resolution.ok is False
    assert resolution.program_name == "Other"
    assert resolution.failure_reason == "missing_program"
    assert resolution.detail == "program unit 'Other' is not loaded"


def test_program_prefix_resolves_against_a_loaded_program() -> None:
    other = _picture([module("Panel")], name="Other")
    graph = ProjectGraph(ast_by_name={"Other": other})
    graph.parser_project = SattLineProject.from_programs({"Other": SattLineProgram(name="Other", code=other)})

    resolution = _resolve("OTHER:+Panel", base_picture_with_single_chain(), ("Root",), graph=graph)

    assert resolution.ok is True
    assert resolution.program_name == "OTHER"
    assert resolution.resolved_module_path == ("Other", "Panel")


def test_identical_suffix_branches_leave_the_declaring_module_unresolved() -> None:
    base_picture = _picture(
        [
            module("A", [module("X", [module("L2")])]),
            module("B", [module("X", [module("L2")])]),
        ]
    )

    resolution = _resolve("+Child", base_picture, ("X", "L2"))

    assert resolution.ok is False
    assert resolution.failure_reason == "missing_named_child"
    assert resolution.detail == "declaring module 'X.L2' is not present in the resolved module tree"


def test_module_outside_the_runtime_tree_reports_a_missing_parent() -> None:
    runtime_tree = build_runtime_tree(base_picture_with_single_chain(), graph=None)
    ghost = RuntimeModuleNode(name="Ghost", path=("Root", "Ghost"), current_library=None, current_file=None)

    result = _ascend_parent_steps(
        runtime_tree,
        ghost,
        steps=1,
        path_text="Ghost",
        program_name="Root",
        declaring_module_path=("Root",),
    )

    assert isinstance(result, PictureDisplayPathResolution)
    assert result.ok is False
    assert result.failure_reason == "missing_parent"
    assert result.detail == "could not resolve parent of 'Root.Ghost'"


def test_sibling_navigation_steps_resolve_through_parser_environment() -> None:
    base_picture = _picture([module("A"), module("B")])

    forward = _resolve(">B", base_picture, ("Root", "A"))
    backward = _resolve("<A", base_picture, ("Root", "B"))

    assert forward.ok is True
    assert forward.resolved_module_path == ("Root", "B")
    assert backward.ok is True
    assert backward.resolved_module_path == ("Root", "A")


def test_sibling_navigation_failure_falls_back_to_the_existing_failure() -> None:
    base_picture = _picture([module("A"), module("B")])

    missing = _resolve(">Missing", base_picture, ("Root", "A"))
    malformed = _resolve(">A.B", base_picture, ("Root", "A"))

    assert missing.ok is False
    assert missing.failure_reason == "missing_named_child"
    assert malformed.ok is False


def test_sibling_navigation_with_duplicate_names_falls_back() -> None:
    base_picture = _picture([module("A"), module("B"), module("B")])

    resolution = _resolve(">B", base_picture, ("Root", "A"))

    assert resolution.ok is False

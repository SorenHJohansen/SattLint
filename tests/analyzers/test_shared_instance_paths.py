from pathlib import Path
from typing import cast

from sattline_parser.models.ast_model import BasePicture, ModuleHeader, ModuleTypeDef, ModuleTypeInstance

from sattlint.analyzers.framework import Issue
from sattlint.analyzers.shared.instance_paths import (
    collect_instance_paths,
    rewrite_typedef_paths,
    scoped_analysis_basepicture,
    typedefs_to_walk_from_root,
)
from sattlint.models.project_graph import ProjectGraph
from sattlint.reporting.comment_code_report import CommentCodeHit
from sattlint.resolution.common import resolve_moduletype_def_strict
from sattlint.utils.casefolding import identifier_key
from tests.helpers import AnalysisGraphStub


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _instance(name: str, moduletype_name: str) -> ModuleTypeInstance:
    return ModuleTypeInstance(header=_header(name), moduletype_name=moduletype_name, parametermappings=[])


def test_instance_paths_find_root_origin_invocation() -> None:
    bp = BasePicture(header=_header("Root"), submodules=[_instance("InstA", "MyType")])

    assert collect_instance_paths(bp) == {identifier_key("MyType"): [["Root", "InstA"]]}


def test_instance_paths_are_case_insensitive() -> None:
    bp = BasePicture(header=_header("Root"), submodules=[_instance("InstA", "mYtYpE")])

    assert collect_instance_paths(bp) == {identifier_key("MyType"): [["Root", "InstA"]]}


def test_rewrite_typedef_path_uses_first_invocation() -> None:
    bp = BasePicture(
        header=_header("Root"),
        submodules=[_instance("InstA", "MyType"), _instance("InstB", "MyType")],
    )
    issue = Issue(kind="write_without_effect", message="m", module_path=["Root", "TypeDef:MyType", "Sub"])

    (rewritten,) = rewrite_typedef_paths([issue], bp)

    assert rewritten is not issue
    assert rewritten.module_path == ["Root", "InstA", "Sub"]
    assert issue.module_path == ["Root", "TypeDef:MyType", "Sub"]


def test_rewrite_matches_uppercase_typedef_paths() -> None:
    bp = BasePicture(header=_header("Root"), submodules=[_instance("InstA", "BufferLager")])
    issue = Issue(
        kind="string_style.narrower_datatype",
        message="m",
        module_path=["BASEPICTURE", "TYPEDEF:BUFFERLAGER", "L1"],
    )

    (rewritten,) = rewrite_typedef_paths([issue], bp)

    assert rewritten.module_path == ["BASEPICTURE", "InstA", "L1"]


def test_rewrite_drops_typedef_path_when_no_invocation_exists() -> None:
    bp = BasePicture(header=_header("Root"), submodules=[])
    issue = Issue(kind="unused", message="m", module_path=["Root", "TypeDef:MyType"])

    assert rewrite_typedef_paths([issue], bp) == []


def test_rewrite_typedef_path_also_rewrites_message_and_context() -> None:
    bp = BasePicture(
        header=_header("Root"),
        submodules=[_instance("InstA", "MyType")],
    )
    issue = Issue(
        kind="sfc_parallel_write_race",
        message="race on Root.TypeDef:MyType.Output",
        module_path=["Root", "TypeDef:MyType"],
        data={"conflicts": ["Root.TypeDef:MyType.Output"]},
    )

    (rewritten,) = rewrite_typedef_paths([issue], bp)

    assert rewritten.module_path == ["Root", "InstA"]
    assert rewritten.message == "race on Root.InstA.Output"
    assert rewritten.data == {"conflicts": ["Root.InstA.Output"]}
    # The frozen source record keeps its original text and payload.
    assert issue.message == "race on Root.TypeDef:MyType.Output"
    assert issue.data == {"conflicts": ["Root.TypeDef:MyType.Output"]}


def test_rewrite_resolves_nested_typedef_instance_chains() -> None:
    outer = ModuleTypeDef(
        name="VarLogic",
        moduleparameters=[],
        localvariables=[],
        submodules=[_instance("Inner Invocation", "InnerChild")],
        moduledef=None,
        modulecode=None,
    )
    bp = BasePicture(
        header=_header("Root"),
        moduletype_defs=[outer],
        submodules=[_instance("VarInst", "VarLogic")],
    )
    issue = Issue(
        kind="read_only_non_const",
        message="[BasePicture.TypeDef:InnerChild] localvariable 'Setting'",
        module_path=["Root", "TypeDef:InnerChild"],
    )

    (rewritten,) = rewrite_typedef_paths([issue], bp)

    assert rewritten.module_path == ["Root", "VarInst", "Inner Invocation"]
    assert rewritten.message == "[BasePicture.VarInst.Inner Invocation] localvariable 'Setting'"


def test_rewrite_handles_frozen_tuple_paths() -> None:
    bp = BasePicture(
        header=_header("Root"),
        submodules=[_instance("InstA", "MyType")],
    )
    hit = CommentCodeHit(
        file_path=Path("Main.s"),
        start_line=10,
        end_line=10,
        start_col=1,
        end_col=20,
        indicators=("assignment",),
        preview="Value = 1;",
        module_path=("Root", "TypeDef:MyType", "Sub"),
    )

    (rewritten,) = rewrite_typedef_paths([hit], bp)

    assert rewritten.module_path == ("Root", "InstA", "Sub")
    assert hit.module_path == ("Root", "TypeDef:MyType", "Sub")


def test_rewrite_leaves_non_typedef_paths_unchanged() -> None:
    bp = BasePicture(header=_header("Root"), submodules=[_instance("InstA", "MyType")])
    issue = Issue(kind="unused", message="m", module_path=["Root", "InstA"])

    (rewritten,) = rewrite_typedef_paths([issue], bp)

    assert rewritten is issue


def test_a_type_instantiated_only_inside_a_library_type_is_walked_from_root() -> None:
    """The library body is never walked, so that instance is not a reported invocation."""
    library_type = ModuleTypeDef(
        name="LibHolder",
        moduleparameters=[],
        localvariables=[],
        submodules=[_instance("Inner", "RootWorker")],
        moduledef=None,
        modulecode=None,
        origin_file="Lib.s",
        origin_lib="Lib",
    )
    root_worker = ModuleTypeDef(
        name="RootWorker",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
        origin_lib="RootLib",
    )
    bp = BasePicture(
        header=_header("Root"),
        moduletype_defs=[library_type, root_worker],
    )

    assert typedefs_to_walk_from_root(bp, [root_worker]) == [root_worker]


def test_rewrite_drops_a_non_dataclass_record_that_keeps_a_typedef_path() -> None:
    bp = BasePicture(header=_header("Root"), submodules=[_instance("InstA", "MyType")])

    class ForeignHit:
        def __init__(self) -> None:
            self.module_path = ["Root", "TypeDef:MyType"]

    hit = ForeignHit()

    assert rewrite_typedef_paths([hit], bp) == []
    assert hit.module_path == ["Root", "TypeDef:MyType"]


def test_scoped_analysis_keeps_target_owned_and_invoked_types() -> None:
    target_owned = ModuleTypeDef(
        name="LocalType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
        origin_lib="RootLib",
    )
    uninvoked_dependency = ModuleTypeDef(
        name="Tankvognslager",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Lager.s",
        origin_lib="LagerLib",
    )
    invoked_dependency = ModuleTypeDef(
        name="InvokedType",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Lager.s",
        origin_lib="LagerLib",
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        moduletype_defs=[target_owned, uninvoked_dependency, invoked_dependency],
        submodules=[_instance("Inst", "InvokedType")],
    )

    scoped = scoped_analysis_basepicture(bp)

    assert {moduletype.name for moduletype in scoped.moduletype_defs} == {"LocalType", "InvokedType"}


def test_scoped_analysis_follows_invocations_inside_invoked_types() -> None:
    outer = ModuleTypeDef(
        name="Outer",
        moduleparameters=[],
        localvariables=[],
        submodules=[_instance("InnerInst", "Inner")],
        moduledef=None,
        modulecode=None,
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    inner = ModuleTypeDef(
        name="Inner",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        moduletype_defs=[outer, inner],
        submodules=[_instance("OuterInst", "Outer")],
    )

    scoped = scoped_analysis_basepicture(bp)

    assert {moduletype.name for moduletype in scoped.moduletype_defs} == {"Outer", "Inner"}


def test_scoped_analysis_keeps_every_definition_of_an_invoked_name() -> None:
    first = ModuleTypeDef(
        name="Shared",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="LibA.s",
        origin_lib="LibA",
    )
    second = ModuleTypeDef(
        name="Shared",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="LibB.s",
        origin_lib="LibB",
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        moduletype_defs=[first, second],
        submodules=[_instance("Inst", "Shared")],
    )

    scoped = scoped_analysis_basepicture(bp)

    assert [(moduletype.origin_lib, moduletype.origin_file) for moduletype in scoped.moduletype_defs] == [
        ("LibA", "LibA.s"),
        ("LibB", "LibB.s"),
    ]


def test_scoped_analysis_keeps_two_same_library_definitions_by_file() -> None:
    first = ModuleTypeDef(
        name="Shared",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="UnitA.s",
        origin_lib="SharedLib",
    )
    second = ModuleTypeDef(
        name="Shared",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="UnitB.s",
        origin_lib="SharedLib",
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        moduletype_defs=[first, second],
        submodules=[_instance("Inst", "Shared")],
    )

    scoped = scoped_analysis_basepicture(bp)

    assert [moduletype.origin_file for moduletype in scoped.moduletype_defs] == ["UnitA.s", "UnitB.s"]


def test_scoped_analysis_keeps_a_root_definition_beside_a_dependency_twin() -> None:
    dependency = ModuleTypeDef(
        name="Shared",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    root = ModuleTypeDef(
        name="Shared",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
        origin_lib="RootLib",
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        moduletype_defs=[dependency, root],
        submodules=[_instance("Inst", "Shared")],
    )

    scoped = scoped_analysis_basepicture(bp)

    assert {moduletype.origin_file for moduletype in scoped.moduletype_defs} == {"Root.s", "Dep.s"}
    resolved = resolve_moduletype_def_strict(scoped, "Shared", current_library="RootLib", current_file="Root.s")
    assert resolved is root


def test_scoped_analysis_merges_one_identity_declared_twice() -> None:
    first = ModuleTypeDef(
        name="Worker",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    duplicate = ModuleTypeDef(
        name="Worker",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_file="Root.s",
        origin_lib="RootLib",
        moduletype_defs=[first, duplicate],
        submodules=[_instance("Inst", "Worker")],
    )

    scoped = scoped_analysis_basepicture(bp)

    assert scoped.moduletype_defs == [first]


def test_scoped_analysis_resolves_a_missing_origin_from_the_graph() -> None:
    worker = ModuleTypeDef(
        name="Worker",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
        origin_lib="RootLib",
    )
    bp = BasePicture(header=_header("Root"), moduletype_defs=[worker], submodules=[])

    graph = AnalysisGraphStub()
    graph.record_root_origin("Root", source_path=Path("Root.s"), library_name="RootLib")

    scoped = scoped_analysis_basepicture(bp, graph=cast(ProjectGraph, graph))

    assert {moduletype.name for moduletype in scoped.moduletype_defs} == {"Worker"}
    assert scoped.origin_file == "Root.s"
    assert scoped.origin_lib == "RootLib"

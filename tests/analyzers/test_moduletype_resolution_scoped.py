# pyright: reportPrivateUsage=false
"""Parser-backed moduletype resolution and scope helper coverage."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from pathlib import Path

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    Equation,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import FuncCall, FuncCallStmt, VarRef

from sattlint.analyzers import variables as variables_module
from sattlint.analyzers.framework import AnalysisContext
from sattlint.analyzers.variables import VariableIssue, VariablesAnalyzer, analyze_variables
from sattlint.analyzers.variables import _variables_submodules as submodules_module
from sattlint.models.project_graph import ProjectGraph
from sattlint.resolution import (
    find_var_in_scope,
    is_external_to_module,
    resolve_module_path,
    varname_base,
    varname_full,
)
from sattlint.utils.casefolding import identifier_key
from tests.helpers.alias_links import find_all_aliases, find_all_aliases_upstream
from tests.helpers.parser_project_graph import project_graph_from_pictures

_resolve_module_by_strict_path = resolve_module_path


def _header(name: str = "BP") -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def test_analyzer_uses_library_scoped_moduletype_defs():
    dt_lib1 = DataType(
        name="CIPType1",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="Active", datatype=ScalarDatatype.BOOLEAN),
            Variable(name="DefaultComm", datatype=ScalarDatatype.STRING),
        ],
    )
    dt_lib2 = DataType(
        name="CIPType2",
        description=None,
        datecode=None,
        var_list=[Variable(name="Other", datatype=ScalarDatatype.INTEGER)],
    )

    cip_lib1 = ModuleTypeDef(
        name="CIP",
        origin_lib="Lib1",
        origin_file="Lib1.x",
        localvariables=[Variable(name="DV", datatype="CIPType1")],
        moduleparameters=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="E1",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[FuncCallStmt(call=FuncCall(name="InitVariable", args=(VarRef(name="DV.Active"),)))],
                )
            ]
        ),
    )

    cip_lib2 = ModuleTypeDef(
        name="CIP",
        origin_lib="Lib2",
        origin_file="Lib2.x",
        localvariables=[Variable(name="DV", datatype="CIPType2")],
        moduleparameters=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="E1",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[FuncCallStmt(call=FuncCall(name="InitVariable", args=(VarRef(name="DV.Active"),)))],
                )
            ]
        ),
    )

    wrapper = ModuleTypeDef(
        name="Wrapper",
        origin_lib="Lib1",
        origin_file="Lib1Wrapper.x",
        localvariables=[],
        moduleparameters=[],
        submodules=[ModuleTypeInstance(header=_header("CIP1"), moduletype_name="CIP")],
        moduledef=None,
        modulecode=None,
    )

    app_picture = BasePicture(
        header=_header("App"),
        origin_lib="AppLib",
        origin_file="Root.x",
        localvariables=[],
        submodules=[ModuleTypeInstance(header=_header("WrapperInst"), moduletype_name="Wrapper")],
        modulecode=None,
        moduledef=None,
    )
    lib1_picture = BasePicture(
        header=_header("Lib1"),
        origin_lib="Lib1",
        origin_file="Lib1.x",
        datatype_defs=[dt_lib1],
        moduletype_defs=[cip_lib1, wrapper],
    )
    lib2_picture = BasePicture(
        header=_header("Lib2"),
        origin_lib="Lib2",
        origin_file="Lib2.x",
        datatype_defs=[dt_lib2],
        moduletype_defs=[cip_lib2],
    )
    picture_roots = [
        ("App", app_picture, "AppLib", "Root.x"),
        ("Lib1", lib1_picture, "Lib1", "Lib1.x"),
        ("Lib2", lib2_picture, "Lib2", "Lib2.x"),
    ]
    graph = project_graph_from_pictures(
        {name: picture for name, picture, _lib, _file in picture_roots},
        dependencies={"App": ("Lib1", "Lib2"), "Lib1": ("Lib2",)},
        source_paths={name: Path(file_name) for name, _picture, _lib, file_name in picture_roots},
        libraries={name: lib for name, _picture, lib, _file in picture_roots},
    )
    app_picture = graph.program_for("App")
    assert app_picture is not None
    bp = graph.view.analysis_basepicture(app_picture)

    analyzer = VariablesAnalyzer(bp, debug=False, fail_loudly=False, graph=graph)
    analyzer.run()

    assert not any("unknown field 'Active'" in warning for warning in analyzer.analysis_warnings)


def test_resolve_module_by_strict_path_rejects_empty_or_invalid_paths():
    bp = BasePicture(header=_header("BasePicture"), submodules=[])

    with pytest.raises(ValueError, match="Empty module path"):
        _resolve_module_by_strict_path(bp, "")
    with pytest.raises(ValueError, match="cannot continue past"):
        _resolve_module_by_strict_path(bp, "BasePicture")
    with pytest.raises(ValueError, match="Invalid module path syntax"):
        _resolve_module_by_strict_path(bp, "Child..Leaf")


def test_resolve_module_by_strict_path_reports_close_matches_for_unknown_segment():
    bp = BasePicture(
        header=_header("BasePicture"),
        submodules=[SingleModule(header=_header("Dilute"), moduledef=None)],
    )

    with pytest.raises(ValueError, match="Close matches"):
        _resolve_module_by_strict_path(bp, "Delute")


def test_scope_helpers_cover_regular_paths():
    local = Variable(name="LocalOnly", datatype=ScalarDatatype.INTEGER)
    mp = Variable(name="FromParam", datatype=ScalarDatatype.INTEGER)
    child = SingleModule(
        header=_header("Child"),
        moduledef=None,
        localvariables=[local],
        moduleparameters=[mp],
        submodules=[],
    )
    typedef = ModuleTypeDef(name="MyType", localvariables=[Variable(name="TypeLocal", datatype="integer")])
    bp = BasePicture(
        header=_header("BasePicture"),
        moduletype_defs=[typedef],
        localvariables=[Variable(name="RootVar", datatype=ScalarDatatype.BOOLEAN)],
        submodules=[child],
    )

    assert is_external_to_module(["BasePicture", "Child"], ["BasePicture", "Child"]) is False
    assert is_external_to_module(["BasePicture"], ["BasePicture", "Child"]) is True
    assert is_external_to_module(["BasePicture", "TypeDef:MyType", "Inner"], ["BasePicture", "TypeDef:MyType"]) is False
    assert is_external_to_module(["BasePicture", "Other"], ["BasePicture", "TypeDef:MyType"]) is True

    assert find_var_in_scope(bp, ["BasePicture", "Child", "Leaf"], "LocalOnly") is local
    assert find_var_in_scope(bp, ["BasePicture", "Child", "Leaf"], "FromParam") is mp
    assert find_var_in_scope(bp, ["BasePicture", "Child", "Leaf"], "RootVar") is bp.localvariables[0]
    assert find_var_in_scope(bp, ["BasePicture", "Child", "Leaf"], "NotThere") is None


def test_varname_and_alias_helpers_cover_valid_and_invalid_inputs():
    const_ref = VarRef(name="Root.Signal.Value")
    assert varname_base(const_ref) == identifier_key("Root")
    assert varname_base("Root.Signal") == identifier_key("Root")
    assert varname_base(42) is None

    assert varname_full(const_ref) == "Root.Signal.Value"
    assert varname_full("Root.Signal") == "Root.Signal"
    assert varname_full(None) is None

    root = Variable(name="Root", datatype=ScalarDatatype.INTEGER)
    child = Variable(name="Child", datatype=ScalarDatatype.INTEGER)
    leaf = Variable(name="Leaf", datatype=ScalarDatatype.INTEGER)
    alias_links = [
        (root, child, "A"),
        (child, leaf, "B"),
    ]

    assert find_all_aliases(root, alias_links) == [(child, "A"), (leaf, "A.B")]
    assert find_all_aliases_upstream(leaf, alias_links) == [(child, "B"), (root, "A.B")]


def _library_dependency_picture() -> tuple[BasePicture, ProjectGraph]:
    lib1 = ModuleTypeDef(
        name="CIP",
        origin_lib="Lib1",
        origin_file="Lib1.x",
        localvariables=[Variable(name="Active", datatype=ScalarDatatype.BOOLEAN)],
    )
    lib2 = ModuleTypeDef(
        name="CIP",
        origin_lib="Lib2",
        origin_file="Lib2.x",
        localvariables=[Variable(name="Other", datatype=ScalarDatatype.INTEGER)],
    )
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="AppLib",
        origin_file="Root.x",
        moduletype_defs=[lib1, lib2],
        submodules=[ModuleTypeInstance(header=_header("CIPInst"), moduletype_name="CIP")],
    )
    lib1_picture = BasePicture(
        header=_header("Lib1"),
        origin_lib="Lib1",
        origin_file="Lib1.x",
        moduletype_defs=[lib1],
    )
    lib2_picture = BasePicture(
        header=_header("Lib2"),
        origin_lib="Lib2",
        origin_file="Lib2.x",
        moduletype_defs=[lib2],
    )
    graph = project_graph_from_pictures(
        {"Root": bp, "Lib1": lib1_picture, "Lib2": lib2_picture},
        dependencies={"Root": ("Lib1", "Lib2")},
        source_paths={
            "Root": Path("Root.x"),
            "Lib1": Path("Lib1.x"),
            "Lib2": Path("Lib2.x"),
        },
        libraries={"Root": "AppLib", "Lib1": "Lib1", "Lib2": "Lib2"},
    )
    root_picture = graph.program_for("Root")
    assert root_picture is not None
    return graph.view.analysis_basepicture(root_picture), graph


def test_analyzer_resolves_dependency_moduletype_from_graph_dependencies():
    bp, graph = _library_dependency_picture()

    analyzer = VariablesAnalyzer(bp, fail_loudly=False, library_dependencies=graph.view.library_dependencies())
    analyzer.run()

    context = analyzer.contexts_by_module_path[("Root", "CIPInst")]
    assert identifier_key("Other") in context.env
    assert identifier_key("Active") not in context.env


def test_analyze_variables_derives_library_dependencies_from_graph(monkeypatch: pytest.MonkeyPatch):
    bp, graph = _library_dependency_picture()
    captured: dict[str, Mapping[str, Iterable[str]] | None] = {}

    class _RecordingAnalyzer(VariablesAnalyzer):
        def run(
            self,
            apply_alias_back_propagation: bool = True,
            limit_to_module_path: list[str] | None = None,
        ) -> list[VariableIssue]:
            captured["library_dependencies"] = self.library_dependencies
            return super().run(apply_alias_back_propagation, limit_to_module_path)

    monkeypatch.setattr(variables_module, "VariablesAnalyzer", _RecordingAnalyzer)

    context = AnalysisContext(
        base_picture=bp,
        graph=graph,
    )

    analyze_variables(bp, analysis_context=context)

    assert captured["library_dependencies"] == {"APPLIB": {"LIB1", "LIB2"}, "LIB1": set(), "LIB2": set()}


def test_variables_submodule_resolution_passes_file_and_source_dependencies(
    monkeypatch: pytest.MonkeyPatch,
):
    calls: list[tuple[str | None, Mapping[str, Iterable[str]] | None]] = []
    real_resolve = submodules_module.resolve_moduletype_def_strict

    def record_call(
        bp: BasePicture,
        moduletype_name: str,
        current_library: str | None = None,
        current_file: str | None = None,
        unavailable_libraries: set[str] | None = None,
        moduletype_index: dict[str, list[ModuleTypeDef]] | None = None,
        library_dependencies: Mapping[str, Iterable[str]] | None = None,
        source_dependencies: Mapping[str, Iterable[str]] | None = None,
        *,
        respect_privacy: bool = True,
    ) -> ModuleTypeDef:
        calls.append((current_file, source_dependencies))
        return real_resolve(
            bp,
            moduletype_name,
            current_library=current_library,
            current_file=current_file,
            unavailable_libraries=unavailable_libraries,
            moduletype_index=moduletype_index,
            library_dependencies=library_dependencies,
            source_dependencies=source_dependencies,
            respect_privacy=respect_privacy,
        )

    monkeypatch.setattr(submodules_module, "resolve_moduletype_def_strict", record_call)

    definition = ModuleTypeDef(name="SharedType", origin_lib="ProjectLib", origin_file="AlphaUnitA.x")
    instance = ModuleTypeInstance(header=_header("Shared"), moduletype_name="SharedType")
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="ProjectLib",
        origin_file="AlphaUnitC.x",
        moduletype_defs=[definition],
        submodules=[instance],
    )
    unit_a = BasePicture(
        header=_header("AlphaUnitA"),
        origin_lib="ProjectLib",
        origin_file="AlphaUnitA.x",
        moduletype_defs=[definition],
    )
    graph = project_graph_from_pictures(
        {"AlphaUnitC": bp, "AlphaUnitA": unit_a},
        dependencies={"AlphaUnitC": ("AlphaUnitA",)},
        source_paths={"AlphaUnitC": Path("AlphaUnitC.x"), "AlphaUnitA": Path("AlphaUnitA.x")},
        libraries={"AlphaUnitC": "ProjectLib", "AlphaUnitA": "ProjectLib"},
    )
    root_picture = graph.program_for("AlphaUnitC")
    assert root_picture is not None
    bp = root_picture

    variables_module.analyze_variables(bp, AnalysisContext(bp, graph))

    assert calls
    assert calls[0][0] == "AlphaUnitC.x"
    assert calls[0][1] == graph.view.source_dependencies()

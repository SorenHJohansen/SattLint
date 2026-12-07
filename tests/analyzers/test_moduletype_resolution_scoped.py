# pyright: reportPrivateUsage=false
"""Tests for moduletype resolution within library scopes."""

from collections.abc import Iterable, Mapping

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
from sattlint.resolution.common import (
    find_all_aliases,
    find_all_aliases_upstream,
    find_module_by_name,
    get_module_path,
    is_external_to_module,
    varname_base,
    varname_full,
)
from sattlint.resolution.common import resolve_module_by_strict_path as _resolve_module_by_strict_path
from sattlint.resolution.common import resolve_moduletype_def_strict as _resolve_moduletype_def_strict
from sattlint.resolution.context_builder import find_var_in_scope
from sattlint.utils.casefolding import identifier_key


def _header(name: str = "BP") -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def test_resolves_same_library_first():
    mt_lib1 = ModuleTypeDef(name="CIP", origin_lib="Lib1")
    mt_lib2 = ModuleTypeDef(name="CIP", origin_lib="Lib2")
    bp = BasePicture(
        header=_header(),
        origin_lib="Lib1",
        moduletype_defs=[mt_lib1, mt_lib2],
    )

    resolved = _resolve_moduletype_def_strict(
        bp, "CIP", current_library="Lib1", library_dependencies={"lib1": ["lib2"]}
    )

    assert resolved is mt_lib1


def test_resolves_via_dependency_when_missing_local():
    mt_lib2 = ModuleTypeDef(name="CIP", origin_lib="Lib2")
    bp = BasePicture(
        header=_header(),
        origin_lib="Lib1",
        moduletype_defs=[mt_lib2],
    )

    resolved = _resolve_moduletype_def_strict(
        bp,
        "CIP",
        current_library="Lib1",
    )

    assert resolved is mt_lib2


def test_ambiguous_within_dependencies_raises():
    mt_lib2 = ModuleTypeDef(name="CIP", origin_lib="Lib2")
    mt_lib3 = ModuleTypeDef(name="CIP", origin_lib="Lib3")
    bp = BasePicture(
        header=_header(),
        origin_lib="Lib1",
        moduletype_defs=[mt_lib2, mt_lib3],
    )

    with pytest.raises(ValueError):
        _resolve_moduletype_def_strict(
            bp, "CIP", current_library="Lib1", library_dependencies={"lib1": ["lib2", "lib3"]}
        )


def test_resolves_same_library_prefers_draft_source_file():
    mt_source = ModuleTypeDef(name="CIP", origin_lib="Lib1", origin_file="DiluteLib.s")
    mt_fallback = ModuleTypeDef(name="CIP", origin_lib="Lib1", origin_file="ModullLib.x")
    bp = BasePicture(
        header=_header(),
        origin_lib="Lib1",
        origin_file="Root.s",
        moduletype_defs=[mt_fallback, mt_source],
    )

    resolved = _resolve_moduletype_def_strict(bp, "CIP", current_library="Lib1", library_dependencies={"lib1": []})

    assert resolved is mt_source


def test_same_file_definition_wins_over_same_library_duplicates():
    local = ModuleTypeDef(name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitF.x", is_private=True)
    other = ModuleTypeDef(name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitH.x")
    bp = BasePicture(
        header=_header(),
        origin_lib="ProjectLib",
        origin_file="AlphaUnitF.x",
        moduletype_defs=[other, local],
    )

    resolved = _resolve_moduletype_def_strict(
        bp,
        "Stop_Drain",
        current_library="ProjectLib",
        current_file="AlphaUnitF.x",
    )

    assert resolved is local


def test_private_definition_is_not_visible_from_another_unit():
    private = ModuleTypeDef(name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitF.x", is_private=True)
    public = ModuleTypeDef(name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitH.x")
    bp = BasePicture(
        header=_header(),
        origin_lib="ProjectLib",
        origin_file="AlphaUnitE.s",
        moduletype_defs=[private, public],
    )

    resolved = _resolve_moduletype_def_strict(
        bp,
        "Stop_Drain",
        current_library="ProjectLib",
        current_file="AlphaUnitE.s",
        source_dependencies={"ALPHAUNITE": ["AlphaUnitH"]},
    )

    assert resolved is public


def test_source_dependencies_narrow_same_library_duplicates():
    first = ModuleTypeDef(name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitF.x")
    second = ModuleTypeDef(name="Stop_Drain", origin_lib="ProjectLib", origin_file="AlphaUnitH.x")
    bp = BasePicture(
        header=_header(),
        origin_lib="ProjectLib",
        origin_file="AlphaUnitE.s",
        moduletype_defs=[first, second],
    )

    resolved = _resolve_moduletype_def_strict(
        bp,
        "Stop_Drain",
        current_library="ProjectLib",
        current_file="AlphaUnitE.s",
        library_dependencies={"projectlib": ["alphaunith"]},
        source_dependencies={"ALPHAUNITE": ["alphaunith"]},
    )

    assert resolved is second


def test_resolution_helper_source_preference_and_label_edges():
    from sattlint.resolution.common import (  # noqa: PLC0415
        dedupe_moduletype_defs,
        format_moduletype_label,
        narrow_matches_by_source_preference,
        path_startswith_casefold,
        preferred_source_extensions,
    )

    draft = ModuleTypeDef(name="CIP", origin_lib="Lib1", origin_file="DiluteLib.s")
    duplicate = ModuleTypeDef(name="CIP", origin_lib="Lib1", origin_file="DiluteLib.s")
    official = ModuleTypeDef(name="CIP", origin_lib="Lib1", origin_file="ModullLib.x")
    bare = ModuleTypeDef(name="Bare")

    assert path_startswith_casefold(["BasePicture", "Child"], ["basepicture"]) is True
    assert path_startswith_casefold(["BasePicture"], ["BasePicture", "Child"]) is False
    assert path_startswith_casefold(["BasePicture", "Child"], ["BasePicture", "Other"]) is False

    assert format_moduletype_label(draft) == "Lib1:CIP (DiluteLib.s)"
    assert format_moduletype_label(ModuleTypeDef(name="CIP", origin_lib="Lib1")) == "Lib1:CIP"
    assert format_moduletype_label(bare) == "Bare"

    assert dedupe_moduletype_defs([draft, duplicate, official, bare]) == [draft, official, bare]
    assert preferred_source_extensions("Root.s") == [".s", ".x"]
    assert preferred_source_extensions("Root.x") == [".x", ".s"]
    assert preferred_source_extensions(None) == []
    assert preferred_source_extensions("Root.txt") == []

    assert narrow_matches_by_source_preference([draft], [".x"]) == [draft]
    assert narrow_matches_by_source_preference([draft, official], []) == [draft, official]
    assert narrow_matches_by_source_preference([draft, official], [".s", ".x"]) == [draft]
    assert narrow_matches_by_source_preference([bare, ModuleTypeDef(name="Other")], [".s"]) == [
        bare,
        ModuleTypeDef(name="Other"),
    ]


def test_resolve_moduletype_strict_uses_origin_library_and_reports_missing_or_ambiguous():
    local = ModuleTypeDef(name="CIP", origin_lib="Lib1", origin_file="LocalA.txt")
    local_other = ModuleTypeDef(name="CIP", origin_lib="Lib1", origin_file="LocalB.txt")
    dependency = ModuleTypeDef(name="CIP", origin_lib="Lib2", origin_file="Dep.s")
    bp = BasePicture(
        header=_header(),
        origin_lib="Lib1",
        moduletype_defs=[local, local_other, dependency],
    )

    with pytest.raises(ValueError, match="Ambiguous moduletype 'CIP'") as exc_info:
        _resolve_moduletype_def_strict(bp, "CIP")

    message = str(exc_info.value)
    assert "Lib1:CIP (LocalA.txt)" in message
    assert "Lib1:CIP (LocalB.txt)" in message

    missing_bp = BasePicture(header=_header(), origin_lib="Lib1", moduletype_defs=[])
    with pytest.raises(ValueError, match="Some libraries are unavailable"):
        _resolve_moduletype_def_strict(
            missing_bp,
            "MissingType",
            unavailable_libraries={"AlphaUnitD"},
        )


def test_strict_path_prefers_enclosing_draft_moduletype_definition():
    transfer_source = ModuleTypeDef(
        name="Transfer",
        origin_lib="ProjectLib",
        origin_file="DiluteLib.s",
        submodules=[SingleModule(header=_header("Dilute"), moduledef=None)],
    )
    transfer_fallback = ModuleTypeDef(
        name="Transfer",
        origin_lib="ProjectLib",
        origin_file="ModullLib.x",
        submodules=[SingleModule(header=_header("Legacy"), moduledef=None)],
    )
    wrapper = ModuleTypeDef(
        name="Wrapper",
        origin_lib="ProjectLib",
        origin_file="DiluteLib.s",
        submodules=[ModuleTypeInstance(header=_header("Transfer"), moduletype_name="Transfer")],
    )
    bp = BasePicture(
        header=_header("BasePicture"),
        origin_lib="AppLib",
        origin_file="Root.s",
        moduletype_defs=[transfer_fallback, transfer_source, wrapper],
        submodules=[ModuleTypeInstance(header=_header("Wrapper"), moduletype_name="Wrapper")],
    )

    resolved = _resolve_module_by_strict_path(bp, "Wrapper.Transfer.Dilute")

    assert resolved.node.header.name == "Dilute"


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

    bp = BasePicture(
        header=_header("BasePicture"),
        origin_lib="AppLib",
        origin_file="Root.x",
        datatype_defs=[dt_lib1, dt_lib2],
        moduletype_defs=[cip_lib1, cip_lib2, wrapper],
        localvariables=[],
        submodules=[ModuleTypeInstance(header=_header("WrapperInst"), moduletype_name="Wrapper")],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp, debug=False, fail_loudly=False)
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


def test_module_lookup_and_scope_helpers_cover_typedef_and_regular_paths():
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

    assert find_module_by_name(bp, "mytype") is typedef
    assert find_module_by_name(bp, "child") is child
    assert find_module_by_name(bp, "missing") is None

    assert get_module_path(bp, typedef) == ["BasePicture", "TypeDef:MyType"]
    assert get_module_path(bp, child) == ["BasePicture", "Child"]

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
    graph = ProjectGraph()
    graph.add_library_dependencies("AppLib", ["Lib2"])
    return bp, graph


def test_analyzer_resolves_dependency_moduletype_from_graph_dependencies():
    bp, graph = _library_dependency_picture()

    analyzer = VariablesAnalyzer(bp, fail_loudly=False, library_dependencies=graph.library_dependencies)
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

    assert captured["library_dependencies"] == {"APPLIB": {"LIB2"}}


def test_missing_moduletype_lists_only_the_candidates_the_lookup_considered():
    hidden = ModuleTypeDef(name="Hidden", origin_lib="Lib1")
    indexed = ModuleTypeDef(name="Indexed", origin_lib="Lib2")
    bp = BasePicture(
        header=_header(),
        origin_lib="Lib1",
        moduletype_defs=[hidden],
    )

    with pytest.raises(ValueError, match="Unknown moduletype 'Missing'") as exc_info:
        _resolve_moduletype_def_strict(
            bp,
            "Missing",
            moduletype_index={"indexed": [indexed]},
        )

    message = str(exc_info.value)
    assert "Indexed" in message
    assert "Hidden" not in message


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
            current_library,
            current_file,
            unavailable_libraries,
            moduletype_index,
            library_dependencies,
            source_dependencies,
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
    graph = ProjectGraph()
    graph.source_dependencies["alphaunitc"] = {"alphaunita"}

    variables_module.analyze_variables(bp, AnalysisContext(bp, graph))

    assert calls
    assert calls[0][0] == "AlphaUnitC.x"
    assert calls[0][1] == graph.source_dependencies

# pyright: reportPrivateUsage=false
"""Focused behavior tests for the Change Review project view and loader."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

import pytest

from sattlint.change_review import _project_view as project_view_module
from sattlint.change_review import loader as loader_module
from sattlint.change_review._project_view import (
    ProjectVersionView,
    ReviewDefinition,
    _add_expanded_fields,
    _BaseDeclaration,
    _collect_calls,
    _collect_declaration_nodes,
    _ExpandedFieldTemplate,
    _FieldDefinitionIndex,
    _initializer_text,
    _InstanceProjector,
    _match_field_definition,
    _normalized_module_path,
)
from sattlint.change_review.loader import load_version_snapshot
from sattlint.config.types import ConfigDict
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    BasePicture,
    ModuleDef,
    ModuleHeader,
    ModuleNode,
    ModuleNodeKind,
    ProjectIndex,
    ResolvedCall,
    ResolvedDefinition,
    SattLineProgram,
    SattLineProject,
    SourceSpan,
    SymbolKind,
    Variable,
    parse_source_text,
)
from tests.helpers.change_review_support import (
    OFFICIAL_PROGRAM,
    RECORD_FIELD_PROGRAM,
    build_cfg,
)

pytestmark = pytest.mark.unit


@dataclass(frozen=True)
class _FakeTree:
    nodes: tuple[ModuleNode, ...]


class _FakeIndex:
    def __init__(
        self,
        nodes: tuple[ModuleNode, ...] = (),
        definitions: dict[str, ResolvedDefinition] | None = None,
    ) -> None:
        self._tree = _FakeTree(nodes)
        self._definitions = definitions or {}
        self.lookup_keys: list[str] = []

    def module_tree(self, _root_name: str) -> _FakeTree:
        return self._tree

    def definition(self, key: str) -> ResolvedDefinition | None:
        self.lookup_keys.append(key)
        return self._definitions.get(key)


@dataclass(frozen=True)
class _InstanceCallFacts:
    instance_calls: tuple[ResolvedCall, ...]


@dataclass(frozen=True)
class _CallIndex:
    calls: tuple[ResolvedCall, ...]
    semantic_facts: _InstanceCallFacts


def _record_view(tmp_path: Path) -> ProjectVersionView:
    return ProjectVersionView.from_picture(
        parse_source_text(RECORD_FIELD_PROGRAM),
        entry_file=tmp_path / "Demo.s",
        workspace_root=tmp_path,
        include_dependency_modules=True,
    )


def _raw_variable(view: ProjectVersionView, name: str = "Rec") -> ResolvedDefinition:
    return next(
        definition
        for definition in view.index.definitions
        if definition.kind is SymbolKind.VARIABLE
        and definition.name == name
        and any(segment.startswith("TypeDef:") for segment in definition.module_path)
    )


def _raw_field(view: ProjectVersionView, name: str = "Flag") -> ResolvedDefinition:
    return next(
        definition
        for definition in view.index.definitions
        if definition.kind is SymbolKind.FIELD and definition.name == name
    )


def _program_source(name: str, statement: str) -> str:
    return f"""\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Status: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      {statement}
ENDDEF (*BasePicture*);
"""


def test_initializer_text_formats_supported_values() -> None:
    assert _initializer_text(None) is None
    assert _initializer_text(True) == "TRUE"
    assert _initializer_text(False) == "FALSE"
    assert _initializer_text(7) == "7"
    assert _initializer_text(2.5) == "2.5"
    assert _initializer_text("Label") == '"Label"'
    assert _initializer_text({"b": "ü", "a": 1}) == '{"a": 1, "b": "\\u00fc"}'
    marker = object()
    assert _initializer_text(marker) == repr(marker)


def test_normalized_module_path_handles_typedef_positions() -> None:
    assert _normalized_module_path(("Demo", "Module")) == ("Demo", "Module")
    assert _normalized_module_path(("TypeDef:RecType", "Inner")) == ("RecType", "Inner")
    assert _normalized_module_path(("TypeDef:RecType",)) == ("RecType",)
    assert _normalized_module_path(("Demo", "TypeDef:RecType", "Inner")) == ("RecType", "Inner")


def test_declaration_node_collection_reads_unit_definitions_without_building_references(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picture = parse_source_text(RECORD_FIELD_PROGRAM)
    picture.origin_file = "Demo.s"
    project = SattLineProject.from_programs(
        {
            "Demo": SattLineProgram(
                name="Demo",
                code=picture,
                source_path=Path("Demo.s"),
                library=None,
            )
        }
    )

    def fail_references(_index: ProjectIndex) -> None:
        raise AssertionError("declaration node collection must not build references")

    monkeypatch.setattr(ProjectIndex, "_ensure_references", fail_references)
    moduletypes, fields = _collect_declaration_nodes(project)

    assert [node.name for node in moduletypes] == ["HolderType"]
    assert [definition.name for definition in fields] == ["Flag"]
    assert all(definition.kind is SymbolKind.FIELD for definition in fields)
    assert project.index._references_built is False


def test_view_helpers_handle_dependency_mode_and_missing_reference_source(tmp_path: Path) -> None:
    picture = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="Root",
        moduledef=ModuleDef(),
    )
    view = ProjectVersionView.from_picture(
        picture,
        entry_file=tmp_path / "Root.s",
        workspace_root=tmp_path,
        include_dependency_modules=True,
    )

    assert view.is_root_origin("Elsewhere.s", "OtherLib") is True
    assert view.resolve_moduletype(None) is None
    assert view.resolve_moduletype("") is None
    assert view.references_at(None, None, SourceSpan(start=0, end=1, line=1, column=1)) == ()


def test_dependency_program_definitions_and_calls_stay_outside_the_root_view(tmp_path: Path) -> None:
    root_picture = parse_source_text(_program_source("Demo", "Status = ABS(Status);"))
    root_picture.origin_file = "Demo.x"
    root_picture.origin_lib = "DemoLib"
    dependency_picture = parse_source_text(_program_source("Dep", "Status = SIN(Status);"))
    dependency_picture.origin_file = "Dep.s"
    dependency_picture.origin_lib = "DepLib"
    project = SattLineProject.from_programs(
        {
            "Demo": SattLineProgram(
                name="Demo",
                code=root_picture,
                source_path=Path("Demo.x"),
                library="DemoLib",
            ),
            "Dep": SattLineProgram(
                name="Dep",
                code=dependency_picture,
                source_path=Path("Dep.s"),
                library="DepLib",
            ),
        }
    )

    root_view = ProjectVersionView.from_project(
        project,
        root_name="Demo",
        entry_file=Path("Demo.x"),
        workspace_root=tmp_path,
        include_dependency_modules=False,
    )
    full_view = ProjectVersionView.from_project(
        project,
        root_name="Demo",
        entry_file=Path("Demo.x"),
        workspace_root=tmp_path,
        include_dependency_modules=True,
    )

    root_paths = {definition.canonical_path for definition in root_view.definitions}
    full_paths = {definition.canonical_path for definition in full_view.definitions}
    assert "Demo.Status" in root_paths
    assert "Dep.Status" not in root_paths
    assert "Dep.Status" in full_paths
    assert [call.name for call in root_view.calls] == ["ABS"]
    assert {call.name for call in full_view.calls} == {"ABS", "SIN"}


def test_collect_calls_deduplicates_repeated_call_entries(tmp_path: Path) -> None:
    picture = parse_source_text(_program_source("Demo", "Status = ABS(Status);"))
    picture.origin_file = "Demo.x"
    picture.origin_lib = "DemoLib"
    project = SattLineProject.from_programs(
        {
            "Demo": SattLineProgram(
                name="Demo",
                code=picture,
                source_path=Path("Demo.x"),
                library="DemoLib",
            )
        }
    )
    call = project.index.calls[0]
    other_call = replace(call, line=call.line + 1)
    fake_index = _CallIndex(
        calls=(call,),
        semantic_facts=_InstanceCallFacts(instance_calls=(call, other_call)),
    )

    calls = _collect_calls(
        cast(ProjectIndex, fake_index),
        root_origin_file="Demo.x",
        root_origin_library="DemoLib",
        include_dependency_modules=True,
    )

    assert calls == (call, other_call)


def test_expanded_fields_skip_missing_datatypes_and_expansion_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    view = _record_view(tmp_path)
    raw_variable = _raw_variable(view)
    base = next(definition for definition in view.definitions if definition.canonical_path == "HolderType.Rec")
    normalized = _normalized_module_path(raw_variable.module_path)

    skipped_declarations: list[_BaseDeclaration] = []
    skipped_definitions: dict[tuple[str, ...], ReviewDefinition] = {}
    _add_expanded_fields(
        replace(raw_variable, datatype=None),
        normalized=normalized,
        base=base,
        index=view.index,
        root_name=view.root_name,
        field_definitions=(),
        base_declarations=skipped_declarations,
        definitions_by_key=skipped_definitions,
    )
    assert skipped_declarations == []
    assert skipped_definitions == {}

    def _raise_expansion(*_args: object, **_kwargs: object) -> object:
        raise ValueError("unsupported datatype")

    monkeypatch.setattr(project_view_module, "expand_leaf_paths", _raise_expansion)

    failed_declarations: list[_BaseDeclaration] = []
    failed_definitions: dict[tuple[str, ...], ReviewDefinition] = {}
    _add_expanded_fields(
        raw_variable,
        normalized=normalized,
        base=base,
        index=view.index,
        root_name=view.root_name,
        field_definitions=(),
        base_declarations=failed_declarations,
        definitions_by_key=failed_definitions,
    )
    assert failed_declarations == []
    assert failed_definitions == {}


def test_expanded_field_without_matching_definition_keeps_base_provenance(tmp_path: Path) -> None:
    view = _record_view(tmp_path)
    raw_variable = _raw_variable(view)
    normalized = _normalized_module_path(raw_variable.module_path)
    base = next(definition for definition in view.definitions if definition.canonical_path == "HolderType.Rec")
    declarations: list[_BaseDeclaration] = []
    definitions_by_key: dict[tuple[str, ...], ReviewDefinition] = {}

    _add_expanded_fields(
        raw_variable,
        normalized=normalized,
        base=base,
        index=view.index,
        root_name=view.root_name,
        field_definitions=(),
        base_declarations=declarations,
        definitions_by_key=definitions_by_key,
    )

    assert len(declarations) == 1
    field = declarations[0].definition
    assert field.canonical_path == "HolderType.Rec.Flag"
    assert field.kind == "field"
    assert field.field_path == "Flag"
    assert field.datatype == "boolean"
    assert field.initializer == "TRUE"
    assert field.source_file == base.source_file
    assert field.source_library == base.source_library
    assert field.declaration_span is not None
    assert field.declaration_span != base.declaration_span
    assert definitions_by_key == {("HOLDERTYPE", "REC", "FLAG"): field}


def test_match_field_definition_handles_missing_spans_and_candidates(tmp_path: Path) -> None:
    assert _match_field_definition((), Variable(name="Flag", datatype="boolean"), None) is None

    view = _record_view(tmp_path)
    raw_field = _raw_field(view)
    assert raw_field.span is not None
    declaration = Variable(name="Flag", datatype="boolean", declaration_span=raw_field.span)
    assert _match_field_definition((), declaration, None) is None

    mismatched = replace(raw_field, library="OtherLib")
    without_library = replace(raw_field, library=None)
    matched = replace(raw_field, library="SomeLib")
    assert _match_field_definition((mismatched, without_library), declaration, "SomeLib") is mismatched
    assert _match_field_definition((mismatched, matched), declaration, "SomeLib") is matched
    assert _match_field_definition((mismatched,), declaration, None) is mismatched


def test_field_definition_index_matches_spans_and_libraries(tmp_path: Path) -> None:
    view = _record_view(tmp_path)
    raw_field = _raw_field(view)
    assert raw_field.span is not None
    datatype = raw_field.datatype or "boolean"
    declaration = Variable(name=raw_field.name, datatype=datatype, declaration_span=raw_field.span)
    no_span = replace(raw_field, span=None)
    without_library = replace(raw_field, library=None)
    other_library = replace(raw_field, library="OtherLib")
    target_library = replace(raw_field, library="TargetLib")
    index = _FieldDefinitionIndex((no_span, without_library, other_library, target_library))

    assert index.match(Variable(name=raw_field.name, datatype=datatype), None) is None
    assert index.match(Variable(name="OtherField", datatype="boolean", declaration_span=raw_field.span), None) is None
    assert index.match(declaration, None) is without_library
    assert index.match(declaration, "TargetLib") is target_library
    assert index.match(declaration, "MissingLib") is without_library


_TYPEDEF_FIELD_TEMPLATE_SOURCE = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   RecType = RECORD DateCode_ 1
      Flag "state flag": boolean OpSave := True;
   ENDDEF (*RecType*);
TYPEDEFINITIONS
   HolderType = MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      FirstRec: RecType;
      SecondRec: RecType;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      FirstRec.Flag = SecondRec.Flag;
   ENDDEF (*HolderType*);

SUBMODULES
   FirstHolder Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : HolderType;
   SecondHolder Invocation
      ( 0.5 , 0.0 , 0.0 , 0.5 , 0.5
       ) : HolderType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""


def test_expanded_typedef_field_templates_reuse_and_stamp_every_instance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    picture = parse_source_text(_TYPEDEF_FIELD_TEMPLATE_SOURCE)
    expansion_calls: list[str] = []
    original_templates = project_view_module._build_expansion_templates

    def _counting_templates(
        datatype: str,
        *,
        index: ProjectIndex,
        root_name: str,
        field_definitions: tuple[ResolvedDefinition, ...],
        field_definition_index: _FieldDefinitionIndex | None,
    ) -> tuple[_ExpandedFieldTemplate, ...]:
        expansion_calls.append(datatype)
        return original_templates(
            datatype,
            index=index,
            root_name=root_name,
            field_definitions=field_definitions,
            field_definition_index=field_definition_index,
        )

    monkeypatch.setattr(project_view_module, "_build_expansion_templates", _counting_templates)
    view = ProjectVersionView.from_picture(
        picture,
        entry_file=tmp_path / "Demo.s",
        workspace_root=tmp_path,
        include_dependency_modules=True,
    )
    definitions = {definition.canonical_path: definition for definition in view.definitions}
    base_paths = ["HolderType.FirstRec.Flag", "HolderType.SecondRec.Flag"]
    instance_paths = [
        "Demo.FirstHolder.FirstRec.Flag",
        "Demo.FirstHolder.SecondRec.Flag",
        "Demo.SecondHolder.FirstRec.Flag",
        "Demo.SecondHolder.SecondRec.Flag",
    ]

    assert expansion_calls == ["RecType"]
    assert all(path in definitions for path in (*base_paths, *instance_paths))
    first_instance = definitions["Demo.FirstHolder.FirstRec.Flag"]
    second_instance = definitions["Demo.SecondHolder.FirstRec.Flag"]
    for path in instance_paths:
        field = definitions[path]
        assert field.kind == "field"
        assert field.field_path == "Flag"
        assert field.datatype == "boolean"
        assert field.initializer == "TRUE"
        assert field.modifiers == first_instance.modifiers
        assert field.declaration_span == first_instance.declaration_span
        assert field.declaration_span is not None
        assert field.declaration_span.line > 0
    assert first_instance.declaration_span == second_instance.declaration_span
    assert first_instance.source_file == second_instance.source_file
    assert first_instance.source_library == second_instance.source_library


def test_instance_projector_skips_missing_targets_and_seen_markers(tmp_path: Path) -> None:
    view = _record_view(tmp_path)
    raw_variable = _raw_variable(view)
    instance_node = ModuleNode(
        kind=ModuleNodeKind.INSTANCE,
        name="Inst",
        path=("Root", "Inst"),
        owner="ROOT",
        origin="Root.s",
        target_key="missing",
    )
    fake_index = _FakeIndex((instance_node,))
    definitions_by_key: dict[tuple[str, ...], ReviewDefinition] = {}
    projector = _InstanceProjector(
        index=cast(ProjectIndex, fake_index),
        root_name="Root",
        base_declarations=[],
        definitions_by_key=definitions_by_key,
    )

    projector.run()
    assert fake_index.lookup_keys == ["missing"]
    assert definitions_by_key == {}

    fake_index.lookup_keys.clear()
    projector._project_type("missing", ("Inst",), frozenset())
    assert fake_index.lookup_keys == ["missing"]
    assert definitions_by_key == {}

    type_definition = replace(raw_variable, module_path=("Root", "TypeDef:T"))
    seen_index = _FakeIndex((), {"type": type_definition})
    seen_projector = _InstanceProjector(
        index=cast(ProjectIndex, seen_index),
        root_name="Root",
        base_declarations=[],
        definitions_by_key=definitions_by_key,
    )
    seen_projector._project_type("type", ("Inst",), frozenset({("type", ("Inst",))}))
    assert seen_index.lookup_keys == []
    assert definitions_by_key == {}


def test_instance_projector_handles_missing_type_nodes_and_empty_relative_paths(tmp_path: Path) -> None:
    view = _record_view(tmp_path)
    raw_variable = _raw_variable(view)
    base_definition = ReviewDefinition(
        canonical_path="T.Value",
        kind="local",
        datatype="integer",
        declaration_module_path=("T",),
        display_module_path=("T",),
    )
    base_declaration = _BaseDeclaration(("T",), base_definition)
    type_definition = replace(raw_variable, module_path=("Root", "TypeDef:T"))
    node_index = _FakeIndex((), {"type": type_definition})
    missing_node_definitions: dict[tuple[str, ...], ReviewDefinition] = {}
    missing_node_projector = _InstanceProjector(
        index=cast(ProjectIndex, node_index),
        root_name="Root",
        base_declarations=[base_declaration],
        definitions_by_key=missing_node_definitions,
    )

    missing_node_projector._project_type("type", ("Inst",), frozenset())

    assert node_index.lookup_keys == ["type"]
    assert missing_node_definitions == {
        ("INST", "VALUE"): replace(
            base_definition,
            canonical_path="Inst.Value",
            declaration_module_path=("Inst",),
            display_module_path=("Inst",),
        )
    }

    child_type_definition = replace(raw_variable, module_path=("Root", "TypeDef:T", "Child"))
    child_base_definition = ReviewDefinition(
        canonical_path="T.Child.Value",
        kind="local",
        datatype="integer",
        declaration_module_path=("T", "Child"),
        display_module_path=("T", "Child"),
    )
    child_base_declaration = _BaseDeclaration(("T", "Child"), child_base_definition)
    type_node = ModuleNode(
        kind=ModuleNodeKind.MODULE_TYPE,
        name="T",
        path=("Root", "TypeDef:T"),
        owner="ROOT",
        origin="Root.s",
        definition_key="type",
    )
    child_node = ModuleNode(
        kind=ModuleNodeKind.INSTANCE,
        name="Child",
        path=("Root", "TypeDef:T", "Child"),
        owner="ROOT",
        origin="Root.s",
        target_key="child_type",
    )
    child_index = _FakeIndex((type_node, child_node), {"type": child_type_definition})
    child_definitions: dict[tuple[str, ...], ReviewDefinition] = {}
    child_projector = _InstanceProjector(
        index=cast(ProjectIndex, child_index),
        root_name="Root",
        base_declarations=[child_base_declaration],
        definitions_by_key=child_definitions,
    )

    child_projector._project_type("type", ("Inst",), frozenset())

    assert child_index.lookup_keys == ["type"]
    assert child_definitions[("INST", "VALUE")].canonical_path == "Inst.Value"


def test_instance_projector_handles_empty_module_paths(tmp_path: Path) -> None:
    del tmp_path
    definition = ReviewDefinition(
        canonical_path="Value",
        kind="local",
        datatype="integer",
        declaration_module_path=(),
        display_module_path=(),
    )
    projector = _InstanceProjector(
        index=cast(ProjectIndex, _FakeIndex()),
        root_name="Root",
        base_declarations=[_BaseDeclaration((), definition)],
        definitions_by_key={},
    )

    templates = projector._declarations_for_type("type", ())
    assert len(templates) == 1
    assert templates[0].normalized_path == ()
    assert templates[0].relative_path == ()
    assert templates[0].definition is definition


def test_load_version_snapshot_requires_a_parser_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = build_cfg(tmp_path)
    picture = parse_source_text(OFFICIAL_PROGRAM)

    def _fake_loader(_config: ConfigDict, _program_name: str) -> tuple[BasePicture, ProjectGraph]:
        return picture, ProjectGraph()

    monkeypatch.setattr(loader_module.project_loading, "load_program_ast", _fake_loader)

    with pytest.raises(RuntimeError, match="Change Review load did not retain a parser project for 'Demo'"):
        load_version_snapshot(cfg, "Demo", mode="official")

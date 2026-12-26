"""Contract tests for the supported ``sattline-parser`` surface.

These tests parse one fixture through the published parser and assert the exact
tree shapes the analyzers depend on. They are the destination for the parser
migration: a shape asserted here must keep working after the reflective
traversal layer is removed, and a shape that stops appearing here is a silent
loss of variable references.

The tests import only the supported doors: the top-level parse entry point,
``sattline_parser.ast``, and the one deep discovery rule that
``sattlint.parser_api`` re-exports.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
import sattline_parser
import sattline_parser.api as parser_core_api
import sattline_parser.project as parser_project
from sattline_parser import ast as parser_ast
from sattline_parser import outcomes as parser_outcomes
from sattline_parser import parse_source_text
from sattline_parser import preprocessing as parser_preprocessing
from sattline_parser import review as parser_review
from sattline_parser import semantics as parser_semantics
from sattline_parser import source_slice as parser_source_slice
from sattline_parser.ast import (
    AssignClause,
    BasePicture,
    BinOp,
    ColourSpec,
    EnableClause,
    FlagClause,
    InteractObject,
    IntLiteral,
    ModuleDef,
    ModuleHeader,
    ModuleInViewClause,
    PickButton,
    ProcedureCall,
    ScalarDatatype,
    VarRef,
    VarTail,
    walk,
)
from sattline_parser.project.discovery import is_unit_name as discovery_is_unit_name

from sattlint import parser_api

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "parser_surface" / "ParserSurfaceShapes.s"
REPO_ROOT = Path(__file__).resolve().parents[2]

#: AST payloads the parser used to emit between phases. They are transformer
#: internals in the target parser and must never reach SattLint again.
RETIRED_PAYLOAD_NAMES = (
    "ClipValue",
    "CommonProperties",
    "CoordinateClipping",
    "Grid",
    "ModuleOptions",
    "SeqLayers",
    "TwoLayers",
    "Zoomable",
)


@pytest.fixture(scope="module")
def picture() -> BasePicture:
    return parse_source_text(FIXTURE_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def module_def(picture: BasePicture) -> ModuleDef:
    definition = picture.moduledef
    assert definition is not None
    return definition


@pytest.fixture(scope="module")
def child_header(picture: BasePicture) -> ModuleHeader:
    return picture.submodules[0].header


@pytest.fixture(scope="module")
def text_box(module_def: ModuleDef) -> InteractObject:
    return next(obj for obj in module_def.interact_objects if obj.type == "TextBox_")


def test_text_object_names_a_variable_through_text_vars(module_def: ModuleDef) -> None:
    text_object = next(obj for obj in module_def.graph_objects if obj.type == "TextObject")

    assert text_object.properties.get("text_vars") == [VarRef("TextVar")]


def test_pick_button_names_a_variable_through_its_reference(text_box: InteractObject) -> None:
    body = text_box.properties.get("body")
    assert body is not None
    pick_button = next(entry for entry in body if isinstance(entry, PickButton))

    assert pick_button.value == "PickVar"
    assert pick_button.reference == VarRef("PickVar")


def test_header_named_argument_is_an_assignment_with_a_concrete_literal(
    child_header: ModuleHeader,
) -> None:
    assign = child_header.arguments.assigns[0]

    assert assign == AssignClause(name="Param1", value=5)
    assert isinstance(assign.value, IntLiteral)


def test_header_bound_enable_names_its_variable(child_header: ModuleHeader) -> None:
    assert child_header.arguments.enable == EnableClause(enabled=True, tail=VarTail(direction="in", value="Flag"))


def test_header_keeps_coordinate_tails_apart_from_named_arguments(
    child_header: ModuleHeader,
) -> None:
    arguments = child_header.arguments

    assert child_header.invoke_coord_tails == [VarTail(direction="in", value="PosVar")]
    assert arguments.assigns == (AssignClause(name="Param1", value=5),)
    assert arguments.module_in_view == ModuleInViewClause(in_view=True, tail=VarTail(direction="out", value="OutVal"))
    assert arguments.enable is not None


def test_module_definition_clipping_tails_name_their_variables(module_def: ModuleDef) -> None:
    clipping = module_def.clipping
    assert clipping is not None

    assert clipping.tails == (VarTail(direction="in", value="ClipVar"),)
    assert module_def.clipping_bounds == ((-1.0, -1.0), (1.0, 1.0))


def test_interactor_keeps_an_outvar_tail(text_box: InteractObject) -> None:
    assert text_box.properties.get("tails") == [VarTail(direction="out", value="OutVal")]


def test_procedure_call_keeps_an_expression_argument(module_def: ModuleDef) -> None:
    button = next(obj for obj in module_def.interact_objects if obj.type == "ComButProc_")
    procedure = button.properties.get("procedure")

    assert isinstance(procedure, ProcedureCall)
    assert procedure.name == "ToggleWindow"
    assert len(procedure.args) == 1
    argument = procedure.args[0]
    assert isinstance(argument, BinOp)
    assert argument.op == "+"
    assert isinstance(argument.left, VarRef)
    assert argument.left.name == "ProcArg"
    assert argument.right == 1


def test_interactor_body_holds_typed_assignment_flag_and_colour(
    text_box: InteractObject,
) -> None:
    body = text_box.properties.get("body")
    assert body is not None

    assign = next(entry for entry in body if isinstance(entry, AssignClause))
    assert assign == AssignClause(name="Variable", value=0, tail=VarTail(direction="out", value="OutVal"))

    flags = {entry.name for entry in body if isinstance(entry, FlagClause)}
    assert flags == {"Int_Value", "Custom_Flag"}

    colour = next(entry for entry in body if isinstance(entry, ColourSpec))
    assert colour.kind == "fill"
    assert [assignment.key for assignment in colour.assignments] == ["Colour0", "Colour1"]


def test_walk_reaches_references_and_bound_tails(picture: BasePicture) -> None:
    nodes = [event.node for event in walk(picture)]

    references = {node.name for node in nodes if isinstance(node, VarRef)}
    bound_tails = {(node.direction, node.bound_name) for node in nodes if isinstance(node, VarTail)}

    assert references == {"TextVar", "PickVar", "ProcArg", "Flag"}
    assert bound_tails == {
        ("in", "Flag"),
        ("in", "PosVar"),
        ("in", "ClipVar"),
        ("out", "OutVal"),
    }


def test_module_layout_blocks_are_singular(picture: BasePicture) -> None:
    assert isinstance(picture.moduledef, ModuleDef)
    assert picture.modulecode is not None
    assert not hasattr(picture, "moduledefs")
    assert not hasattr(picture, "modulecodes")


def test_variable_datatype_is_a_scalar_datatype(picture: BasePicture) -> None:
    text_var = next(variable for variable in picture.localvariables if variable.name == "TextVar")

    assert text_var.datatype is ScalarDatatype.STRING


def test_retired_payloads_are_gone_from_the_parser_ast() -> None:
    for name in RETIRED_PAYLOAD_NAMES:
        assert not hasattr(parser_ast, name), f"{name} is back in sattline_parser.ast"


def test_surface_module_does_not_re_export_retired_payloads() -> None:
    for name in RETIRED_PAYLOAD_NAMES:
        assert not hasattr(parser_api, name), f"{name} is back in sattlint.parser_api"


def test_parser_api_unit_name_rule_is_the_discovery_rule() -> None:
    assert parser_api.is_unit_name is discovery_is_unit_name
    assert parser_api.is_unit_name("A" * 21)
    assert not parser_api.is_unit_name("Bad Name")


def _declared_parser_requirement() -> str:
    with (REPO_ROOT / "pyproject.toml").open("rb") as handle:
        project = tomllib.load(handle)
    dependencies = project["project"]["dependencies"]
    return next(dependency for dependency in dependencies if dependency.startswith("sattline-parser"))


def test_installed_parser_matches_declared_pin() -> None:
    requirement = _declared_parser_requirement()
    assert requirement.startswith("sattline-parser=="), requirement

    pinned = requirement.split("==", 1)[1].strip()
    assert pinned == sattline_parser.__version__, (
        f"declared parser {pinned} does not match installed {sattline_parser.__version__}"
    )


def test_declared_parser_requirement_is_pinned_exactly() -> None:
    requirement = _declared_parser_requirement()
    assert requirement.startswith("sattline-parser=="), requirement

    pinned = requirement.split("==", 1)[1].strip()
    assert pinned
    assert not any(operator in pinned for operator in "<>=!,"), requirement


def test_semantic_and_graphics_surface_reexports_parser_objects() -> None:
    assert parser_api.ExpressionKind is sattline_parser.ExpressionKind
    assert parser_api.FieldRole is sattline_parser.FieldRole
    assert parser_api.StatementKind is sattline_parser.StatementKind
    assert parser_api.expression_kind is sattline_parser.expression_kind
    assert parser_api.field_role is sattline_parser.field_role
    assert parser_api.semantic_diff is sattline_parser.semantic_diff
    assert parser_api.semantic_fingerprint is sattline_parser.semantic_fingerprint
    assert parser_api.statement_kind is sattline_parser.statement_kind
    assert parser_api.GraphicsFieldBinding is parser_project.GraphicsFieldBinding
    assert parser_api.GraphicsModuleEnvironment is parser_project.GraphicsModuleEnvironment
    assert parser_api.GraphicsModulePath is parser_project.GraphicsModulePath
    assert parser_api.parse_identifier_segments is parser_ast.parse_identifier_segments


def test_revision_surface_reexports_parser_objects() -> None:
    for name in (
        "DatecodeConflictState",
        "DatecodePresence",
        "DeclarationKind",
        "DeclarationRevision",
        "DeclarationRevisionIdentity",
        "DeclarationRevisionInventory",
        "RevisionComparison",
        "RevisionComparisonStatus",
        "RevisionFallbackReason",
        "RevisionUnitContext",
        "UnitKind",
        "compare_declaration_revisions",
        "declaration_revisions",
    ):
        assert getattr(parser_api, name) is getattr(sattline_parser, name)
    assert parser_api.project_declaration_revisions is parser_project.project_declaration_revisions
    assert parser_api.unit_revision_context is parser_project.unit_revision_context


def test_project_and_source_surface_reexports_parser_objects() -> None:
    assert parser_api.ProjectIndex is parser_project.ProjectIndex
    assert parser_api.ProjectSession is parser_project.ProjectSession
    assert parser_api.ParserCacheStatus is parser_project.ParserCacheStatus
    assert parser_api.parser_cache_status is parser_project.parser_cache_status
    assert parser_api.ResolvedDefinition is parser_project.ResolvedDefinition
    assert parser_api.ResolvedReference is parser_project.ResolvedReference
    assert parser_api.ResolvedCall is parser_project.ResolvedCall
    assert parser_api.ResolvedAccess is parser_project.ResolvedAccess
    assert parser_api.module_contract is parser_project.module_contract
    assert parser_api.query_facts is parser_project.query_facts
    assert parser_api.discover_targets is parser_project.discover_targets
    assert parser_api.ordered_lookup_bases is parser_project.ordered_lookup_bases
    assert parser_api.SourceDocument is parser_preprocessing.SourceDocument
    assert parser_api.preprocess_source is parser_preprocessing.preprocess_source
    assert parser_api.review_source_picture is parser_review.review_source_picture
    assert parser_api.review_source_text is parser_review.review_source_text
    assert parser_api.source_slice is parser_source_slice.source_slice
    assert parser_api.SourceSliceResult is parser_source_slice.SourceSliceResult
    assert parser_api.parse_and_validate_file is parser_core_api.parse_and_validate_file
    assert parser_api.PARSE_FAILURES is parser_core_api.PARSE_FAILURES
    assert parser_api.RecordGraph is parser_semantics.RecordGraph
    assert parser_api.ScopeGraph is parser_semantics.ScopeGraph
    assert parser_api.expand_leaf_paths is parser_semantics.expand_leaf_paths
    assert parser_api.ResolutionOutcome is parser_outcomes.ResolutionOutcome
    assert parser_api.OutcomeKind is parser_outcomes.OutcomeKind
    assert parser_api.OutcomeReason is parser_outcomes.OutcomeReason

"""Public parser AST node and field census.

The analyzers, indexes, and resolution layers are written against the public
parser AST. When the parser adds a node or a field, nothing in SattLint fails:
the new surface is simply never visited. This module pins the complete public
AST surface so a parser upgrade that changes it fails here with the exact node
and field names, instead of silently leaving part of the tree unhandled.

Two checks back the census:

- the pinned census must equal the public dataclasses ``parser_api`` exports
  from ``sattline_parser.models``;
- every node and every field must be referenced by SattLint source, or the
  field must carry a written review entry explaining why it is not consumed.

A reviewed field is not an unhandled field. It is a deliberate decision that
the analyzers and indexes do not need it, recorded where the next parser
upgrade will see it.
"""

from __future__ import annotations

import dataclasses
import inspect
import re
from pathlib import Path
from typing import ClassVar, Protocol

from sattlint import parser_api


class _DataclassNode(Protocol):
    """A dataclass class, as far as the census reads it."""

    __dataclass_fields__: ClassVar[dict[str, dataclasses.Field[object]]]


#: Node name -> fields in declaration order, for every public AST dataclass.
AST_NODE_CENSUS: dict[str, tuple[str, ...]] = {
    "Alignment": (
        "value",
        "span",
    ),
    "AssignClause": (
        "name",
        "value",
        "tail",
        "span",
    ),
    "Assignment": (
        "target",
        "value",
        "span",
    ),
    "BasePicture": (
        "header",
        "name",
        "program_name",
        "header_info",
        "position",
        "datatype_defs",
        "moduletype_defs",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "origin_file",
        "origin_lib",
        "trailing_comments",
        "datecode",
        "is_frame_module",
        "sections",
        "full_range",
    ),
    "BinOp": (
        "left",
        "op",
        "right",
        "span",
    ),
    "BoolOp": (
        "op",
        "operands",
        "span",
    ),
    "ClippingClause": (
        "bounds",
        "tails",
        "span",
        "corner_tails",
        "corner_clippings",
    ),
    "CodeComment": (
        "text",
        "span",
    ),
    "ColourSpec": (
        "kind",
        "width",
        "assignments",
        "style",
        "span",
    ),
    "Compare": (
        "left",
        "op",
        "right",
        "span",
    ),
    "DataType": (
        "name",
        "description",
        "datecode",
        "var_list",
        "origin_file",
        "origin_lib",
        "declaration_span",
        "trailing_comments",
    ),
    "EnableClause": (
        "enabled",
        "tail",
        "span",
    ),
    "Equation": (
        "kind",
        "name",
        "description",
        "position",
        "size",
        "code",
        "layer_info",
        "declaration_span",
    ),
    "FlagClause": (
        "name",
        "tail",
        "span",
    ),
    "FrameModule": (
        "header",
        "datecode",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "parametermappings",
        "trailing_comments",
        "sections",
        "full_range",
    ),
    "FuncCall": (
        "name",
        "args",
        "span",
    ),
    "FuncCallStmt": (
        "call",
        "span",
    ),
    "GraphObject": (
        "type",
        "properties",
        "span",
    ),
    "GraphicsBinding": (
        "kind",
        "raw_text",
        "value",
        "span",
        "stored_value",
        "declared_length",
        "separator",
        "payload",
        "payload_bytes",
        "effective_text",
        "expected_datatype",
        "parsed_value",
        "conversion",
        "normalized_payload",
        "position_map",
    ),
    "IfStmt": (
        "branches",
        "else_block",
        "span",
    ),
    "InteractObject": (
        "type",
        "properties",
        "span",
    ),
    "LitStringTail": (
        "keyword",
        "text",
        "span",
    ),
    "LiteralLeaf": (
        "relation",
        "field",
        "indices",
        "value",
    ),
    "ModuleArguments": (
        "layer",
        "enable",
        "module_in_view",
        "zoom_limits",
        "zoomable",
        "markers",
        "assigns",
        "span",
    ),
    "ModuleCode": (
        "items",
        "sequences",
        "equationblocks",
    ),
    "ModuleDef": (
        "clipping",
        "zoom_limits",
        "layer_limit",
        "grid",
        "zoomable",
        "graph_objects",
        "interact_objects",
        "span",
    ),
    "ModuleHeader": (
        "name",
        "invoke_coord",
        "declaration_span",
        "arguments",
        "invoke_coord_tails",
        "groupconn",
        "groupconn_global",
        "description_comments",
        "coordinate_tails",
        "coordinate_clippings",
    ),
    "ModuleInViewClause": (
        "in_view",
        "tail",
        "span",
    ),
    "ModuleMarker": (
        "kind",
        "span",
    ),
    "ModuleTypeDef": (
        "name",
        "datecode",
        "is_private",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "groupconn",
        "groupconn_global",
        "origin_file",
        "origin_lib",
        "declaration_span",
        "description_comments",
        "trailing_comments",
        "sections",
    ),
    "ModuleTypeInstance": (
        "header",
        "moduletype_name",
        "parametermappings",
        "full_range",
    ),
    "NotOp": (
        "operand",
        "span",
    ),
    "ParameterMapping": (
        "target",
        "source_type",
        "is_duration",
        "is_source_global",
        "source",
        "source_literal",
        "span",
    ),
    "PickButton": (
        "value",
        "reference",
        "span",
    ),
    "ProcedureCall": (
        "name",
        "args",
        "span",
    ),
    "SFCAlternative": (
        "branches",
        "span",
    ),
    "SFCCodeBlocks": (
        "enter",
        "active",
        "exit",
    ),
    "SFCFork": (
        "targets",
        "has_break",
    ),
    "SFCParallel": (
        "branches",
        "span",
    ),
    "SFCStep": (
        "kind",
        "name",
        "code",
        "fork",
        "span",
    ),
    "SFCSubsequence": (
        "name",
        "body",
        "kind",
        "span",
    ),
    "SFCTransition": (
        "name",
        "condition",
        "fork",
        "span",
    ),
    "SFCTransitionSub": (
        "name",
        "body",
        "span",
    ),
    "ScaleSelector": (
        "mode",
        "span",
    ),
    "Sequence": (
        "name",
        "type",
        "description",
        "position",
        "size",
        "seq_options",
        "seqcontrol",
        "seqtimer",
        "code",
        "layer_info",
        "declaration_span",
    ),
    "SingleModule": (
        "header",
        "datecode",
        "moduleparameters",
        "localvariables",
        "submodules",
        "moduledef",
        "modulecode",
        "parametermappings",
        "trailing_comments",
        "sections",
        "full_range",
    ),
    "SourceSpan": (
        "start",
        "end",
        "line",
        "column",
    ),
    "TailedClause": (
        "key",
        "value",
        "tail",
        "span",
    ),
    "TernaryOp": (
        "branches",
        "else_expr",
        "span",
    ),
    "UnaryOp": (
        "op",
        "operand",
        "span",
    ),
    "VarRef": (
        "name",
        "state",
        "span",
        "segments",
    ),
    "VarTail": (
        "direction",
        "value",
        "span",
    ),
    "Variable": (
        "name",
        "datatype",
        "global_var",
        "const",
        "state",
        "opsave",
        "secure",
        "init_value",
        "has_explicit_default",
        "description",
        "declaration_span",
        "init_is_duration",
        "attribute_order",
    ),
    "ZoomLimits": (
        "minimum",
        "maximum",
        "span",
    ),
}

#: Fields the parser carries but SattLint deliberately does not consume.
#: Keyed by ``Node.field`` with the reason the analyzers and indexes skip it.
REVIEWED_UNUSED_FIELDS: dict[str, str] = {
    "BasePicture.header_info": "round-trip header text; the analyzers read header and declarations",
    "BasePicture.datecode": "unit identity; loaded programs are keyed by name, not datecode",
    "BasePicture.full_range": "layout metadata for parser incremental fragment reuse; analyzers read declaration_span and span fields",
    "BasePicture.is_frame_module": "frame kind is already carried by the FrameModule node",
    "BasePicture.trailing_comments": "presentation comments; the parser field-role registry omits them from fingerprints",
    "ClippingClause.corner_tails": "graphics corner metadata; layout reads bounds and tails",
    "ClippingClause.corner_clippings": "graphics corner metadata; layout reads bounds and tails",
    "DataType.datecode": "declaration identity; datatype analysis keys by name",
    "DataType.trailing_comments": "presentation comments; the parser field-role registry omits them from fingerprints",
    "Equation.layer_info": "layer metadata; analysis reads name, position, size, and code",
    "FrameModule.datecode": "unit identity; loaded programs are keyed by name, not datecode",
    "FrameModule.full_range": "layout metadata for parser incremental fragment reuse; analyzers read declaration_span and span fields",
    "FrameModule.trailing_comments": "presentation comments; the parser field-role registry omits them from fingerprints",
    "GraphicsBinding.declared_length": "wire length metadata; analysis reads raw_text and value",
    "GraphicsBinding.effective_text": "native-prefix metadata; analysis reads the complete raw_text",
    "GraphicsBinding.expected_datatype": "wire datatype provenance; analysis reads the typed value and raw_text",
    "GraphicsBinding.parsed_value": "wire parsed mirror; analysis reads the normalized value field",
    "GraphicsBinding.normalized_payload": "wire payload mirror; analysis reads the normalized raw_text",
    "GraphicsBinding.position_map": "multiline payload map; analysis reads the binding span",
    "ModuleArguments.zoom_limits": "graphics view metadata; module layout reads the module box",
    "ModuleArguments.zoomable": "graphics view metadata; module layout reads the module box",
    "ModuleDef.zoom_limits": "graphics view metadata; module layout reads the module box",
    "ModuleDef.layer_limit": "graphics layer metadata; module layout reads clipping and grid",
    "ModuleDef.zoomable": "graphics view metadata; module layout reads the module box",
    "ModuleHeader.groupconn_global": "graphics group connector metadata; layout reads the invocation box",
    "ModuleHeader.coordinate_tails": "graphics coordinate metadata; layout reads the resolved coordinate",
    "ModuleHeader.coordinate_clippings": "graphics coordinate metadata; layout reads the resolved coordinate",
    "ModuleHeader.description_comments": "presentation comments; the parser field-role registry omits them from fingerprints",
    "ModuleInViewClause.in_view": "view flag; the clause is consumed through its tail",
    "ModuleTypeDef.datecode": "declaration identity; module type analysis keys by name",
    "ModuleTypeDef.groupconn_global": "graphics group connector metadata; layout reads the module box",
    "ModuleTypeDef.description_comments": "presentation comments; the parser field-role registry omits them from fingerprints",
    "ModuleTypeDef.trailing_comments": "presentation comments; the parser field-role registry omits them from fingerprints",
    "ModuleTypeInstance.full_range": "layout metadata for parser incremental fragment reuse; analyzers read declaration_span and span fields",
    "Sequence.seqcontrol": "sequence header flag; analysis reads name, position, size, and body",
    "Sequence.seq_options": "written option spellings; the derived flags cover the option facts",
    "Sequence.seqtimer": "sequence header flag; analysis reads name, position, size, and body",
    "Sequence.layer_info": "layer metadata; analysis reads name, position, size, and body",
    "SingleModule.datecode": "invocation identity; analysis reads the header and mappings",
    "SingleModule.full_range": "layout metadata for parser incremental fragment reuse; analyzers read declaration_span and span fields",
    "SingleModule.trailing_comments": "presentation comments; the parser field-role registry omits them from fingerprints",
    "Variable.global_var": "declaration modifier; the parser already exposes modifiers including global",
    "Variable.has_explicit_default": "declaration detail; analysis uses init_value and init_is_duration",
    "Variable.attribute_order": "declaration spelling; analysis uses the resolved modifier flags",
}

SRC_DIR = Path(__file__).resolve().parents[2] / "src" / "sattlint"

#: The pinned node and field totals, so a change of either is visible in the
#: failure message even when a field is renamed on the same node.
PINNED_NODE_COUNT = 54
PINNED_FIELD_COUNT = 275


def _public_ast_dataclasses() -> dict[str, type[_DataclassNode]]:
    """Every dataclass ``parser_api`` exports from the parser's AST models."""
    nodes: dict[str, type[_DataclassNode]] = {}
    for name in parser_api.__all__:
        obj = getattr(parser_api, name)
        if not inspect.isclass(obj) or not dataclasses.is_dataclass(obj):
            continue
        if not obj.__module__.startswith("sattline_parser.models."):
            continue
        nodes[name] = obj
    return nodes


def _census() -> dict[str, tuple[str, ...]]:
    return {
        name: tuple(field.name for field in dataclasses.fields(node))
        for name, node in sorted(_public_ast_dataclasses().items())
    }


def _source_text() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in sorted(SRC_DIR.rglob("*.py")))


def _is_referenced(name: str, text: str) -> bool:
    return re.search(rf"\b{re.escape(name)}\b", text) is not None


def _census_diff(actual: dict[str, tuple[str, ...]], expected: dict[str, tuple[str, ...]]) -> list[str]:
    lines: list[str] = []
    for name in sorted(set(actual) - set(expected)):
        lines.append(f"new parser node {name!r}: decide how the analyzers and indexes handle it")
    for name in sorted(set(expected) - set(actual)):
        lines.append(f"removed parser node {name!r}: drop its handling from SattLint")
    for name in sorted(set(actual) & set(expected)):
        added = [field for field in actual[name] if field not in expected[name]]
        removed = [field for field in expected[name] if field not in actual[name]]
        if added:
            lines.append(f"new field(s) on {name}: {added}: decide whether SattLint must read them")
        if removed:
            lines.append(f"removed field(s) on {name}: {removed}: drop their uses from SattLint")
    return lines


def test_ast_census_is_pinned() -> None:
    """The public AST surface is exactly the reviewed census."""
    actual = _census()
    diff = _census_diff(actual, AST_NODE_CENSUS)
    assert not diff, (
        "parser AST surface changed; review the analyzers and indexes, then update the census:\n" + "\n".join(diff)
    )
    assert len(actual) == PINNED_NODE_COUNT
    assert sum(len(fields) for fields in actual.values()) == PINNED_FIELD_COUNT


def test_every_ast_node_is_consumed_by_sattlint() -> None:
    """A new node must be reached by SattLint, not merely present in the census."""
    text = _source_text()
    unreferenced = [name for name in _census() if not _is_referenced(name, text)]
    assert not unreferenced, (
        "parser AST nodes that no SattLint source references: "
        f"{unreferenced}. Handle them or record why they are inert."
    )


def test_every_ast_field_is_handled_or_reviewed() -> None:
    """Every field is read by SattLint or carries a written review decision."""
    text = _source_text()
    unreviewed: list[str] = []
    for node, fields in _census().items():
        for field in fields:
            key = f"{node}.{field}"
            if _is_referenced(field, text):
                continue
            if key in REVIEWED_UNUSED_FIELDS:
                continue
            unreviewed.append(key)
    assert not unreviewed, (
        "parser AST fields that SattLint neither reads nor reviews: "
        f"{unreviewed}. Read them or add a reason to REVIEWED_UNUSED_FIELDS."
    )


def test_reviewed_field_entries_are_live() -> None:
    """A review entry must name a real field, so stale decisions cannot linger."""
    census = _census()
    stale: list[str] = []
    for key in REVIEWED_UNUSED_FIELDS:
        node, _, field = key.partition(".")
        if node not in census or field not in census[node]:
            stale.append(key)
    assert not stale, f"review entries for fields that no longer exist: {stale}"

"""Span-normalized structural normalization for SattLine AST nodes.

The semantic diff compares *meaningful* structure, not exact parse output.
All AST nodes carry ``SourceSpan`` (and layout) fields that differ between two
files purely because of formatting or geometry. This module produces a
canonical, hashable fingerprint of any AST value with those fields stripped, so
two semantically equal snippets normalize to equal fingerprints while genuine
logic changes produce different fingerprints.

Only the external ``sattline_parser`` AST model is understood here; the module
is otherwise generic dataclass traversal.
"""

from __future__ import annotations

from dataclasses import Field, fields, is_dataclass
from enum import Enum
from typing import TypeIs

#: Fields the parser does not mark as layout, but Change Review treats as
#: presentation-only. Comment streams are the product policy; ``span`` and
#: ``declaration_span`` cover SattLint's own models, which do not carry parser
#: metadata. Every other field is semantic unless the parser marks it layout.
_SATTLINT_IGNORED_FIELDS = frozenset(
    {
        "trailing_comments",
        "description_comments",
        "span",
        "declaration_span",
    }
)


def _is_object_sequence(value: object) -> TypeIs[list[object] | tuple[object, ...]]:
    """Whether a value is a list or tuple, with ``object`` elements."""
    return isinstance(value, list | tuple)


def _is_object_set(value: object) -> TypeIs[set[object] | frozenset[object]]:
    """Whether a value is a set, with ``object`` elements."""
    return isinstance(value, (set, frozenset))


def _is_object_mapping(value: object) -> TypeIs[dict[object, object]]:
    """Whether a value is a dict, with ``object`` keys and values."""
    return isinstance(value, dict)


def _field_is_ignored(field: Field[object]) -> bool:
    return bool(field.metadata.get("layout")) or field.name in _SATTLINT_IGNORED_FIELDS


def normalize_ast_value(value: object) -> object:
    """Return a canonical, hashable fingerprint with spans/layout stripped."""
    if value is None:
        # Tagged so every normalized value is a tuple: dict keys and values are
        # sorted by their normalized form, and ``None`` would not compare.
        return ("none",)

    # Enum members of ``StrEnum`` and ``IntEnum`` are instances of ``str`` and
    # ``int``, so the kind tag has to be decided before the primitive check.
    # Primitive leaves are tagged by kind so ``True`` and ``1`` stay distinct.
    if isinstance(value, Enum):
        return ("enum", type(value).__name__, value.name)

    if isinstance(value, (bool, int, float, str)):
        return ("prim", type(value).__name__, value)

    if _is_object_sequence(value):
        tag = "tuple" if isinstance(value, tuple) else "list"
        return (tag, tuple(normalize_ast_value(item) for item in value))

    if _is_object_set(value):
        # Set iteration order is arbitrary, so sort the normalized members.
        normalized_set = tuple(normalize_ast_value(item) for item in value)
        return ("set", tuple(sorted(normalized_set, key=repr)))

    if _is_object_mapping(value):
        normalized_items = tuple(
            sorted((normalize_ast_value(key), normalize_ast_value(item)) for key, item in value.items())
        )
        return ("dict", normalized_items)

    if is_dataclass(value) and not isinstance(value, type):
        normalized_fields = tuple(
            sorted(
                (field.name, normalize_ast_value(getattr(value, field.name)))
                for field in fields(value)
                if not _field_is_ignored(field)
            )
        )
        return ("dc", type(value).__name__, normalized_fields)

    return ("other", type(value).__name__, repr(value))


def _field_pairs(fields_value: object) -> list[tuple[object, object]]:
    """The two-element entries of a normalized field list, ignoring malformed ones."""
    if not _is_object_sequence(fields_value):
        return []
    pairs: list[tuple[object, object]] = []
    for entry in fields_value:
        if _is_object_sequence(entry) and len(entry) == 2:
            pairs.append((entry[0], entry[1]))
    return pairs


def _field_value(fields_value: object, name: str) -> object | None:
    for field_name, value in _field_pairs(fields_value):
        if field_name == name:
            return value
    return None


def _primitive_shape(value: object) -> object:
    return ("value", type(value).__name__)


def statement_shape(fingerprint: object) -> object:
    """Coarse structural shape of a statement fingerprint.

    Leaf expression values are collapsed to their type so that two statements
    with the same skeleton but different literal/expression values share a
    shape. Equal shapes classify a change as expression-level; differing shapes
    classify it as a statement-level change.
    """
    if not _is_object_sequence(fingerprint) or not isinstance(fingerprint, tuple):
        return _primitive_shape(fingerprint)
    if not fingerprint:
        return ("value", "tuple")

    kind = fingerprint[0]
    if kind == "dc" and len(fingerprint) == 3:
        node_kind = str(fingerprint[1])
        field_items = fingerprint[2]
        if node_kind == "VarRef":
            return ("varref", _field_value(field_items, "name"))
        if node_kind == "Assignment":
            return (
                "assignment",
                statement_shape(_field_value(field_items, "target")),
                statement_shape(_field_value(field_items, "value")),
            )
        if node_kind == "FuncCallStmt":
            return ("callstmt", statement_shape(_field_value(field_items, "call")))
        if node_kind == "IfStmt":
            return (
                "if",
                statement_shape(_field_value(field_items, "branches")),
                statement_shape(_field_value(field_items, "else_block")),
            )
        if node_kind == "FuncCall":
            raw_args = _field_value(field_items, "args")
            args = raw_args if _is_object_sequence(raw_args) else ()
            return ("call", _field_value(field_items, "name"), len(args))
        if node_kind in {"BoolOp", "NotOp", "Compare", "BinOp", "UnaryOp", "TernaryOp"}:
            return ("expr", node_kind, statement_shape(_field_value(field_items, "op")))
        return ("dc", node_kind, tuple(statement_shape(value) for _, value in _field_pairs(field_items)))

    if kind in {"tuple", "list"} and len(fingerprint) == 2:
        raw_items = fingerprint[1]
        items = raw_items if _is_object_sequence(raw_items) else ()
        return (kind, tuple(statement_shape(value) for value in items))

    if kind == "dict" and len(fingerprint) == 2:
        raw_items = fingerprint[1]
        return (
            "dict",
            tuple(sorted((statement_shape(key), statement_shape(value)) for key, value in _field_pairs(raw_items))),
        )

    if kind == "enum":
        return ("enum", fingerprint[1])

    return ("other", kind)

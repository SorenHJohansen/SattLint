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

from sattlint.parser_api import FieldRole, field_role

from ..cache.decoding import as_object_dict, as_object_set, as_sequence

#: One span-normalized node of a fingerprint: a primitive leaf, ``None`` for a
#: field a shape could not resolve, or a nested tuple.
type AstFragment = str | int | float | bool | tuple[AstFragment, ...] | None

#: Fields SattLint's own dataclasses (and their test doubles) treat as
#: presentation-only. Parser model dataclasses use the parser's field-role
#: registry instead, so a new parser field cannot silently join the diff.
_SATTLINT_IGNORED_FIELDS = frozenset(
    {
        "trailing_comments",
        "description_comments",
        "span",
        "declaration_span",
    }
)


def _field_is_ignored(owner: type[object], field: Field[object]) -> bool:
    if field.metadata.get("layout"):
        return True
    try:
        return field_role(owner, field.name) is FieldRole.PRESENTATION
    except (AttributeError, TypeError, ValueError):
        return field.name in _SATTLINT_IGNORED_FIELDS


def normalize_ast_value(value: object) -> AstFragment:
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

    if as_sequence(value):
        tag = "tuple" if isinstance(value, tuple) else "list"
        return (tag, tuple(normalize_ast_value(item) for item in value))

    if as_object_set(value):
        # Set iteration order is arbitrary, so sort the normalized members.
        normalized_set = tuple(normalize_ast_value(item) for item in value)
        return ("set", tuple(sorted(normalized_set, key=repr)))

    if as_object_dict(value):
        normalized_items = tuple(
            sorted((normalize_ast_value(key), normalize_ast_value(item)) for key, item in value.items())
        )
        return ("dict", normalized_items)

    if is_dataclass(value) and not isinstance(value, type):
        normalized_fields = tuple(
            sorted(
                (field.name, normalize_ast_value(getattr(value, field.name)))
                for field in fields(value)
                if not _field_is_ignored(type(value), field)
            )
        )
        return ("dc", type(value).__name__, normalized_fields)

    return ("other", type(value).__name__, repr(value))


def _field_pairs(fields_value: AstFragment) -> list[tuple[AstFragment, AstFragment]]:
    """The two-element entries of a normalized field list, ignoring malformed ones."""
    if not as_sequence(fields_value):
        return []
    pairs: list[tuple[AstFragment, AstFragment]] = []
    for entry in fields_value:
        if as_sequence(entry) and len(entry) == 2:
            pairs.append((entry[0], entry[1]))
    return pairs


def _field_value(fields_value: AstFragment, name: str) -> AstFragment:
    for field_name, value in _field_pairs(fields_value):
        if field_name == name:
            return value
    return None


def _primitive_shape(value: AstFragment) -> AstFragment:
    return ("value", type(value).__name__)


def statement_shape(fingerprint: AstFragment) -> AstFragment:
    """Coarse structural shape of a statement fingerprint.

    Leaf expression values are collapsed to their type so that two statements
    with the same skeleton but different literal/expression values share a
    shape. Equal shapes classify a change as expression-level; differing shapes
    classify it as a statement-level change.
    """
    if not isinstance(fingerprint, tuple):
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
            args = raw_args if as_sequence(raw_args) else ()
            return ("call", _field_value(field_items, "name"), len(args))
        if node_kind in {"BoolOp", "NotOp", "Compare", "BinOp", "UnaryOp", "TernaryOp"}:
            return ("expr", node_kind, statement_shape(_field_value(field_items, "op")))
        return ("dc", node_kind, tuple(statement_shape(value) for _, value in _field_pairs(field_items)))

    if kind in {"tuple", "list"} and len(fingerprint) == 2:
        raw_items = fingerprint[1]
        items = raw_items if as_sequence(raw_items) else ()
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

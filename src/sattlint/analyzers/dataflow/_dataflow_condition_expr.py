from __future__ import annotations

from sattlint.parser_api import BinOp, BoolOp, Compare, NotOp, SLExpression, TernaryOp, UnaryOp, VarRef

type ExprNode = SLExpression
type ComparePair = tuple[str, ExprNode]
type TernaryBranch = tuple[ExprNode, ExprNode]
type BinaryOpPart = tuple[str, ExprNode]


def is_var_ref(node: object) -> bool:
    return isinstance(node, VarRef)


def is_bool_op(node: object) -> bool:
    return isinstance(node, BoolOp)


def bool_op_operator(node: object) -> str | None:
    if isinstance(node, BoolOp):
        return node.op
    return None


def bool_op_operands(node: object) -> list[SLExpression]:
    if isinstance(node, BoolOp):
        return list(node.operands)
    return []


def is_not_op(node: object) -> bool:
    return isinstance(node, NotOp)


def not_op_operand(node: object) -> SLExpression | None:
    if isinstance(node, NotOp):
        return node.operand
    return None


def is_compare(node: object) -> bool:
    return isinstance(node, Compare)


def compare_parts(node: object) -> list[ComparePair] | None:
    """Return [(operator, right_expr), ...] in source order for a chained Compare.

    A chain ``a < b < c`` nests as ``Compare(Compare(a, "<", b), "<", c)``, so
    walking ``left`` reaches the outermost link first and the collected pairs
    are reversed to follow the written order.
    """
    parts: list[ComparePair] = []
    current = node
    while isinstance(current, Compare):
        # Only left-nested chains are supported. A right-nested Compare is
        # type-legal but not a chain, so refuse it instead of comparing a
        # value against a boolean.
        if isinstance(current.right, Compare):
            return None
        parts.append((current.op, current.right))
        current = current.left
    parts.reverse()
    return parts or None


def compare_left(node: object) -> SLExpression | None:
    """Return the leftmost operand of a (possibly chained) Compare."""
    if not isinstance(node, Compare):
        return None
    current: SLExpression = node
    while isinstance(current, Compare):
        current = current.left
    return current


def bin_op_parts(node: object) -> list[BinaryOpPart] | None:
    """Return [(operator, right_expr), ...] for a (possibly chained) BinOp."""
    parts: list[BinaryOpPart] = []
    current = node
    while isinstance(current, BinOp):
        parts.append((current.op, current.right))
        current = current.left
    return parts or None


def is_unary_op(node: object) -> bool:
    return isinstance(node, UnaryOp)


def unary_op_operator(node: object) -> str | None:
    if isinstance(node, UnaryOp):
        return node.op
    return None


def unary_op_operand(node: object) -> SLExpression | None:
    if isinstance(node, UnaryOp):
        return node.operand
    return None


def is_ternary(node: object) -> bool:
    return isinstance(node, TernaryOp)


def ternary_parts(node: object) -> tuple[list[TernaryBranch], ExprNode | None] | None:
    if isinstance(node, TernaryOp):
        return list(node.branches), node.else_expr
    return None

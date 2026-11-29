"""AST guard enforcing the parser's identity rule for SattLine names.

SattLine identifiers (units, module types, modules, variables, fields, and the
libraries and directories that hold them) must be compared with the parser's
own CP1252 identity rule, exposed as ``utils.casefolding.identifier_key``.
``casefold_key`` (and ``str.casefold()``) is Unicode folding for prose,
configuration values, and literal text: it merges pairs the language keeps
apart (``Straße`` with ``STRASSE``), so it must not key a parser-owned name.
``.lower()`` is not an identity rule at all and stays reserved for genuinely
non-identifier strings such as file suffixes and mode/config words.

Mechanical enforcement, mirroring ``tests/test_dependency_guard.py``: walks the
AST of every ``src/sattlint`` module and fails via plain ``assert`` when a name
comparison bypasses the identity rule. The receiver classifier is a static
heuristic, so it covers attribute receivers, bare names whose identifier-like
token is part of their spelling, subscripts, ``getattr(obj, "name")``, and
``str(...)``/``or`` wrappers. It deliberately does not attempt dataflow, so a
name that arrives through an opaque call is out of reach.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "sattlint"

# Attribute names that carry SattLine identifiers on AST nodes.
_IDENTIFIER_CARRYING_ATTRS: frozenset[str] = frozenset(
    {
        "name",
        "datatype_text",
        "moduletype_name",
        "moduletype",
        "datatype",
        "stem",
        "field_name",
        "field_path",
        "display_name",
        "target_name",
        "var_name",
        "header_name",
    }
)

# Bare-name receivers of ``.lower()`` that are NOT SattLine identifiers. These are
# documented, non-identifier uses (file extensions, file suffixes, mode/config
# strings) that stay as-is. Any other bare-name receiver is treated as an
# identifier carry, which is the historical, strict rule for ``.lower()``.
_ALLOWED_NON_IDENTIFIER_NAMES: frozenset[str] = frozenset({"extension", "file_suffix", "suffix"})

# Tokens in a bare parameter or variable name that mark it as holding a
# SattLine name. ``casefold_key`` is legitimate on prose, labels, config words,
# and literal values, so bare names are only flagged when their spelling says
# they carry an identifier. ``.lower()`` keeps its stricter rule above.
_IDENTITY_NAME_TOKENS: frozenset[str] = frozenset(
    {
        "name",
        "names",
        "segment",
        "segments",
        "part",
        "parts",
        "field",
        "fields",
        "stem",
        "module",
        "modules",
        "moduletype",
        "moduletypes",
        "library",
        "libraries",
        "datatype",
        "datatypes",
        "typedef",
        "typedefs",
        "variable",
        "variables",
        "var",
        "vars",
        "target",
        "targets",
        "program",
        "programs",
        "symbol",
        "symbols",
        "header",
        "identifier",
        "identifiers",
    }
)


def _lower_call_sites(module: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(module)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "lower"
    ]


def _casefold_call_sites(module: ast.AST) -> list[ast.Call]:
    sites: list[ast.Call] = []
    for node in ast.walk(module):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and node.func.attr == "casefold":
            sites.append(node)
            continue
        func = node.func
        is_casefold_name = isinstance(func, ast.Name) and func.id == "casefold_key"
        is_casefold_attr = isinstance(func, ast.Attribute) and func.attr == "casefold_key"
        if is_casefold_name or is_casefold_attr:
            sites.append(node)
    return sites


def _is_identifier_bearing(expression: ast.expr) -> bool:
    """Whether a static expression most likely holds a parser-owned name."""
    if isinstance(expression, ast.Attribute):
        return expression.attr in _IDENTIFIER_CARRYING_ATTRS
    if isinstance(expression, ast.Subscript):
        return _is_identifier_bearing(expression.value)
    if isinstance(expression, ast.Name):
        return _has_identity_token(expression.id)
    if isinstance(expression, ast.BoolOp):
        return any(_is_identifier_bearing(value) for value in expression.values)
    if isinstance(expression, ast.Call):
        return _is_identifier_bearing_call(expression)
    if isinstance(expression, ast.NamedExpr):
        return _is_identifier_bearing(expression.value)
    return False


def _has_identity_token(name: str) -> bool:
    return any(part in _IDENTITY_NAME_TOKENS for part in name.casefold().split("_"))


def _is_identifier_bearing_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name) and func.id == "getattr":
        return len(call.args) >= 2 and _constant_attribute_name(call.args[1]) in _IDENTIFIER_CARRYING_ATTRS
    if isinstance(func, ast.Name) and func.id == "str" and len(call.args) == 1:
        return _is_identifier_bearing(call.args[0])
    return False


def _constant_attribute_name(expression: ast.expr) -> str | None:
    if isinstance(expression, ast.Constant) and isinstance(expression.value, str):
        return expression.value
    return None


def _lower_violation_for(call: ast.Call) -> str | None:
    if not isinstance(call.func, ast.Attribute):
        return None
    receiver = call.func.value
    if isinstance(receiver, ast.Attribute):
        if receiver.attr in _IDENTIFIER_CARRYING_ATTRS:
            return f"'.{receiver.attr}.lower()' normalizes a SattLine identifier; use identifier_key()"
        return None
    if isinstance(receiver, ast.Name):
        if receiver.id in _ALLOWED_NON_IDENTIFIER_NAMES:
            return None
        return (
            f"'.lower()' on bare name '{receiver.id}' looks like identifier normalization; "
            "use identifier_key() (add to allowlist only if it is a non-identifier)"
        )
    if isinstance(receiver, ast.Call) and _is_identifier_bearing_call(receiver):
        return "'.lower()' on an expression that yields a SattLine identifier; use identifier_key()"
    return None


def _casefold_violation_for(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Attribute) and call.func.attr == "casefold":
        receiver = call.func.value
        source = "'.casefold()'"
    elif call.args:
        receiver = call.args[0]
        source = "casefold_key()"
    else:
        return None
    if not _is_identifier_bearing(receiver):
        return None
    return f"{source} folds a parser-owned SattLine name; use identifier_key()"


def _lower_violations(src_dir: Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(src_dir.rglob("*.py")):
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for call in _lower_call_sites(module):
            violation = _lower_violation_for(call)
            if violation is not None:
                violations.append(f"{path.relative_to(src_dir)}:{call.lineno}: {violation}")
    return violations


def _casefold_violations(src_dir: Path) -> list[str]:
    violations: list[str] = []
    for path in sorted(src_dir.rglob("*.py")):
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for call in _casefold_call_sites(module):
            violation = _casefold_violation_for(call)
            if violation is not None:
                violations.append(f"{path.relative_to(src_dir)}:{call.lineno}: {violation}")
    return violations


def test_no_lower_on_sattline_identifiers() -> None:
    violations = _lower_violations(SRC_DIR)

    assert violations == [], "SattLine identifier normalization must use the language identity rule:\n" + "\n".join(
        violations
    )


def test_no_casefold_on_sattline_identifiers() -> None:
    violations = _casefold_violations(SRC_DIR)

    assert violations == [], (
        "casefold_key() is for prose and literal text, not SattLine identifiers; use identifier_key():\n"
        + "\n".join(violations)
    )


@pytest.mark.parametrize(
    "snippet",
    [
        "casefold_key(record.name)",
        "casefold_key(variable.moduletype_name)",
        "(record.datatype_text or '').casefold()",
        "path.stem.casefold()",
        "casefold_key(module_names[0])",
        'getattr(record, "name").casefold()',
        "str(record.field_name).casefold()",
    ],
)
def test_guard_flags_identifier_receivers(snippet: str) -> None:
    module = ast.parse(snippet)

    calls = _casefold_call_sites(module)

    assert calls, snippet
    assert all(_casefold_violation_for(call) is not None for call in calls), snippet


@pytest.mark.parametrize(
    "snippet",
    [
        'casefold_key("Text")',
        "label.casefold()",
        "message.casefold()",
        "path.suffix.casefold()",
        "casefold_key(normalized)",
        "casefold_key(config_kind)",
    ],
)
def test_guard_allows_prose_and_config_normalization(snippet: str) -> None:
    module = ast.parse(snippet)

    calls = _casefold_call_sites(module)

    assert calls, snippet
    assert all(_casefold_violation_for(call) is None for call in calls), snippet


def test_guard_allows_search_text_folding_and_keeps_identity_names_strict() -> None:
    """A search value folds as text while a name receiver stays an identity.

    Filtering a list of names is a search aid: the needle is user text, so it
    folds with ``casefold_key``. The same fold on a parser-owned name is still
    a violation. The distinction is the receiver's role, not the call itself.
    """
    search_calls = _casefold_call_sites(ast.parse("casefold_key(search_text)"))
    identity_calls = _casefold_call_sites(ast.parse("casefold_key(target_name)"))

    assert search_calls and all(_casefold_violation_for(call) is None for call in search_calls)
    assert identity_calls and all(_casefold_violation_for(call) is not None for call in identity_calls)


@pytest.mark.parametrize(
    "snippet",
    [
        "record.name.lower()",
        'getattr(record, "name").lower()',
        "extension.lower()",
        "file_suffix.lower()",
    ],
)
def test_lower_guard_flags_identifier_receivers_and_allows_suffixes(snippet: str) -> None:
    module = ast.parse(snippet)

    calls = _lower_call_sites(module)

    assert len(calls) == 1, snippet
    allowed = snippet.startswith(("extension.", "file_suffix."))
    assert (_lower_violation_for(calls[0]) is None) is allowed, snippet

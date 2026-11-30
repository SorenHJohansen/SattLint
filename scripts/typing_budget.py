"""Keep the typing escape hatches from growing.

``typing-budget.json`` records, per file, how often the code reaches for
``Any``, ``cast``, ``object`` in a type position, ``# type: ignore``, and a
``# pyright:`` suppression. The
ledger is a snapshot, not a threshold: ``--check`` fails when a count rises and
also when it falls, so a cleanup has to re-record the new number in the same
commit. Files with no escapes have no entry, which makes a new file start at
zero.

Counting is syntax-based, not textual. ``Any`` and ``object`` are counted where
the AST names them, ``cast`` where it is called, and the comment directives
from their comment token. Docstrings, string literals, and runtime uses of
``object`` as a sentinel (``object()``) or as a class-level hook
(``object.__setattr__``) do not count.

Usage::

    python scripts/typing_budget.py --check
    python scripts/typing_budget.py --update

``--root`` scans another tree, which the self-test uses.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import re
import sys
import tokenize
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEDGER_NAME = "typing-budget.json"
SCAN_ROOTS = ("src", "tests", "bench", "scripts")
FIELDS = ("any", "cast", "object", "type_ignore", "pyright")
_TYPE_IGNORE = re.compile(r"#\s*type:\s*ignore\b")
_PYRIGHT = re.compile(r"#\s*pyright:\s*\S")


@dataclass(frozen=True)
class Counts:
    """Escape-hatch counts for one file."""

    any_count: int = 0
    cast_count: int = 0
    object_count: int = 0
    type_ignore_count: int = 0
    pyright_count: int = 0

    def total(self) -> int:
        return self.any_count + self.cast_count + self.object_count + self.type_ignore_count + self.pyright_count

    def as_record(self) -> dict[str, int]:
        return {
            "any": self.any_count,
            "cast": self.cast_count,
            "object": self.object_count,
            "type_ignore": self.type_ignore_count,
            "pyright": self.pyright_count,
        }


def _runtime_object_names(tree: ast.AST) -> set[int]:
    """Ids of ``object`` names that are runtime uses rather than type uses."""
    nodes = list(ast.walk(tree))
    constructor_calls = {
        id(node.func)
        for node in nodes
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "object"
    }
    class_hooks = {
        id(node.value)
        for node in nodes
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "object"
    }
    return constructor_calls | class_hooks


def _count_ast(tree: ast.AST) -> tuple[int, int, int]:
    skipped = _runtime_object_names(tree)
    any_count = 0
    cast_count = 0
    object_count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id == "Any":
                any_count += 1
            elif node.id == "object" and id(node) not in skipped:
                object_count += 1
        elif isinstance(node, ast.Attribute):
            if node.attr == "Any":
                any_count += 1
        elif isinstance(node, ast.Call):
            function = node.func
            if (isinstance(function, ast.Name) and function.id == "cast") or (
                isinstance(function, ast.Attribute) and function.attr == "cast"
            ):
                cast_count += 1
    return any_count, cast_count, object_count


def _count_comment_directives(source: str) -> tuple[int, int]:
    type_ignores = 0
    pyright_suppressions = 0
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT:
            continue
        if _TYPE_IGNORE.search(token.string):
            type_ignores += 1
        if _PYRIGHT.search(token.string):
            pyright_suppressions += 1
    return type_ignores, pyright_suppressions


def count_source(source: str, filename: str) -> Counts:
    """Count the escape hatches in one module's source."""
    tree = ast.parse(source, filename=filename)
    any_count, cast_count, object_count = _count_ast(tree)
    type_ignores, pyright_suppressions = _count_comment_directives(source)
    return Counts(
        any_count=any_count,
        cast_count=cast_count,
        object_count=object_count,
        type_ignore_count=type_ignores,
        pyright_count=pyright_suppressions,
    )


def _modules(root: Path) -> list[Path]:
    found: list[Path] = []
    for name in SCAN_ROOTS:
        base = root / name
        if not base.is_dir():
            continue
        found.extend(path for path in base.rglob("*.py") if "__pycache__" not in path.parts)
    return sorted(found)


def scan(root: Path) -> dict[str, Counts]:
    """Scan every module under the configured roots, keeping non-empty entries."""
    counts: dict[str, Counts] = {}
    for path in _modules(root):
        source = path.read_text(encoding="utf-8")
        module_counts = count_source(source, str(path))
        if module_counts.total() > 0:
            counts[path.relative_to(root).as_posix()] = module_counts
    return counts


def _read_ledger(path: Path) -> dict[str, dict[str, int]]:
    if not path.is_file():
        return {}
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise SystemExit(f"{path} must hold a JSON object keyed by file")
    ledger: dict[str, dict[str, int]] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            raise SystemExit(f"{path} has a malformed entry for {key!r}")
        record: dict[str, int] = {}
        for field, number in value.items():
            if field not in FIELDS or not isinstance(number, int):
                raise SystemExit(f"{path} has a malformed field {field!r} for {key!r}")
            record[field] = number
        ledger[key] = record
    return ledger


def _write_ledger(path: Path, counts: dict[str, Counts]) -> None:
    payload = {name: counts[name].as_record() for name in sorted(counts)}
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _problems(actual: dict[str, Counts], ledger: dict[str, dict[str, int]]) -> list[str]:
    problems: list[str] = []
    for name in sorted(set(actual) | set(ledger)):
        counts = actual.get(name)
        recorded = ledger.get(name)
        if counts is None:
            problems.append(f"{name}: ledger entry has no file (stale ledger, run --update)")
            continue
        record = counts.as_record()
        if recorded is None:
            fields = ", ".join(f"{field} {record[field]}" for field in FIELDS if record[field])
            problems.append(f"{name}: not in the ledger ({fields})")
            continue
        for field in FIELDS:
            before = recorded.get(field, 0)
            after = record[field]
            if after > before:
                problems.append(f"{name}: {field} {before} -> {after}")
            elif after < before:
                problems.append(f"{name}: {field} {before} -> {after} (stale ledger, run --update)")
    return problems


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="fail when the tree and the ledger disagree")
    action.add_argument("--update", action="store_true", help="rewrite the ledger from the tree")
    parser.add_argument("--root", type=Path, default=ROOT, help="tree to scan (default: the repository root)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    root: Path = args.root
    ledger_path = root / LEDGER_NAME
    actual = scan(root)
    if args.update:
        _write_ledger(ledger_path, actual)
        total = sum(counts.total() for counts in actual.values())
        print(f"Wrote {ledger_path.name}: {len(actual)} file(s), {total} escape hatch(es)")
        return 0
    problems = _problems(actual, _read_ledger(ledger_path))
    if not problems:
        print(f"Typing budget holds: {len(actual)} file(s) match {ledger_path.name}")
        return 0
    for problem in problems:
        print(problem)
    print(f"{len(problems)} typing budget problem(s); run --update only after the counts are intended", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

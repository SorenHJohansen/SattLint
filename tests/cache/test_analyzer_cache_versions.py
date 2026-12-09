# pyright: reportPrivateUsage=false
"""The report cache version must change when an analyzer's code changes.

A cached report is keyed by the analyzer's version marker, so a behavior change
without a marker bump silently replays the old findings for the whole team.
That has gone wrong repeatedly, so this test pins a fingerprint of each
analyzer's implementation: edit the code and it fails until the marker is
bumped and the pin updated.

The fingerprint covers the modules the analyzer imports inside
``sattlint.analyzers``. Wiring that only names, lists, or describes analyzers is
excluded, so a documentation change does not force a version bump. Changes
outside the analyzer layer (resolution, reporting, models) are not covered here;
the existing report-layout fingerprint test guards the issue shapes.
"""

from __future__ import annotations

import ast
import hashlib
from importlib import import_module
from pathlib import Path

from sattlint.analyzers._registry_spec_templates import default_spec_templates

_ANALYZERS_ROOT = Path(__file__).resolve().parents[2] / "src" / "sattlint" / "analyzers"

#: Modules that only wire analyzers together or describe their findings.
#: Rewriting a description, adding a template entry, or relabelling a finding
#: kind does not change what an analyzer reports, so none of them invalidates a
#: cached report.
_WIRING_FILES = frozenset(
    {
        "_registry_dispatch.py",
        "_registry_spec_templates.py",
        "_registry_specs.py",
        "_registry_delivery.py",
        "catalog.py",
        "dispatch.py",
        "plugin.py",
    }
)


def _is_wiring(path: Path) -> bool:
    relative = path.relative_to(_ANALYZERS_ROOT).as_posix()
    return relative.startswith("registry/") or relative in _WIRING_FILES


#: Fingerprint pins: ``analyzer key -> (version marker, implementation digest)``.
#:
#: The version marker lives in the analyzer's own spec template. Bump it in the
#: same change that edits the analyzer, then replace the digest here with the
#: one the failure message reports.
PINS: dict[str, tuple[str, str]] = {
    "alarm-integrity": (
        "2026-12-09-magic-dedup",
        "5f096d942b6ee5a1ba8b6a7f7babbbe8798008e1dbd640743d22930679622f7c",
    ),
    "comment-code": (
        "2026-12-09-magic-dedup",
        "43691216024167354b19e4b3578c50a939f6a08e1fa9ef3ee6d2f2c1815032a7",
    ),
    "cyclomatic-complexity": (
        "2026-12-09-magic-dedup",
        "0cb9e5b2d62c30088c352c6e9adab6dfd2962d5f06b7d00304cb857ecee17a21",
    ),
    "dataflow": (
        "2026-12-09-magic-dedup",
        "e4e9c0478ef294162d534f7c4fde44ec53ec3202335c6f4c90d6194393c7de1e",
    ),
    "datatype-fields": (
        "2026-12-09-magic-dedup",
        "564b7bc9a50f7849b0ec6f26fc80392378a83eabe6d2bb75bf81fac2df69ccc2",
    ),
    "icf": (
        "2026-12-09-magic-dedup",
        "8d71652ef7a66f513bb89af839712ed4098a7a0d3ddbc9d6a7b0df2cb34294f8",
    ),
    "library-contracts": (
        "2026-12-09-magic-dedup",
        "6b6cc72d0e1f703f613b0ab0521bef5675819aa143bd07aae322ca6c2798f3ec",
    ),
    "module-layout": (
        "2026-12-09-magic-dedup",
        "18fd7cf5b4bcc7d07f60b385399255e4f254307dc848d7c49d9b1c174795201b",
    ),
    "moduletype-usage": (
        "2026-12-09-magic-dedup",
        "9dbd0666a728ab1d2dec8edf1476a12e74886ca3f4af0bf7d5f9bdf55de2024d",
    ),
    "picture-display-paths": (
        "2026-12-09-magic-dedup",
        "b7e9168bf4450ff65d9e1d0432af3f80535094d4f81f03a1d931a833768d1fa2",
    ),
    "same-cycle": (
        "2026-12-09-magic-dedup",
        "698b491057f3ae65c929cc664bf8634e16484b1e5ceef2ce0003b0dc41fdf069",
    ),
    "sfc": (
        "2026-12-09-magic-dedup",
        "8cd5329bf5609685ddcb5ab26f2337de48c0bcbf8419bde4bcce77d99b93db27",
    ),
    "string-capacity": (
        "2026-12-09-magic-dedup",
        "7d8fd0972c5610d421f18ed84403a04678d8796807437ce3c08cfe7bc436e5c7",
    ),
    "string-style": (
        "2026-12-09-magic-dedup",
        "7d8fd0972c5610d421f18ed84403a04678d8796807437ce3c08cfe7bc436e5c7",
    ),
    "variables": (
        "2026-12-09-magic-dedup",
        "03eacdb5c5ab71871f5f78b5f13b53f3ff4f495b2c8371439e871c8f37bca5f5",
    ),
}


def _analyzer_module_names() -> dict[str, str]:
    """Map each selectable analyzer key to the module that implements it."""
    return {template.key: template.module for template in default_spec_templates()}


def _analyzer_versions() -> dict[str, str]:
    """Map each selectable analyzer key to its declared report cache version."""
    return {template.key: template.version for template in default_spec_templates()}


def _module_path(module_name: str) -> Path | None:
    try:
        module = import_module(module_name)
    except ImportError:
        return None
    origin = getattr(module, "__file__", None)
    if origin is None:
        return None
    path = Path(origin).resolve()
    return path if path.is_relative_to(_ANALYZERS_ROOT) else None


def _imported_modules(path: Path) -> set[Path]:
    """The analyzer-layer modules *path* imports, from its own package outward."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return set()
    package = path.parent
    found: set[Path] = set()
    for node in ast.walk(tree):
        targets: list[str] = []
        if isinstance(node, ast.ImportFrom):
            base = _resolve_relative(package, node.level, node.module)
            if base is None:
                continue
            targets.append(base)
            for alias in node.names:
                targets.append(f"{base}.{alias.name}")
        elif isinstance(node, ast.Import):
            targets.extend(alias.name for alias in node.names)
        for target in targets:
            resolved = _module_file(target)
            if resolved is not None:
                found.add(resolved)
    return found


def _resolve_relative(package: Path, level: int, module: str | None) -> str | None:
    if level == 0:
        return module
    anchor = package
    for _ in range(level - 1):
        anchor = anchor.parent
    relative = anchor.relative_to(_ANALYZERS_ROOT.parent).as_posix().replace("/", ".")
    return relative if module is None else f"{relative}.{module}"


def _module_file(dotted: str) -> Path | None:
    relative = Path(*dotted.split("."))
    root = _ANALYZERS_ROOT.parent
    candidates = (root / relative.with_suffix(".py"), root / relative / "__init__.py")
    for candidate in candidates:
        if candidate.is_file() and candidate.is_relative_to(_ANALYZERS_ROOT):
            return candidate.resolve()
    return None


def implementation_digest(module_name: str) -> str | None:
    """Hash of every analyzer module the implementation reaches."""
    start = _module_path(module_name)
    if start is None:
        return None
    pending = [start]
    seen: set[Path] = set()
    while pending:
        path = pending.pop()
        if path in seen or _is_wiring(path):
            continue
        seen.add(path)
        pending.extend(_imported_modules(path) - seen)
    digest = hashlib.sha256()
    for path in sorted(seen):
        digest.update(path.relative_to(_ANALYZERS_ROOT).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def test_every_analyzer_has_a_report_cache_version_and_a_pin() -> None:
    modules = _analyzer_module_names()
    versions = _analyzer_versions()

    assert set(modules) == set(versions), (
        "Every selectable analyzer needs a report cache version in its spec template and a pin here."
    )
    assert all(versions.values()), "Every analyzer's spec template must declare a report cache version."
    assert set(PINS) == set(modules), "Every analyzer needs a fingerprint pin; run this test to see the digest."


def test_an_analyzer_change_requires_a_report_cache_version_bump() -> None:
    changed: list[str] = []
    versions = _analyzer_versions()
    for key, module_name in sorted(_analyzer_module_names().items()):
        pinned = PINS.get(key)
        version = versions.get(key)
        digest = implementation_digest(module_name)
        if pinned is None or digest is None:
            changed.append(f"{key}: no pin or module")
            continue
        if (version, digest) != pinned:
            changed.append(f'{key}: ({version!r}, "{digest}")')

    assert not changed, (
        "An analyzer's implementation changed without a report cache version bump. "
        "Bump its marker in src/sattlint/analyzers/_registry_spec_templates.py, then pin:\n  " + "\n  ".join(changed)
    )

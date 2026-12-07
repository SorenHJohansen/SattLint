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

from sattlint import cache as cache_module
from sattlint.analyzers._registry_spec_templates import default_spec_templates

_ANALYZERS_ROOT = Path(__file__).resolve().parents[2] / "src" / "sattlint" / "analyzers"

#: Modules that only wire analyzers together. Rewriting a description or adding
#: a template entry does not change what an analyzer reports.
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
#: The version marker lives in ``sattlint/cache/__init__.py``. Bump it in the
#: same change that edits the analyzer, then replace the digest here with the
#: one the failure message reports.
PINS: dict[str, tuple[str, str]] = {
    "alarm-integrity": (
        "2026-12-02-object-narrowing",
        "354a31200b41683755d0aecf72b6765747ce414bc7cb8e6f98a581c8c807c3f9",
    ),
    "comment-code": (
        "2026-12-02-object-narrowing",
        "7a1b09ec6a6c90fa72adbfbeb9eda5722f9b72ce0ec2dd613417ca3c0aa0b1b7",
    ),
    "cyclomatic-complexity": (
        "2026-12-02-object-narrowing",
        "a3b1242b4f6ed6753c93e530af2b9d0f4547c75716e54c481effb7d206433e8d",
    ),
    "dataflow": (
        "2026-12-02-object-narrowing",
        "3bde6f3009f79531f71f54913642f4e8dafc892d10ec9d03d948ad9df104738d",
    ),
    "datatype-fields": (
        "2026-12-02-object-narrowing",
        "aca4cc46ea2bd5ad355ac5b9d5e2ae50117986720dbd15096abda0c9a2aecd1e",
    ),
    "icf": (
        "2026-12-02-object-narrowing",
        "45a0980c61adef535390e0f42c5e70ab144c8e3c24f69850af4fb4210dad433c",
    ),
    "library-contracts": (
        "2026-12-02-object-narrowing",
        "4aebf7f8143901e42cede369d4c301e2a5b7d2271035635757fefbc0a14b6883",
    ),
    "module-layout": (
        "2026-12-02-object-narrowing",
        "b0171ee1050ee911c5e6d8cd6d96d0cf4eb854c6bbaa68be68642d4efc8a9523",
    ),
    "moduletype-usage": (
        "2026-12-02-object-narrowing",
        "6a1d47319d894cb6f5afd3b505e3306b14259df6265b1fb52285521118582871",
    ),
    "picture-display-paths": (
        "2026-12-07-private-runtime-tree",
        "98bee06441c883cb0583f033adef9e28e3374152fa07b8a72b5203dd0f650b49",
    ),
    "same-cycle": (
        "2026-12-02-sfc-compare-guards",
        "d5dc1778abd343a9a86e17389c1df748f6b2cd7fc1c519fcf7cefce6cf785859",
    ),
    "sfc": (
        "2026-12-02-sfc-compare-guards",
        "b634666c567ca65948c78811f7ebebe658d85f97264dce17023eadec170ae312",
    ),
    "string-capacity": (
        "2026-12-02-object-narrowing",
        "7a2a16e54aea45d81f3c6770625cf73eadc575c48c9fd2d75173cb3ebd5d7e4a",
    ),
    "string-style": (
        "2026-12-02-object-narrowing",
        "7a2a16e54aea45d81f3c6770625cf73eadc575c48c9fd2d75173cb3ebd5d7e4a",
    ),
    "variables": (
        "2026-12-02-object-narrowing",
        "b0b0df3a44106af8c373775b038609a0f1df6ff27b872541da4a3a027281eae8",
    ),
}


def _analyzer_module_names() -> dict[str, str]:
    """Map each selectable analyzer key to the module that implements it."""
    return {template.key: template.module for template in default_spec_templates()}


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
    versions = cache_module._ANALYSIS_REPORT_ANALYZER_VERSIONS

    assert set(modules) == set(versions), (
        "Every selectable analyzer needs a report cache version in sattlint/cache/__init__.py and a pin here."
    )
    assert set(PINS) == set(modules), "Every analyzer needs a fingerprint pin; run this test to see the digest."


def test_an_analyzer_change_requires_a_report_cache_version_bump() -> None:
    changed: list[str] = []
    for key, module_name in sorted(_analyzer_module_names().items()):
        pinned = PINS.get(key)
        version = cache_module._ANALYSIS_REPORT_ANALYZER_VERSIONS.get(key)
        digest = implementation_digest(module_name)
        if pinned is None or digest is None:
            changed.append(f"{key}: no pin or module")
            continue
        if (version, digest) != pinned:
            changed.append(f'{key}: ({version!r}, "{digest}")')

    assert not changed, (
        "An analyzer's implementation changed without a report cache version bump. "
        "Bump its marker in src/sattlint/cache/__init__.py, then pin:\n  " + "\n  ".join(changed)
    )

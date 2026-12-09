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
        "2026-12-09-findings-package",
        "7dea117476f3ef781cf8c827ccaf0861e38fef11543b2dd39bee395be2aa8127",
    ),
    "comment-code": (
        "2026-12-09-findings-package",
        "b684803aba80ec9791ebb1ed75d4f45900d19310eba88e8f1a28fde035d6c465",
    ),
    "cyclomatic-complexity": (
        "2026-12-09-findings-package",
        "345996252ff22ee5eebe356f051a94cd265f876a97e1eff0b238174ce5437c87",
    ),
    "dataflow": (
        "2026-12-09-findings-package",
        "c8539c52ef748b5b6c31a11aa5be4fbb9b617005e45544e4ef3cb2f26d8a48e3",
    ),
    "datatype-fields": (
        "2026-12-09-findings-package",
        "4469b0900af5d16fb1b6a51c6b661e44b8d65e58873b02409a94f4f264486788",
    ),
    "icf": (
        "2026-12-09-findings-package",
        "bdf12bda520d0201b1fc601a798c7775c111442ce807fd12e7d7ecb6386ec8f0",
    ),
    "library-contracts": (
        "2026-12-09-findings-package",
        "0715e698f0b7bdbe20f7da539c2689e0441bc11058979d69db68061682bed5f4",
    ),
    "module-layout": (
        "2026-12-09-findings-package",
        "7a92e0f9509d0f763216ced64cb8d416ce32a5a98398dd38b6cb3b7e9a01731b",
    ),
    "moduletype-usage": (
        "2026-12-09-findings-package",
        "c979332f98582167cb137549cf92ecf8ffe912d2b5c230974757cc39321ab8ff",
    ),
    "picture-display-paths": (
        "2026-12-09-findings-package",
        "3be2a3b0527dd17dd5d27420f110cad12e36002c0e49aa1611157f4a532e289f",
    ),
    "same-cycle": (
        "2026-12-09-findings-package",
        "aa349ba9e68351250f58a1b08088791056ca550f165c07c4bcea302962b642d6",
    ),
    "sfc": (
        "2026-12-09-findings-package",
        "3ffdd9c538baa65700aafc010c195c223bf7761eaf688ee17f5ae879432823b5",
    ),
    "string-capacity": (
        "2026-12-09-findings-package",
        "eb51c097335f40dfdc3772aa92ba2c1f1855e91849f82568a233869ed4ff710d",
    ),
    "string-style": (
        "2026-12-09-findings-package",
        "eb51c097335f40dfdc3772aa92ba2c1f1855e91849f82568a233869ed4ff710d",
    ),
    "variables": (
        "2026-12-09-findings-package",
        "892b8341f0cdbd0161f4fbfa1016f18721de1fc22e33d542c9e4ff11a10acad7",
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

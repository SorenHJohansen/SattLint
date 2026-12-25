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
        "2026-12-24-analyzer-optimizations-2",
        "ead4a2a7404cfa7cc51b3696cbaee14c19ea467ff98c174fde92839fd9aa0dfe",
    ),
    "comment-code": (
        "2026-12-24-analyzer-optimizations-2",
        "72dcfcb3e58258c9155784f828913b41164ae1621b73507f5b1a8adeb60bd151",
    ),
    "cyclomatic-complexity": (
        "2026-12-24-analyzer-optimizations-2",
        "61132392830709b1f60116be5c9a54b37052c9136d4123ad14c50553c55cdd85",
    ),
    "dataflow": (
        "2026-12-24-analyzer-optimizations-2",
        "19293c755d1e5fbbd5bb94dbf39930bc5e454c405cd87e1627663c3e17347569",
    ),
    "datatype-fields": (
        "2026-12-25-analyzer-traversal-caching",
        "20c7c40b7c0e751bdeac6eb3a63efa630c6b332c8c3c47cb52d67fed8866beb5",
    ),
    "icf": (
        "2026-12-24-analyzer-optimizations-2",
        "43ca1769a3670328c57302800e6b5359ce642fc552963aa1df8608ff47ed38bb",
    ),
    "library-contracts": (
        "2026-12-24-analyzer-optimizations-2",
        "6c258e211f907673ec0b941e6d72c9477f95df9ad5f33e051467477fc4ac0e99",
    ),
    "module-layout": (
        "2026-12-24-analyzer-optimizations-2",
        "8673768756f4526976976a7d4a126f10c36c4f422b50d2c272c6923ee6912a1f",
    ),
    "moduletype-usage": (
        "2026-12-24-analyzer-optimizations-2",
        "3538d526c0c8997ff4d3a939b72ba7fa80be2e743db846401efb72c9b01e8cae",
    ),
    "picture-display-paths": (
        "2026-12-24-analyzer-optimizations-2",
        "e3fac686b56e525fc26306571c4bc36dcfaed4014d30e544f4a3d141452cb23c",
    ),
    "same-cycle": (
        "2026-12-24-analyzer-optimizations-2",
        "7b0ff6c35ffadd85d3f31c5fcd5b3d175b2e056094b07121b0db842a48125bc8",
    ),
    "sfc": (
        "2026-12-24-analyzer-optimizations-2",
        "c14f7396d90b06338c301cf5ad5f110dba327c4ea3375e1464a822f81004d5b5",
    ),
    "string-capacity": (
        "2026-12-24-analyzer-optimizations-2",
        "bb3298ef16f96fff4541841197858d75cd6d3bf95876dbd6017338d10b58ec57",
    ),
    "string-style": (
        "2026-12-24-analyzer-optimizations-2",
        "bb3298ef16f96fff4541841197858d75cd6d3bf95876dbd6017338d10b58ec57",
    ),
    "variables": (
        "2026-12-25-analyzer-traversal-caching",
        "ae676815b22325624c4c9009fbe3b5d95f6e8530157353b85def9a6e9125c2ac",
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

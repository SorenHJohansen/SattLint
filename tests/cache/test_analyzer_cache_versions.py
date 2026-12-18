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
        "2026-12-18-performance",
        "97809ef37c9d703613086cfffd44e98f09a48ca4f1fee143c228e17f546e0ac5",
    ),
    "comment-code": (
        "2026-12-18-performance",
        "4a9b8de2c4c039916b37c9d34daf4234d589fb1c2e53e5ecc9699be7cd1da5bc",
    ),
    "cyclomatic-complexity": (
        "2026-12-18-performance",
        "9058de761eee5c62916d60a488e80fe277e947c0def18788cca666f51738ff88",
    ),
    "dataflow": (
        "2026-12-18-performance",
        "6de0c4c7017357c71bff142de07afc47798dbb34a0a60afda52bdf3f36dcd20c",
    ),
    "datatype-fields": (
        "2026-12-18-performance",
        "8a9549c5bc2709b612ead623d74887fe6ee284bbf96fb197d7d388872eeddce6",
    ),
    "icf": (
        "2026-12-18-performance",
        "55e3a468f7a12c4ee33b2a2459755c8e8a4a68fca2931b50bff70854b165f77b",
    ),
    "library-contracts": (
        "2026-12-18-performance",
        "691258814d28281db505b07d359c87b08fd379e0de02242915cbf37b5b28f24e",
    ),
    "module-layout": (
        "2026-12-18-performance",
        "6897da434ff946a765de62f53282b6e9bbc63459608e59406b018f7452bcad52",
    ),
    "moduletype-usage": (
        "2026-12-18-performance",
        "72f7e80ad94d28428fa0f477d25f2baf7fc71251f041c411d274bfe08d232a82",
    ),
    "picture-display-paths": (
        "2026-12-18-performance",
        "4576afcb32233f63b2d4f6d9a503d24091b9f00a44cc45b81d75d71342357df7",
    ),
    "same-cycle": (
        "2026-12-18-performance",
        "7e8a80380a5e678e06e57776c6f07c3c48b213fc4424510a21aa058e4f928168",
    ),
    "sfc": (
        "2026-12-18-performance",
        "29d07434db2844791b36695bb915a307dac48508ff32e40a0e58d855d6279275",
    ),
    "string-capacity": (
        "2026-12-18-performance",
        "78880435a8fe6c915d5b579662c0598baafa105fa52c5e6aa8eb34c47fec2ad2",
    ),
    "string-style": (
        "2026-12-18-performance",
        "78880435a8fe6c915d5b579662c0598baafa105fa52c5e6aa8eb34c47fec2ad2",
    ),
    "variables": (
        "2026-12-18-performance",
        "ed6aa81b527ded5a855c6717f478df08625d40bbd373a324b9c1b9865d3bcc49",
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

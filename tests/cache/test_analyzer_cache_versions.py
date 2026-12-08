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
        "framework/finding_kinds.py",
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
        "2026-12-08-retire-implicit-latch",
        "4e8171b7c4cf0e15a6362a51c1f1d5de4bb996c56681fbe16ccd474c9326f4f8",
    ),
    "comment-code": (
        "2026-12-08-retire-implicit-latch",
        "949b7c9f4a93517c78e8908a6f4b41527bc82f6314ac45aa471340473bd3d10b",
    ),
    "cyclomatic-complexity": (
        "2026-12-08-retire-implicit-latch",
        "86bc9b584fef363212ff9eba51a73801766d9e9e54510a1fa626a3712cea4f11",
    ),
    "dataflow": (
        "2026-12-08-retire-implicit-latch",
        "f388a5c9a540cbade784c49bbd07993ee94354885c0da9207a6afc5a52079660",
    ),
    "datatype-fields": (
        "2026-12-08-retire-implicit-latch",
        "0ab8f4425d52eaff4c4f35f898a76bfeacc5fd2c548abf00bf97b172c0581770",
    ),
    "icf": (
        "2026-12-08-retire-implicit-latch",
        "057d810130a4605089bd0a2fce0abd07fd48ec7c045ee2cafb467216e53f96e8",
    ),
    "library-contracts": (
        "2026-12-08-retire-implicit-latch",
        "e7beffa3d31124114c9cb5dae4e65080f54beebd942abc75dd124c31417e3c26",
    ),
    "module-layout": (
        "2026-12-08-retire-implicit-latch",
        "6d5a8a8ce90a0425a14307c5806764f1b1766741bca3e3a634f981ec76e03fa1",
    ),
    "moduletype-usage": (
        "2026-12-08-retire-implicit-latch",
        "6afc7ed4dd3d32e1d2674ce2eaaf7b11af3e726165a064cd5e46a249a2e414c3",
    ),
    "picture-display-paths": (
        "2026-12-08-retire-implicit-latch",
        "1a7e86f65e90be0554c1a283a35a5b0f3003fc0a8024ce9282b378b3faf64dbc",
    ),
    "same-cycle": (
        "2026-12-08-retire-implicit-latch",
        "207606ad1a1681f9f6a187cbd4a6346e6f91f317eb46840d7d7de38e8ebcd638",
    ),
    "sfc": (
        "2026-12-08-retire-implicit-latch",
        "f5a11bd3d67aea1cdb7b6ddcaf84e9e2e8fb971fec10e7cefa22238083debc23",
    ),
    "string-capacity": (
        "2026-12-08-retire-implicit-latch",
        "a5e76c679732c966f40bdefd9e20acb63b23e8580849d834fd1eed3d73fdb2a4",
    ),
    "string-style": (
        "2026-12-08-retire-implicit-latch",
        "a5e76c679732c966f40bdefd9e20acb63b23e8580849d834fd1eed3d73fdb2a4",
    ),
    "variables": (
        "2026-12-08-retire-implicit-latch",
        "bbb2fbf4b9e69efef57d16e0054676cc8af2c590d19cd71b34508e556ef8aec2",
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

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
        "2026-12-25-contract-scope-lookup-1",
        "0e6e6e30fc54bf2b0fe6d576b30d2b4101308397865ab51923ee684702184f37",
    ),
    "comment-code": (
        "2026-12-25-analyzer-metadata-1",
        "e34b5782720a9a5bad4cbc56243423a626116949f28751065fbd577efb51c1b7",
    ),
    "cyclomatic-complexity": (
        "2026-12-25-analyzer-metadata-1",
        "d6dcad2439a30d14bd673d07c31fbb232959ce8902344a67384255a63a3e1385",
    ),
    "dataflow": (
        "2026-12-25-analyzer-metadata-1",
        "7345d3ed84f331e8a54f4d87ec3317e89d80bbca91b9677d0c06e34d1a7adaa2",
    ),
    "datatype-fields": (
        "2026-12-25-analyzer-metadata-1",
        "f10c9a790dfc4afb136ac808b6d22a69ec360545153c63bb3cdf32f348884651",
    ),
    "icf": (
        "2026-12-25-analyzer-metadata-1",
        "a61ebca93bed2e482499aeadbf89369eb89f98558b8a390119281cd34139bb00",
    ),
    "library-contracts": (
        "2026-12-25-contract-scope-lookup-1",
        "f28ba7db886fbfc619c77581a09b01fb1243918d5cd665e05d946d96d8c75e9e",
    ),
    "module-layout": (
        "2026-12-25-analyzer-metadata-1",
        "ceed6241a2e98f92a620283d269f14dc891270c8926b12c17189a3d1b7ceb892",
    ),
    "moduletype-usage": (
        "2026-12-25-analyzer-metadata-1",
        "49ae20bc64c5570cb7d8e3397b2a4f1a89a0f0bb7c91d8a63df30181a09ea199",
    ),
    "picture-display-paths": (
        "2026-12-25-analyzer-metadata-1",
        "c5ee2b636bdb84aab5ac6e1a89a03ce45091dd0275c18318727c180d53b99ee8",
    ),
    "same-cycle": (
        "2026-12-25-analyzer-metadata-1",
        "68e322e6d6a1948e8950e9de8bace1d333296851b47b97743a23aaed0a65e2a2",
    ),
    "sfc": (
        "2026-12-25-analyzer-metadata-1",
        "e1cd8cd84e8bcd5a8db4349311ec5f3dfcfb1871fcc35f7cbfadbd50915355a8",
    ),
    "string-capacity": (
        "2026-12-25-analyzer-metadata-1",
        "88f6c5d835f72460c232cc455287bb491281942add9b4c111021aacf94c2b0fa",
    ),
    "string-style": (
        "2026-12-25-analyzer-metadata-1",
        "88f6c5d835f72460c232cc455287bb491281942add9b4c111021aacf94c2b0fa",
    ),
    "variables": (
        "2026-12-25-analyzer-metadata-1",
        "4cc6409ca38c4e9d475795f2d07b11e302e0da8fe0ea9e8a2ba8c7bfb4354c65",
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

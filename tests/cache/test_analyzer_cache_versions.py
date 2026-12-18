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
        "2026-12-18-plugins-1",
        "c34e8cab87c393951cd5d6087b559ae9a2a9c742fcc478d26ba371a924c0c201",
    ),
    "comment-code": (
        "2026-12-18-plugins-1",
        "df11a056bbff96979b3e6e76647631960552238ff8c985a7dc71676fe603f78a",
    ),
    "cyclomatic-complexity": (
        "2026-12-18-plugins-1",
        "08e12146554e8e95c2520055a758cf64a188a85723c82df5b0d5c393634ca668",
    ),
    "dataflow": (
        "2026-12-18-plugins-1",
        "d749e8df3df7580223ed07731fe623a081e0fe3486581e3cbdac8985a17f6efa",
    ),
    "datatype-fields": (
        "2026-12-18-plugins-1",
        "1cdf70bfe4ccfbe24444c796d859afb5f8b7fd2edca142b5992ce0205ab2a51f",
    ),
    "icf": (
        "2026-12-18-plugins-1",
        "c074b3094332adcba52a8cf2dbd77a57671253b678ce2efc7dbf148c433daa97",
    ),
    "library-contracts": (
        "2026-12-18-plugins-1",
        "1d4d5620872e9fc2c5698fcee10e0c575129d384a766b3dde243e3b103566d87",
    ),
    "module-layout": (
        "2026-12-18-plugins-1",
        "7bb677ec6d694076cfa18cf65620d077d79ac42604409281b1dbf568d6f0f067",
    ),
    "moduletype-usage": (
        "2026-12-18-plugins-1",
        "fa81644b0217d7f010473095acc6d09d592401e466af62363853d33ff782a740",
    ),
    "picture-display-paths": (
        "2026-12-18-plugins-1",
        "e58a299d771643419f6a38fdf61e866512618c141632c1de2bbbe556e1be612a",
    ),
    "same-cycle": (
        "2026-12-18-plugins-1",
        "7da1594f3fe6ea51f43999543d1a93f6ab12fccb2522dd148a8b31097d820ae7",
    ),
    "sfc": (
        "2026-12-18-plugins-1",
        "b9c79f8bd5b19bed2a83cd183907e0451ba56862e706a3057d8d0162f16f78e1",
    ),
    "string-capacity": (
        "2026-12-18-plugins-1",
        "4ba425f0fcffdaa5aa2c2c88981bdb3fa80d8bf620ae1ddce20f30a8310c1424",
    ),
    "string-style": (
        "2026-12-18-plugins-1",
        "4ba425f0fcffdaa5aa2c2c88981bdb3fa80d8bf620ae1ddce20f30a8310c1424",
    ),
    "variables": (
        "2026-12-18-plugins-1",
        "64252c7e4051270e45e4c6761942c6fd63dea0df49c776e9be5ebbdccb43345a",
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

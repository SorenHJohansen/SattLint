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
from sattlint.analyzers import registry as registry_module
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
        "2026-11-29-identity",
        "754a1b158fd519da7a1adce04d96523f46c7a3eb72eef558a8d2e6ea43ddb022",
    ),
    "comment-code": (
        "2026-11-29-identity",
        "cc48cdeb03ebbeccd1aa02f54ccd0b0e3a5fe984a5fa72a6b7fbd7961b6e39ec",
    ),
    "cyclomatic-complexity": (
        "2026-11-29-identity",
        "ea50ae32d637e5f05632193dab10e86e1909f54f56eb97cc73cb7e432f0b57ea",
    ),
    "dataflow": (
        "2026-11-29-identity",
        "2a7d198914176dcd0ff1c7196041dc5c0d7f8441dcdc3209cad7d081481310c6",
    ),
    "datatype-fields": (
        "2026-11-29-identity",
        "ce1c1475d84eafb2e2988d0bd4bd2506543e8757172a8a2ac2f69e3d8022c5da",
    ),
    "icf": (
        "2026-11-29-identity",
        "de16382d4390bb19286b0a3f92f110cf492ed551b342a44819225fb88b6b27a2",
    ),
    "library-contracts": (
        "2026-11-29-identity",
        "f9f9592730c490d3e2598aa69cfcfb66b9f1153d01888bb4a1bd7911a4776b39",
    ),
    "module-layout": (
        "2026-11-29-identity",
        "b32bab1248d0169db3f4167ad67b2ebbf1d48c05e8ec4fc06715688fee5de204",
    ),
    "moduletype-usage": (
        "2026-11-29-identity",
        "6824776bfde04ec2ba550f63783aaf775548c5e35ce5a862a59f4e79106dffaf",
    ),
    "picture-display-paths": (
        "2026-11-25-stable-string-pass",
        "098f64db66b810fce9dede5e7205a2f8c14837ea5cef1c8ec6810c8b381e21bc",
    ),
    "same-cycle": (
        "2026-11-29-identity",
        "400727f0dd63acbd5b3aa8a24f8d5381f794db7da8d80a307947bc393e357e75",
    ),
    "sfc": (
        "2026-11-29-identity",
        "f1788eb292e45cc31f4b769fe9903429104b990a5d7a343378e5a11e7ef82535",
    ),
    "string-capacity": (
        "2026-11-29-identity",
        "ab9b14329cb7d1940e32ed66361cbcba81d6096b33df145479ad4c14616cce3f",
    ),
    "string-style": (
        "2026-11-29-identity",
        "ab9b14329cb7d1940e32ed66361cbcba81d6096b33df145479ad4c14616cce3f",
    ),
    "variables": (
        "2026-11-29-latch-frontier",
        "105f1b37d8a1928a258d2f6e66b4f3fe1f6c2925576800e198e32d70b13e91a9",
    ),
}


def _analyzer_module_names() -> dict[str, str]:
    """Map each selectable analyzer key to the module that implements it."""
    lazy_exports = vars(registry_module)["_LAZY_ANALYZER_EXPORTS"]
    modules: dict[str, str] = {}
    for template in default_spec_templates():
        entry = lazy_exports.get(template.analyzer_attr)
        if entry is None:
            continue
        modules[template.key] = entry[0]
    return modules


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

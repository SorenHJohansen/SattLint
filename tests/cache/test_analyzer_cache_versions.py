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
        "2026-12-02-coverage-cleanup",
        "a60fe6b50ebbe31012d4c21cd3866bd6f306272a5f47665ec69b0ba6ed5197fd",
    ),
    "comment-code": (
        "2026-12-02-coverage-cleanup",
        "25b15bdc21eab6a482f0b0f333045280912cb1b874a725acd990c687bc7ed8e3",
    ),
    "cyclomatic-complexity": (
        "2026-12-02-coverage-cleanup",
        "2e984c5be3beae62678d788dbb2a85eb430103d4cc014825977a3ab6899051c4",
    ),
    "dataflow": (
        "2026-12-02-coverage-cleanup",
        "fd5ba49f7a1f79aab0ddc5c4da7fe295730008327e22157a3596ad815c7d78b3",
    ),
    "datatype-fields": (
        "2026-12-02-coverage-cleanup",
        "850bf78063b5b3b4b98dfde15f5a6a47cfb50a19bb93a3d8eabfcee96d5e3118",
    ),
    "icf": (
        "2026-12-02-coverage-cleanup",
        "58ef929b0d2385a8806641a941eee1be17c140e88d455ceedabcf4b35238193b",
    ),
    "library-contracts": (
        "2026-12-02-coverage-cleanup",
        "4a6ef32f2b7fc7af594160219e202dbab15cea2711f415c097adf50f3a12a26f",
    ),
    "module-layout": (
        "2026-12-02-coverage-cleanup",
        "65be46afe2d347e239830d6c52b3fdfc409c1cbd5267aa6700cc5088b7d401f8",
    ),
    "moduletype-usage": (
        "2026-12-02-coverage-cleanup",
        "98d1bf206265b915cced05c601d47c95b9a7ab7eb5dbb3da1d8151fe6d868fb3",
    ),
    "picture-display-paths": (
        "2026-12-02-coverage-cleanup",
        "554d05b89a3768aca41f20f1edc0df64b107248c80951b3c8c98722be61b074a",
    ),
    "same-cycle": (
        "2026-12-02-coverage-cleanup",
        "5fd5e12698cee51bc1ac7f261fb07946a2a0d534411a981855fcfe987ff25780",
    ),
    "sfc": (
        "2026-12-02-coverage-cleanup",
        "20c58a3bb25c8c63b181c5449117904b39db5d09cdaf0d269a296de47112bf61",
    ),
    "string-capacity": (
        "2026-12-02-coverage-cleanup",
        "737ff39db3f0f99a47ab0b4ed61f9a95ef302e181cb7cbe0fc1d14ad8766d7f7",
    ),
    "string-style": (
        "2026-12-02-coverage-cleanup",
        "737ff39db3f0f99a47ab0b4ed61f9a95ef302e181cb7cbe0fc1d14ad8766d7f7",
    ),
    "variables": (
        "2026-12-02-coverage-cleanup",
        "eecbdbf9e724821543f998803447cb26ae4b9770ca0b5d492bfeb0f103bf853b",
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

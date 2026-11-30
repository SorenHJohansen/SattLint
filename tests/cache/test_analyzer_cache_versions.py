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
        "2026-11-30-defect-fixes",
        "3f590c9d54f7a393f6f6092038df3ef664d83d356c7bbc5e188f69cf973f4157",
    ),
    "comment-code": (
        "2026-11-30-defect-fixes",
        "393a8d0881cda98da47007a6d49bba2e2aed44ba42151502404d1013f9abb7c8",
    ),
    "cyclomatic-complexity": (
        "2026-11-30-defect-fixes",
        "66506e1f1e8caa54fa6b98f518a85e4b075e37c006726507de6f2ecf4e9612fc",
    ),
    "dataflow": (
        "2026-11-30-review-fixes",
        "d3e4dd441a904ffb797533b3bd97f7da7b0fb05c82928f972c26257e78eb5613",
    ),
    "datatype-fields": (
        "2026-11-30-defect-fixes",
        "9d2fc42a876c9a1995b97fac5d6b97a93f92fded55baf8b095bf419c65d2a698",
    ),
    "icf": (
        "2026-11-30-defect-fixes",
        "e69dc86b81cba7ab90c0bd433485bc1b10a23d2194b641dcc1ce52263822c0cc",
    ),
    "library-contracts": (
        "2026-11-30-defect-fixes",
        "8781e697780b27b43ded846376a1a3540dc229df1ecc9f696df820ed59e29ba0",
    ),
    "module-layout": (
        "2026-11-30-defect-fixes",
        "3757cf3b6a6e8d0937873e8bf8e5eaa042a9ae7e9f651c9263faa911e33d2314",
    ),
    "moduletype-usage": (
        "2026-11-30-defect-fixes",
        "4418d24ba8153288335f4fbeba8c289f55af5c02cec2691bdc9afbba85fa721c",
    ),
    "picture-display-paths": (
        "2026-11-30-defect-fixes",
        "540f776d272d67745ae0903939981b1ff447c7139c273d08a9bd3020ebb59258",
    ),
    "same-cycle": (
        "2026-11-30-defect-fixes",
        "16f2fdf668f71a5da808b3ae0c31796646ccec824c717df1150e009fadd7423f",
    ),
    "sfc": (
        "2026-11-30-defect-fixes",
        "531e138bc05d881f75992847f86013655e4efc461059a74c29ddf40f52bc20c1",
    ),
    "string-capacity": (
        "2026-11-30-defect-fixes",
        "184b6e7c3087dcf20f971f0938ba3ff88b7eed57b69109e0bfdafc2c4a790a80",
    ),
    "string-style": (
        "2026-11-30-defect-fixes",
        "184b6e7c3087dcf20f971f0938ba3ff88b7eed57b69109e0bfdafc2c4a790a80",
    ),
    "variables": (
        "2026-11-30-defect-fixes",
        "337375da250503903915c41cb5f74d9bbd9837a64caed2c26405e1b91880e918",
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

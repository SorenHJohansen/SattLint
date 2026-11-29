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
        "2026-11-29-wave5",
        "9e02e3ab0bdd190f133b700a76098361e074972dc83e954289e420b46e624a25",
    ),
    "comment-code": (
        "2026-11-29-wave4b",
        "b07a1fda05126497b82a15d493019df485c8507788cf52de096e5c84322c168b",
    ),
    "cyclomatic-complexity": (
        "2026-11-29-wave4b",
        "0b412b0a4f768760b0d9610f73b478f557cabc66f96a4b7b5cd2109e03999065",
    ),
    "dataflow": (
        "2026-11-29-wave5",
        "5d7b8a666da74640aed867ce0d792301235c93e986cf79dd6311f5095996adb9",
    ),
    "datatype-fields": (
        "2026-11-29-wave4b",
        "bbd9353da0e713990a95600c279f6a22d80a9b77b75bd9d3d1acb4be4b5d8db8",
    ),
    "icf": (
        "2026-11-29-wave6-icf-budget",
        "02edfc97c3890e0b815d7d48eb1e56775c09f4baa95e09a8b1f6733a765ec6bb",
    ),
    "library-contracts": (
        "2026-11-29-identity",
        "27d586115e4ce87a08ed301c7155f49bb103600c21913a592b7fe8a8b32db2a8",
    ),
    "module-layout": (
        "2026-11-29-wave4b",
        "84a36837f0c99fb305ed7df505cced3d07977b3c4e9bc210fba1345f4ecf1e1c",
    ),
    "moduletype-usage": (
        "2026-11-29-wave4b",
        "e649ccbc7d6cd5628c118a71f965932bc5bf0296e7c6065713f4140e79ef7944",
    ),
    "picture-display-paths": (
        "2026-11-25-stable-string-pass",
        "63d3303efdb5537b7bb180670690bf69b44d59a9863e39d27faff9b5520451a2",
    ),
    "same-cycle": (
        "2026-11-29-wave5",
        "eb40202f69ff79f4d33b86ab04bee6998debf3ead4165f4947aa34b54003b419",
    ),
    "sfc": (
        "2026-11-29-wave4b",
        "8f88482a90d487b1fd9f7ae8954a878b07c6ab7857ba8b4cc7ef93ee9903957c",
    ),
    "string-capacity": (
        "2026-11-29-wave4b",
        "a3658506cece5557edad45e209c61eb99c9abfa0c9a93e7ff99ec456fc9cf3e7",
    ),
    "string-style": (
        "2026-11-29-wave4b",
        "a3658506cece5557edad45e209c61eb99c9abfa0c9a93e7ff99ec456fc9cf3e7",
    ),
    "variables": (
        "2026-11-29-latch-frontier",
        "4998ddb4bfd5088a6f8d5e7a5f84150737f85bed8720cc00dc88469657e63d85",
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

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
        "2026-11-30-parser-unions",
        "d018ef928dc2188f6b1d20a2a1ff8ec1783316ff306d7b6d8cea97dc8d276457",
    ),
    "comment-code": (
        "2026-11-30-parser-unions",
        "6720ace8676f964e44fd7368ce0422c9d7bb2e3332d3bc1758a0bac384bf849d",
    ),
    "cyclomatic-complexity": (
        "2026-11-30-parser-unions",
        "10ce561b8343d52362f896cfc6379c7ec14fcf4b736f49287495cd79e168ea16",
    ),
    "dataflow": (
        "2026-11-30-parser-unions",
        "278ec1789e72008f3c0497bb15cbc16cf82a8b00cc3f89c073603a1d130b03fe",
    ),
    "datatype-fields": (
        "2026-11-30-parser-unions",
        "06bd623f1d9c2bc22d87d82194d16545a91cf87c22eb27ce82a68b85527961b8",
    ),
    "icf": (
        "2026-11-30-parser-unions",
        "bec2e9e00ac293d7524b913b9eb9f3b897b1b6f5f9be800b6201e9c96f8df3fd",
    ),
    "library-contracts": (
        "2026-11-30-parser-unions",
        "0e5431fb30deac08bd38cdd7cbdd0af1cedc63e32a9678d8d1746f3f237fb065",
    ),
    "module-layout": (
        "2026-11-30-parser-unions",
        "a77ffb4a3f02cb9d4217b1844cccfa646e28195d290190138146eb53f4f7d9af",
    ),
    "moduletype-usage": (
        "2026-11-30-parser-unions",
        "35a2d78b2991c668d37645d170535baa8357bd0bf85cd301318ab32c0e616f2d",
    ),
    "picture-display-paths": (
        "2026-11-30-parser-unions",
        "1e02673fa579513687b2c9de32016f58af08e76474c0628557bf3b9834c98d8d",
    ),
    "same-cycle": (
        "2026-11-30-parser-unions",
        "c73f8d9134e48c1086a78bcadad2b04fea1741c59598ea1b44dce854a327096c",
    ),
    "sfc": (
        "2026-11-30-parser-unions",
        "d0f8d30585ca107cd3709760d484cf9d32d37a3772b3391728a23d50b0509e27",
    ),
    "string-capacity": (
        "2026-11-30-parser-unions",
        "3e10344ddd421296a0e1931507b590e147248d32be25c287e9c4e1bb366947a8",
    ),
    "string-style": (
        "2026-11-30-parser-unions",
        "3e10344ddd421296a0e1931507b590e147248d32be25c287e9c4e1bb366947a8",
    ),
    "variables": (
        "2026-11-30-parser-unions",
        "3013f90a4509def6f1b7670ff7c4107248e5d7f27b6c6ae3a90c50f70b9c2e13",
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

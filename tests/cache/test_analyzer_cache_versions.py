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
        "2026-12-02-coverage-wave5",
        "c9c4f1a5ba432cfde34630d800984d00e75dce3cefd88e4b24bb61ecce5c780f",
    ),
    "comment-code": (
        "2026-12-02-coverage-wave5",
        "1b0fd63b5f92ede8b43abbfe885e52d6bc1d4c2fa9ece0927b0a858ecff5ad9a",
    ),
    "cyclomatic-complexity": (
        "2026-12-02-coverage-wave5",
        "43b483d76895f4806529db22dee7ab95c854dd8eed50c500ca61ccfc8c871101",
    ),
    "dataflow": (
        "2026-12-02-coverage-wave5",
        "1280196889891372c5f6ea03ff64221616c5d26dc6b94077bb576bd86a353d7b",
    ),
    "datatype-fields": (
        "2026-12-02-coverage-wave5",
        "289900575777832333d7fcde1888c8b00cadd319c3d97193b10277858cec4ace",
    ),
    "icf": (
        "2026-12-02-coverage-wave5",
        "eaeece40e1f1dcd3eaac7d6209538e6a870c303fc5597b9da285b1093e42ce83",
    ),
    "library-contracts": (
        "2026-12-02-coverage-wave5",
        "7e284de63d0899c7d37b4f6f652df6f5325242d4be9189ddf4579a4cddfebe19",
    ),
    "module-layout": (
        "2026-12-02-coverage-wave5",
        "e49159039690edbd63e582a3d95df847e4fa90d7de9705130fd39ca0a13aa4fe",
    ),
    "moduletype-usage": (
        "2026-12-02-coverage-wave5",
        "ea9673989bd11571ac11b797d2f4cfd7d5aa1b8e4ae4f43551ff200ef01a5835",
    ),
    "picture-display-paths": (
        "2026-12-02-coverage-wave5",
        "92505899aed59aefa78229eb5fe7d14e3fe9df7dbeab33cc567617f20f2e2fca",
    ),
    "same-cycle": (
        "2026-12-02-coverage-wave5",
        "313931d37bb77845ccc63dc168090f9e23ee7a742dffdc1243e900ca1447087b",
    ),
    "sfc": (
        "2026-12-02-coverage-wave5",
        "4c88ce42237b8a7be883ab7a2a3e4e09a79199c1e2ccd1e941c88b66dd2412ec",
    ),
    "string-capacity": (
        "2026-12-02-coverage-wave5",
        "8f57c78cb3b6668924dbcae2aa69bf02cf7a5d93fdc7902f64fdef3e5ef73f02",
    ),
    "string-style": (
        "2026-12-02-coverage-wave5",
        "8f57c78cb3b6668924dbcae2aa69bf02cf7a5d93fdc7902f64fdef3e5ef73f02",
    ),
    "variables": (
        "2026-12-02-coverage-wave5",
        "05876df097101f2adbfca8d21176725210d49fc1a904b563735cc853dce4ff3b",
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

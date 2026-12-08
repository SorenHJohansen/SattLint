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
        "2026-12-09-access-identity",
        "a3fdc0866e16733ba892d9a10772d2242ba9697243cb9c9ddeb18986899b88aa",
    ),
    "comment-code": (
        "2026-12-09-access-identity",
        "634d9f306e94305ba6449230038d062a2fdac952f35ab898ee9b490a242cbc01",
    ),
    "cyclomatic-complexity": (
        "2026-12-09-access-identity",
        "036a69de0c9ed0f70b245a2833e8df1aed9263629fb45b6c53712c333b2624e3",
    ),
    "dataflow": (
        "2026-12-09-access-identity",
        "5d6dfff97273790bddb2735b1289076498caa581cc00882a3cbaa581d7cc7889",
    ),
    "datatype-fields": (
        "2026-12-09-access-identity",
        "10804b97d35ea971518483e7c375dbd8751fdf66f9186d2836a9fe3e01fdb549",
    ),
    "icf": (
        "2026-12-09-access-identity",
        "e5eefd52a5b45b4897056cc5e9a86ac301d7dfc7d42fad98a2e6043ffbd7855f",
    ),
    "library-contracts": (
        "2026-12-09-access-identity",
        "155ba15f540c61b32dc46f0dd29f152802c072828628f1689cd9f54e697b5186",
    ),
    "module-layout": (
        "2026-12-09-access-identity",
        "cbccd182e92c1c4085a7e8f32e8886dfbf0f581e5823791187e02c282938192b",
    ),
    "moduletype-usage": (
        "2026-12-09-access-identity",
        "a2eae854d9f7f5568efaebc87abb9146b9fa1dbe46bed7dd49a46fdf62d36cc8",
    ),
    "picture-display-paths": (
        "2026-12-09-access-identity",
        "1779ad8a1b7faf58438e60153a54212d300284156cd9309c726ac3861686e2bf",
    ),
    "same-cycle": (
        "2026-12-09-access-identity",
        "673907001738d44f3dcd8ba08c04dfd6291c0c45e345f066c7edde6a099fc66c",
    ),
    "sfc": (
        "2026-12-09-access-identity",
        "6948cbec3147b84f89db708e3496470449966cf7da6d52965fef162224e1c3f1",
    ),
    "string-capacity": (
        "2026-12-09-access-identity",
        "c40583aaa6f19e54f16323acb4d914ed27285bdcb1bfadfb1ffdc4579e3b69c0",
    ),
    "string-style": (
        "2026-12-09-access-identity",
        "c40583aaa6f19e54f16323acb4d914ed27285bdcb1bfadfb1ffdc4579e3b69c0",
    ),
    "variables": (
        "2026-12-09-access-identity",
        "1ee4417d57d3f4dfa0055507505c5b6b7ecd7868a9cb55187dd3beac6c12181d",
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

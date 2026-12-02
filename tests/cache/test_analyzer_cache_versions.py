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
        "2026-12-01-cross-unit-types",
        "72eb8f41e2d4b76a4461ab3bbd54fb9d120596c268720c5e7fbed647050297f2",
    ),
    "comment-code": (
        "2026-12-01-cross-unit-types",
        "32b989a48c02dc7905aafeacdff3abea807c84002456b033717a4190758c52c9",
    ),
    "cyclomatic-complexity": (
        "2026-12-01-cross-unit-types",
        "9dcb8ae81f7373754e9b309d8564a2668f1697c6b4a2360cb6fd8e45f966467e",
    ),
    "dataflow": (
        "2026-12-01-cross-unit-types",
        "00ac6a2dfeeaacd01a95f0c48595a339a6f21175206b655ea95bcaf1fc6acf22",
    ),
    "datatype-fields": (
        "2026-12-01-cross-unit-types",
        "fc4b905c08dcbb3f43e3a441b9820f5c6826cea43d53c09280bad7a2cb464398",
    ),
    "icf": (
        "2026-12-01-cross-unit-types",
        "283331713deba278ffb7968aa198cb34dbe882fab2270da77853dd270c8c2316",
    ),
    "library-contracts": (
        "2026-12-01-cross-unit-types",
        "a5a4dea3ab6bd2877b76a94e1badb274de6aa54ee9914ad568ae88580fe5d5b9",
    ),
    "module-layout": (
        "2026-12-01-cross-unit-types",
        "10bd9e92b1c55c4618c34ec9f2c5f758736ac1af76812cc42d3e29fa77e5fd62",
    ),
    "moduletype-usage": (
        "2026-12-01-cross-unit-types",
        "539f36148f4f301fc7b0cf98c5fe07cd1acb4e673a16fb8adf3fc274c6ffcbaa",
    ),
    "picture-display-paths": (
        "2026-12-01-cross-unit-types",
        "dca2f06832056a5292a07b09c1ec8c976204b94069c605764918b91589d1f91d",
    ),
    "same-cycle": (
        "2026-12-01-cross-unit-types",
        "b1591ec5373770f5a0b4cf8dd93d65d31b13b950133c860a1b45795683c7b0f6",
    ),
    "sfc": (
        "2026-12-01-cross-unit-types",
        "504324216f37cd47312ea3171e056c4235da336a0821adfbeb01f832e5b15896",
    ),
    "string-capacity": (
        "2026-12-01-cross-unit-types",
        "5d927b2cee2b51217b21db7a8ac60569cfe19772f37e7fa7f5c849b8891eea00",
    ),
    "string-style": (
        "2026-12-01-cross-unit-types",
        "5d927b2cee2b51217b21db7a8ac60569cfe19772f37e7fa7f5c849b8891eea00",
    ),
    "variables": (
        "2026-12-01-cross-unit-types",
        "fa3d0c54abce5e6dca2619866461b65f72ddc33ce25e250f36fbd6a0d55af940",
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

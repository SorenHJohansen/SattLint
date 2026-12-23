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
        "2026-12-23-analyzer-optimizations-1",
        "bb4d4aed6a3039b9592d2e6433d0b12fa2a6b4fde3e29e15c2fcd473dbf307f0",
    ),
    "comment-code": (
        "2026-12-23-analyzer-optimizations-1",
        "830c7d0cfac512cb08589a2fe53ba8e9bb706dcb0226f7cccbaf481a219769ea",
    ),
    "cyclomatic-complexity": (
        "2026-12-23-analyzer-optimizations-1",
        "0ca2e0c3e40766de0164ee79acf59e97d020ea692198ee4cf4b95b25391cdf5a",
    ),
    "dataflow": (
        "2026-12-23-analyzer-optimizations-1",
        "e06519549eb0abe41c1554942900001f8465991a65f71dfaab728b47cf251217",
    ),
    "datatype-fields": (
        "2026-12-23-analyzer-optimizations-1",
        "22230b77178a916177af52f708140337696b44a054f474b9c67ad983ed9851c3",
    ),
    "icf": (
        "2026-12-23-analyzer-optimizations-1",
        "12527ccd767aed17a075bb5dcab86a5b86e56774c31d181f3604320b66172e00",
    ),
    "library-contracts": (
        "2026-12-23-analyzer-optimizations-1",
        "604c085e06e5302ddb8c617999a89285de6b267710c96b355d4217481ba4ace7",
    ),
    "module-layout": (
        "2026-12-23-analyzer-optimizations-1",
        "fbfa1433a80260ae17dd1755e90e7cbd460cdeba09c4f67f7a3027ebfc310b92",
    ),
    "moduletype-usage": (
        "2026-12-23-analyzer-optimizations-1",
        "e1fa11e1788b782ab434721422bca723dd2fb47efe14949cd710d284833d10b2",
    ),
    "picture-display-paths": (
        "2026-12-23-analyzer-optimizations-1",
        "d2938ed730d230e537880fe79c827ab081c3100da0a9d349a1360546eea469e7",
    ),
    "same-cycle": (
        "2026-12-23-analyzer-optimizations-1",
        "a7893650fcff660500b8b3917b624c2bd9a0483946a7758b0f7fd2f2d1becf4c",
    ),
    "sfc": (
        "2026-12-23-analyzer-optimizations-1",
        "de05d7b4a511b14fb530bda49ef3dfa7a5d88fc857d9bb1c60c5ee73bd1ff7b2",
    ),
    "string-capacity": (
        "2026-12-23-analyzer-optimizations-1",
        "868dc935604eef1b28964b1cc7c78cec7cae8875b620b956df4157cca1f8c8e4",
    ),
    "string-style": (
        "2026-12-23-analyzer-optimizations-1",
        "868dc935604eef1b28964b1cc7c78cec7cae8875b620b956df4157cca1f8c8e4",
    ),
    "variables": (
        "2026-12-23-analyzer-optimizations-1",
        "a24db3ea5c5116478ff4fbc711f4e88ee735e5178cbfe5685c9d9987e07eacb5",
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

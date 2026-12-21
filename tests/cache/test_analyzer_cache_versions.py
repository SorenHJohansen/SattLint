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
        "2026-12-21-plugins-3",
        "e9085b6b0bc04ea4b284d7e56ae6701b3bfbb7f61a3e968ef85b9c78894795b5",
    ),
    "comment-code": (
        "2026-12-21-plugins-3",
        "5b344291a8dd6216b1ec7a3310e9cda96b96f30e53d850d4d86f7c9fe45cc6ea",
    ),
    "cyclomatic-complexity": (
        "2026-12-21-plugins-3",
        "f6ed3fe82aa2db7a0da5bac475113a3372d109e8e118090364e4ee57a9095b84",
    ),
    "dataflow": (
        "2026-12-21-plugins-3",
        "79253430ba9b0cf563bdae223ef6311140cc1f7a77b93aa30cacfb52f5c75ada",
    ),
    "datatype-fields": (
        "2026-12-21-plugins-3",
        "ac6cfcd73f09fbf3a10babf248fcdefbf951be98910ac89b9a70f1f5bbea3d77",
    ),
    "icf": (
        "2026-12-21-plugins-3",
        "63878f66999d7413eb301436d553e87b695bab35ecdd2451aac2727338684f1a",
    ),
    "library-contracts": (
        "2026-12-21-plugins-3",
        "ac5c7a7c73a6c41e5b429a882354919754d82b587b8632c702270a44b41f2864",
    ),
    "module-layout": (
        "2026-12-21-plugins-3",
        "1b69d8155fda83ece790891c45b5b09326fc8a69ea34b3f6e59e01ff4144886d",
    ),
    "moduletype-usage": (
        "2026-12-21-plugins-3",
        "6559d5a8ff93326d44f45fe239c6cc07145ebd031d7c177a3bd3cb0de5c27f83",
    ),
    "picture-display-paths": (
        "2026-12-21-plugins-3",
        "79d3d607f31f154783d96f29e6b3b546c8cf8fc77791c26bb3aacc8a0afcf729",
    ),
    "same-cycle": (
        "2026-12-21-plugins-3",
        "024b8cfc4e134273c3b4e6d7805f206aab909937faf95d3e2c6d9768fdcbaf1f",
    ),
    "sfc": (
        "2026-12-21-plugins-3",
        "65a0555c0a451426e25f9f1b247e40481d51f3b43f58f0cccd8bb3e55b5aa260",
    ),
    "string-capacity": (
        "2026-12-21-plugins-3",
        "8d083ba8eb62b1e5310c275e8fb6d90ea66d61626b3abf7d37dcf5f4ade0d896",
    ),
    "string-style": (
        "2026-12-21-plugins-3",
        "8d083ba8eb62b1e5310c275e8fb6d90ea66d61626b3abf7d37dcf5f4ade0d896",
    ),
    "variables": (
        "2026-12-21-plugins-3",
        "88f1ea597c40c3d2f56ade08946183d0153b524e46e9ff11dcb762db2bf85866",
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

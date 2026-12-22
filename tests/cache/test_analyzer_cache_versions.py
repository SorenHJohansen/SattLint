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
        "2026-12-22-parser-adoption-plugins-5",
        "7b455355d226fb445959e936db67082fcafabfb7ae2766145d11a44bc82fe788",
    ),
    "comment-code": (
        "2026-12-22-parser-adoption-plugins-5",
        "6eb66def43f33a20d862903c9481e0deb6be93752bbd783f8e2d0bb2632aaa45",
    ),
    "cyclomatic-complexity": (
        "2026-12-22-parser-adoption-plugins-5",
        "3706d3d77770a8fc4f1927cc748762ba31edbcf60b1c396db4e134de443d6298",
    ),
    "dataflow": (
        "2026-12-22-parser-adoption-plugins-5",
        "8781aefa93768535095e1ff57c6564c44408053178d114fd14b14422b2f864dc",
    ),
    "datatype-fields": (
        "2026-12-22-parser-adoption-plugins-5",
        "2c1050f5c48c6ae268ae1000f02e00ef698b76e507d45505f01b7a117fec81ec",
    ),
    "icf": (
        "2026-12-22-parser-adoption-plugins-5",
        "af8705d199eed74c2f3378af23057ae178f73e6bdc7c6955c765cb5e2c14a6a1",
    ),
    "library-contracts": (
        "2026-12-22-parser-adoption-plugins-5",
        "5f73c59e27a35abd50a090d7df1bce9a0fc9abc8d31a31febfd2f8e5c58ec806",
    ),
    "module-layout": (
        "2026-12-22-parser-adoption-plugins-5",
        "748705c41544e5f0837fe9beac94693a21b96a62b7d6a9f32d640a2ee81f1175",
    ),
    "moduletype-usage": (
        "2026-12-22-parser-adoption-plugins-5",
        "fc7d2b4a5dbf0373c91f67d4faca544818f0ead4d7090d3e595cee5dcab7c8d0",
    ),
    "picture-display-paths": (
        "2026-12-22-parser-adoption-plugins-5",
        "73e26d7d64f264ac15bb385a88d834726d0b5f92bff20305ac4011f8d27290d9",
    ),
    "same-cycle": (
        "2026-12-22-parser-adoption-plugins-5",
        "4c79bc6a52fb3932c826115db5b84eecc2447b2b11a54c3a154db093140a75c0",
    ),
    "sfc": (
        "2026-12-22-parser-adoption-plugins-5",
        "3d72d93be2d6614e3eb4e69a9985eb8113bfcb5a855f516f31d8cdd1295642e3",
    ),
    "string-capacity": (
        "2026-12-22-parser-adoption-plugins-5",
        "ef555ad72013f2bd5dab710f2c391dc1fdc76b25b780b04f93762c3112f07424",
    ),
    "string-style": (
        "2026-12-22-parser-adoption-plugins-5",
        "ef555ad72013f2bd5dab710f2c391dc1fdc76b25b780b04f93762c3112f07424",
    ),
    "variables": (
        "2026-12-22-parser-adoption-plugins-5",
        "ebea14332e40582606bab57be46875f18c4bd97d36dd4efcc1a56c22b5d64ca7",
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

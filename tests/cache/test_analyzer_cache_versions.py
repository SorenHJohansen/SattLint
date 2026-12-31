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

#: Modules that only wire analyzers together, describe their findings, or
#: define shared framework types. Rewriting a description, adding a template
#: entry, relabelling a finding kind, or adding a metadata field to
#: ``AnalyzerSpec`` does not change what an analyzer reports, so none of them
#: invalidates a cached report.
_WIRING_FILES = frozenset(
    {
        "_registry_dispatch.py",
        "_registry_spec_templates.py",
        "_registry_specs.py",
        "_registry_delivery.py",
        "catalog.py",
        "dispatch.py",
        "plugin.py",
        "framework/__init__.py",
        "framework/_cache_metadata.py",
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
        "2026-12-26-contract-scope-batch-1",
        "2be2e16c217015da7fe50731cb2b4e6966de76beb55f7307f567c8db39f91e6d",
    ),
    "comment-code": (
        "2026-12-26-comment-code-ast-1",
        "6c0c5b7ff00ee39e6a8ad77ac361a1d5179cf6ba811d1333f384e6ba32f8c6ec",
    ),
    "cyclomatic-complexity": (
        "2026-12-25-analyzer-metadata-1",
        "66669f27c7cd816f88364a70014c3010b0109ce87b719eac03618ccd7bcebae2",
    ),
    "dataflow": (
        "2026-12-26-dataflow-partition-1",
        "97d7640a8e7af1cb664a3eb88ceb9ee61ac987fc525a1f691fbf3a8b900f28c6",
    ),
    "datatype-fields": (
        "2026-12-31-per-context-summaries-1",
        "338405796a221efd8a09a28942db04ef9ef55db69e4d473a98107b59bbc29f1a",
    ),
    "icf": (
        "2026-12-25-analyzer-metadata-1",
        "c4ec0c4fb6933f84ccff6f41f85f63e47500e141f35600633cb679050392a1e7",
    ),
    "library-contracts": (
        "2026-12-26-contract-scope-batch-1",
        "1b9aa38a13c20a2ae4ec42eb1f81a65742c841778500b47331ae1ba691cf7900",
    ),
    "module-layout": (
        "2026-12-25-analyzer-metadata-1",
        "3d0a0f55e420ad0b177770ee9ff400456f7ed9e26bb40fc2fdfc44a050e926bc",
    ),
    "moduletype-usage": (
        "2026-12-25-analyzer-metadata-1",
        "9c63bb14851286cf27db22007cc7aaed4fa256090124b174c1dea60f463b1ac8",
    ),
    "picture-display-paths": (
        "2026-12-25-analyzer-metadata-1",
        "fe2646258577bb9f8d6b65cc731808233e6bd9870f202a1dd7053e5d9a1ad32d",
    ),
    "same-cycle": (
        "2026-12-25-analyzer-metadata-1",
        "7f370434ca400ef74f1f0d2693b0c515219773589698157d6a0491582b889f24",
    ),
    "sfc": (
        "2026-12-25-analyzer-metadata-1",
        "75812d7d1b084955ea8b33b58d8ac35123ac61bf816cdd677c7e3b8df36e9442",
    ),
    "string-capacity": (
        "2026-12-25-analyzer-metadata-1",
        "13baddd5816805744bd897886589694a04655fe13b129bd5c99ebd9adeb6833a",
    ),
    "string-style": (
        "2026-12-25-analyzer-metadata-1",
        "13baddd5816805744bd897886589694a04655fe13b129bd5c99ebd9adeb6833a",
    ),
    "variables": (
        "2026-12-31-per-context-summaries-1",
        "d9489f152bf48823c10eba52c30066b3fd242a78c2f9229cafda3e12903167a1",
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

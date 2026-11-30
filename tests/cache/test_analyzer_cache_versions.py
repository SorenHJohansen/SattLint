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
        "2026-11-30-scope-rewrite",
        "c16a2026b5c5671ffe9397a0b85f954b29cbe7aa04828a6ffce82af943fe2ecb",
    ),
    "comment-code": (
        "2026-11-29-unit-ast-resolution",
        "e1853ffbfe68df611e4f792a8f76808de6bd63dc0be095ecd3beb7745f94e50d",
    ),
    "cyclomatic-complexity": (
        "2026-11-30-scope-rewrite",
        "e4956669fcac159429c3f7465a1af9f0f15a0584f0fc00a71bc016bb6b97ac79",
    ),
    "dataflow": (
        "2026-11-30-scope-rewrite",
        "3fc6866aaaea85f220a314e96e6ba87fea1212f1a04b89255bfe90c98c2508d2",
    ),
    "datatype-fields": (
        "2026-11-30-scope-rewrite",
        "dec83c977369620e26be8ba407be3088e910ea902d6b832f4f9a1752763ba67c",
    ),
    "icf": (
        "2026-11-30-icf-scope-and-path-cache",
        "3c705b402880234a64f97dc78f1ec970d97eecaf710b9186c50102214d9b7ddb",
    ),
    "library-contracts": (
        "2026-11-29-finding-spans",
        "8aac8fa3e02eb682ee66694bf48235f40e297bc3be40d71ef34105d37fd3c222",
    ),
    "module-layout": (
        "2026-11-30-scope-rewrite",
        "fdc9697b176d73c35830bde78f2b93b3eb1dd1d4b3860c641513af38c8dab90e",
    ),
    "moduletype-usage": (
        "2026-11-30-scope-rewrite",
        "2c262b636f5a7eff35e4d995314ee808b77f7f37308bec09eb3ae44e9f713f84",
    ),
    "picture-display-paths": (
        "2026-11-29-finding-spans",
        "5988edcf44a7bef01b60ff7b9ff2b7df94eec318812bc808418737368bf1a45d",
    ),
    "same-cycle": (
        "2026-11-30-scope-rewrite",
        "80a821a67770c65261f9b295a6db0b48fea44990cb2b4560b791500778de6a95",
    ),
    "sfc": (
        "2026-11-30-scope-rewrite",
        "485b20393457d1bf515510b15882aca90ecf96a000093b051703d41c11aa012b",
    ),
    "string-capacity": (
        "2026-11-30-scope-rewrite",
        "e395967f6bde48b84b81369a49f6e603f17d3bf22ee82f9de553d7d8412d4417",
    ),
    "string-style": (
        "2026-11-30-scope-rewrite",
        "e395967f6bde48b84b81369a49f6e603f17d3bf22ee82f9de553d7d8412d4417",
    ),
    "variables": (
        "2026-11-30-scope-rewrite",
        "0a675c5f9bc75f99b8acfb73fd1745b1a69ac8e12229a15a6107a06f08ba8dd9",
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

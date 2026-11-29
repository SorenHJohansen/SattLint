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
        "2026-11-29-typedef-cycle-walk",
        "8dfa68a25109be5e78506b15bb2fcaf679f46bee3f42140ba358b0d0f7c94001",
    ),
    "comment-code": (
        "2026-11-29-unit-ast-resolution",
        "e1853ffbfe68df611e4f792a8f76808de6bd63dc0be095ecd3beb7745f94e50d",
    ),
    "cyclomatic-complexity": (
        "2026-11-29-typedef-cycle-walk",
        "d00e2e077f7ab847235f4fd8f80a324c23e13d5c274a6d4c9e631d38255d8b95",
    ),
    "dataflow": (
        "2026-11-29-cross-module-record-write",
        "c0ef7fd046452a43f7380e4a95d0b64b810bbd183f943505fac3af6e10685273",
    ),
    "datatype-fields": (
        "2026-11-29-typedef-cycle-walk",
        "fefa1dcb1db976764bfed4573809970aef040bbfbdbb39e7f19dc2e3d2194ce0",
    ),
    "icf": (
        "2026-11-29-finding-spans",
        "205c9ad763dfa38c7ecec23dab5825143a0de4ba040ad3b01fb74109a96eacfa",
    ),
    "library-contracts": (
        "2026-11-29-finding-spans",
        "8aac8fa3e02eb682ee66694bf48235f40e297bc3be40d71ef34105d37fd3c222",
    ),
    "module-layout": (
        "2026-11-29-typedef-cycle-walk",
        "bf4fd577d4e6e1a71b3b56a5df41cb58401b8f8789f273488961ad9953946d5b",
    ),
    "moduletype-usage": (
        "2026-11-29-typedef-cycle-walk",
        "da33c06a6f4eaf2b8dee4acfea4950d0d1af1ee39f9f6f5c2ba74cf1fa6f28ea",
    ),
    "picture-display-paths": (
        "2026-11-29-finding-spans",
        "5988edcf44a7bef01b60ff7b9ff2b7df94eec318812bc808418737368bf1a45d",
    ),
    "same-cycle": (
        "2026-11-29-typedef-cycle-walk",
        "b469cbdf138e5ff9a7c4e9242a08347066e41da82ab6070ec2c76f097f98e446",
    ),
    "sfc": (
        "2026-11-29-typedef-cycle-walk",
        "c2ad2537fd2e8bb734cf43a0a58e20238a8e6824c9b4b089bd0ab448ba40c1a5",
    ),
    "string-capacity": (
        "2026-11-29-insertstring-length",
        "b339ebbe3bef04a21d7ac6cb0ede23ecd7de7325c32f955368ef85526966227c",
    ),
    "string-style": (
        "2026-11-29-insertstring-length",
        "b339ebbe3bef04a21d7ac6cb0ede23ecd7de7325c32f955368ef85526966227c",
    ),
    "variables": (
        "2026-11-29-typedef-cycle-walk",
        "7c589e7c4385d8c77a048fe77a394922f8c3c35bdf38623ea2ea0b22f2659d98",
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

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
        "2026-11-29-moduletype-index",
        "58927bb5b6f7185485a6f08717495773f283cdf1da479dceca414ae17954ede3",
    ),
    "comment-code": (
        "2026-11-29-ast-comment-attribution",
        "b6711c17930a1baf7c26cc3f4ebfdc2ce35a3e0e9c510dfee6d0e117cd0f13fc",
    ),
    "cyclomatic-complexity": (
        "2026-11-29-moduletype-index",
        "d75881225c1e5f543830fa48f0b271644dd06c915597cc5a37b4d2dcf7efb008",
    ),
    "dataflow": (
        "2026-11-29-moduletype-index",
        "00aae36f4f636dddeca5b07b0eada97a25ac68f94e5ab8e9a1f7ef209597eb54",
    ),
    "datatype-fields": (
        "2026-11-29-moduletype-index",
        "6fb334cf8db970cf172c086067e74ee435c50e558e35817161af2165f25ecb80",
    ),
    "icf": (
        "2026-11-29-moduletype-index",
        "47fb93ca92fba2bfac5f8cbfab0e996eaef4fe5bb6f55564d709690f8d3f52be",
    ),
    "library-contracts": (
        "2026-11-29-moduletype-index",
        "08f77144de552699c8124e4e29aa56d3e3217fe8d8751cef0bf44a72dda39d20",
    ),
    "module-layout": (
        "2026-11-29-moduletype-index",
        "2a69ff1fd43e9f191067a07e69096097f9e3a149ef0d3fc5bd31580fb607fc8c",
    ),
    "moduletype-usage": (
        "2026-11-29-moduletype-index",
        "df83a53e0e42671168837b83006a0a7e08b7c79c4e6165d5c25f21271226e5ac",
    ),
    "picture-display-paths": (
        "2026-11-25-stable-string-pass",
        "9b4d396a8c9da6b718f13ca1f643ec75f1f336a1ce0d252e0c2971ec0b97ba1c",
    ),
    "same-cycle": (
        "2026-11-29-moduletype-index",
        "0d6af124d5ad3d779902eb5418d953955ed5f2ec9aba61a293f24f30a6776703",
    ),
    "sfc": (
        "2026-11-29-moduletype-index",
        "7246c0608a913c1227a5b0e24ac9f3100e71841454df236f156f5d2c165815d5",
    ),
    "string-capacity": (
        "2026-11-29-moduletype-index",
        "c64070e2a774c501824c7db1542763a681bba6384baa58a911774b694a89412b",
    ),
    "string-style": (
        "2026-11-29-moduletype-index",
        "c64070e2a774c501824c7db1542763a681bba6384baa58a911774b694a89412b",
    ),
    "variables": (
        "2026-11-29-moduletype-index",
        "c308fe154957ba5571068c0b9be56e23b9056c10452e917f8437fddd9650ab2e",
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

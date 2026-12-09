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
        "2026-12-09-findings-package",
        "567e63bed664a631c10c662afc371091ee5dd1c33eaa941fdc100e34b9012830",
    ),
    "comment-code": (
        "2026-12-09-findings-package",
        "d88da42e6c2a04a14b19898d13ece3c3eb8093dbacedddbb0c7f08527c7e27ac",
    ),
    "cyclomatic-complexity": (
        "2026-12-09-findings-package",
        "9e70636b0977b12ccabc61b25bfbccc66de4cae8f60a228649e5cea3e407d6b3",
    ),
    "dataflow": (
        "2026-12-09-findings-package",
        "7b798ee2f4ef35170c414bea7abf78f5c0423f8e3771320bac7283369b7f8b67",
    ),
    "datatype-fields": (
        "2026-12-09-findings-package",
        "f14b1b5f66e34719cd67909cd01d7284005489827123d5ac087924a687683659",
    ),
    "icf": (
        "2026-12-09-findings-package",
        "9f14e8f8cacd78358dab14d8b8b3c48cedd393fc1d561c6689744d35828d769b",
    ),
    "library-contracts": (
        "2026-12-09-findings-package",
        "0aebe53f6a7b7e8ac4dc6e4de35228ec94a8bd93488335ae119cbd60c9975806",
    ),
    "module-layout": (
        "2026-12-09-findings-package",
        "f2e201b2c8a6ae621996557eb907190dbc3dedf7391fd2e940175c8d3c44e8fd",
    ),
    "moduletype-usage": (
        "2026-12-09-findings-package",
        "43a8eaae671bd2d819b2664cd468c2e4f497426a82199a511986de44cdcf5815",
    ),
    "picture-display-paths": (
        "2026-12-09-findings-package",
        "7dd6e31c0d99f524d7878ab39d401861fd33c28dbc796ee6ee5dd64a1e0f58a8",
    ),
    "same-cycle": (
        "2026-12-09-findings-package",
        "50a27d3e1aa4648412348c9115bbe55ab669229bb869926767ccc8d04fcee674",
    ),
    "sfc": (
        "2026-12-09-findings-package",
        "84e456039f20a1e8b02dc67c7a45766a099733f40fe43bad0a7bec4671b60658",
    ),
    "string-capacity": (
        "2026-12-09-findings-package",
        "e6c51b008661606b5387e793f2879a1c2763c2bedec68a94f1cc6b1ba6fddbdd",
    ),
    "string-style": (
        "2026-12-09-findings-package",
        "e6c51b008661606b5387e793f2879a1c2763c2bedec68a94f1cc6b1ba6fddbdd",
    ),
    "variables": (
        "2026-12-09-findings-package",
        "eedecb5102f743ceb9cb0942bea2ea554032aa1eecc50ca89dc4104f66662af0",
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

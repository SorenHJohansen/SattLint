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
        "2026-12-09-findings-package",
        "a8d46845f0e60c001474807334fdb26cc739dc8c5f68d2ed4c4d710c5ecd6d95",
    ),
    "comment-code": (
        "2026-12-09-findings-package",
        "98e1d411a20047cfcff259e4f07b2deeeb1a60aae34be09e665624eb57843f20",
    ),
    "cyclomatic-complexity": (
        "2026-12-09-findings-package",
        "34f0f46b2d7cd4662005fb27d009afab41061f9f278f810019236068c9bcfa46",
    ),
    "dataflow": (
        "2026-12-09-findings-package",
        "aa4188589836cffa337ff29406f6e09572d9d3931f7f4f38687c34c5b55a7a72",
    ),
    "datatype-fields": (
        "2026-12-09-findings-package",
        "2d92fe8d745f7e8a5036fd861f44a38784c2890198726dae0bdf4c0c3816f5d6",
    ),
    "icf": (
        "2026-12-09-findings-package",
        "50e5ba7ffd83b25c368eafc9da3bff712648100703bb90da7f80743e07435bb4",
    ),
    "library-contracts": (
        "2026-12-09-findings-package",
        "b469284b4e65ef568f85cce6103143ed0320d3a36c402e86145a5b0d116928e3",
    ),
    "module-layout": (
        "2026-12-09-findings-package",
        "d163cdfadfc7016536569e6b7d0caeea376f2fb8999356f15aa45fe495e9681b",
    ),
    "moduletype-usage": (
        "2026-12-09-findings-package",
        "349d99839831dc77482232344cc5e7da796a5ad74b6a1cff4d76df8339dd3ad8",
    ),
    "picture-display-paths": (
        "2026-12-09-findings-package",
        "68496b11b5eb0f8e07f9a9463a6eb31cbbb661be802bbf451a54721dd88a4420",
    ),
    "same-cycle": (
        "2026-12-09-findings-package",
        "588130c9e06ca450d29a170b7c17bb22b2fedd28a8f9606d758cfbaf969c29a2",
    ),
    "sfc": (
        "2026-12-09-findings-package",
        "80600d326d77c60fff152d23f19e6944c9a265e858eebdd4a5533381747f0fac",
    ),
    "string-capacity": (
        "2026-12-09-findings-package",
        "e09dbcec1e46d93917d664e7e5c34a183d5c244c174746c29becf26a63cb39a9",
    ),
    "string-style": (
        "2026-12-09-findings-package",
        "e09dbcec1e46d93917d664e7e5c34a183d5c244c174746c29becf26a63cb39a9",
    ),
    "variables": (
        "2026-12-09-findings-package",
        "26b34e560f97608c3b22e303b000d2a39a3e4657c9374e7bd35ff4f56be4c0cf",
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

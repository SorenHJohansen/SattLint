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
        "framework/finding_kinds.py",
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
        "2026-12-08-retire-implicit-latch",
        "5feed6b0899c9ebf0869ed95aeeaac99be3b2b205fae20130f36d702c5c99f99",
    ),
    "comment-code": (
        "2026-12-08-retire-implicit-latch",
        "cbc69b0f7d5e146ccc8596b0e93296982d74df325eaff17b93654388becaa24b",
    ),
    "cyclomatic-complexity": (
        "2026-12-08-retire-implicit-latch",
        "ae04dcaf5b618bcd471f7a8a148afd7cea13ee4b0b91f995b7a0f19d17b43a85",
    ),
    "dataflow": (
        "2026-12-08-retire-implicit-latch",
        "cc6fac1193108f4d823777fea28a8c3629a507df6c8219e09207451fb91965d4",
    ),
    "datatype-fields": (
        "2026-12-08-retire-implicit-latch",
        "359cc1ebe3b241f8ae32d89870dee23d463c07469e9cdd02af119aebb3447b24",
    ),
    "icf": (
        "2026-12-08-retire-implicit-latch",
        "4efdd9d6f076c95d2843272ab0689e0a11791b9364d365fe5ae1001c5f4d7d7f",
    ),
    "library-contracts": (
        "2026-12-08-retire-implicit-latch",
        "f3fc1b287c7de194f523b72508c0c9fefa30a5dd658149cd64a7e3e3a29ddd4e",
    ),
    "module-layout": (
        "2026-12-08-retire-implicit-latch",
        "227654d21ac1cf41f19c50b462364f59f817b24509ceaf4a618145483c828a93",
    ),
    "moduletype-usage": (
        "2026-12-08-retire-implicit-latch",
        "9067d4cd395fc26670771fcbe3b1702890a7d550ad5a767342526027f6f1b801",
    ),
    "picture-display-paths": (
        "2026-12-08-retire-implicit-latch",
        "d07cd336b37e0ad8c6cfa0f173e2bd033bba286b843551ca71901f1efd157b6e",
    ),
    "same-cycle": (
        "2026-12-08-retire-implicit-latch",
        "44a80adac13fa252f7453c9b5c3052173883a65bcca69b75537ea92d79f0ffd3",
    ),
    "sfc": (
        "2026-12-08-retire-implicit-latch",
        "63174d9a904a695e5d3f82f35a3f8ea783502631b1b42c93aa2f00860334cff9",
    ),
    "string-capacity": (
        "2026-12-08-retire-implicit-latch",
        "a7fefe228060bc4dbd0d0fd582fccff3ff8fd367aa5aed3e5b836c67f079102d",
    ),
    "string-style": (
        "2026-12-08-retire-implicit-latch",
        "a7fefe228060bc4dbd0d0fd582fccff3ff8fd367aa5aed3e5b836c67f079102d",
    ),
    "variables": (
        "2026-12-08-retire-implicit-latch",
        "ca99a562d1883af668ecb4f8a3a4d678a6866d56dd0791fb77f1220c906256fb",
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

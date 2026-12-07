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
        "2026-12-07-private-moduletype-runtime",
        "dcb02f5ef5b4bace3f4ba49a94942c06dbe0f457b4a1a156e76744d87fc6da86",
    ),
    "comment-code": (
        "2026-12-07-private-moduletype-runtime",
        "1ad5c79bf8a4a560f7b02d2243aa18a2a2020b56d39ff9f3bce27b117ab75595",
    ),
    "cyclomatic-complexity": (
        "2026-12-07-private-moduletype-runtime",
        "135d03bd515d55e19166dcc802e3a843e97a1fe94c9079dcb743a4610dea8d88",
    ),
    "dataflow": (
        "2026-12-07-private-moduletype-runtime",
        "02c7bc5fca8272ad879ffccbb18c9777ad41c0bf551db78dad5ccf45ee2eebf4",
    ),
    "datatype-fields": (
        "2026-12-07-private-moduletype-runtime",
        "5185fccecb2771867a331f73f3aa6df9323871e298fb57d8f6db376af00d40ab",
    ),
    "icf": (
        "2026-12-07-private-moduletype-runtime",
        "4323849decfa1f93347729a5d108697d75f356408ad8832c9bc44c003dfa8b15",
    ),
    "library-contracts": (
        "2026-12-07-private-moduletype-runtime",
        "026c514385d9ebdd651b9c1016b92c911dca4420bb3e391d988a811087a4b564",
    ),
    "module-layout": (
        "2026-12-07-private-moduletype-runtime",
        "8b02e6f14e890ed87de4c62da830f603858a7010be43461050458dee786d1d8c",
    ),
    "moduletype-usage": (
        "2026-12-07-private-moduletype-runtime",
        "0c0907b725b776e10f03074b5ae61c7ffb85ff21ccd6114358f5599d8de305ab",
    ),
    "picture-display-paths": (
        "2026-12-07-private-moduletype-runtime",
        "f3ebb9586da0c0e33095a25761bbf36738a2fe3d3c69d041a79c5ad5dc297c27",
    ),
    "same-cycle": (
        "2026-12-07-private-moduletype-runtime",
        "6a66034d22cb2eeb1483e629ec68c99fa244aca1b40dfc159013d27aa634399d",
    ),
    "sfc": (
        "2026-12-07-private-moduletype-runtime",
        "beb30d07f22e852abe952af40e2cc15a288aa0fade45f8c89c848a1eb7450040",
    ),
    "string-capacity": (
        "2026-12-07-private-moduletype-runtime",
        "3d4ce5103747190e304f8a7f530569e0a951842b0e9fed6e00ba9d14a48f44a1",
    ),
    "string-style": (
        "2026-12-07-private-moduletype-runtime",
        "3d4ce5103747190e304f8a7f530569e0a951842b0e9fed6e00ba9d14a48f44a1",
    ),
    "variables": (
        "2026-12-07-private-moduletype-runtime",
        "d8ec2d1e1d313ea75d610799d8aabaaa56a6451c6ea813de8649bc7c2820dec9",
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

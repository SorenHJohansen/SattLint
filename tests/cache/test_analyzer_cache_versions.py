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
        "2026-11-29-instance-path-notes",
        "091fa9afcc6fbcca49489e21d8c7b5e760ccd8032e890681b1ed98bfa5f5ef7c",
    ),
    "comment-code": (
        "2026-11-29-unit-ast-resolution",
        "e1853ffbfe68df611e4f792a8f76808de6bd63dc0be095ecd3beb7745f94e50d",
    ),
    "cyclomatic-complexity": (
        "2026-11-29-instance-path-notes",
        "541a2b271045fc922c766fb4380b854f8bed6704d7624010ee1596e273b8439d",
    ),
    "dataflow": (
        "2026-11-29-child-write-sites",
        "6782d41330cc303917992081716fa5488fca953296c5c620f9e45552e1dab7e8",
    ),
    "datatype-fields": (
        "2026-11-29-instance-path-notes",
        "2b0d66222020731ff1a2675e9931fa66b572b3093123bc5ee5092cad639130a1",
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
        "2026-11-29-instance-path-notes",
        "2a507b76956cf66522bec878f6d5890195869723dea8e8fd9a0755600666faf2",
    ),
    "moduletype-usage": (
        "2026-11-29-instance-path-notes",
        "e50891651fef775f612bd2b0cc8b362b414fb27eded3c115bb306791fa9b77b0",
    ),
    "picture-display-paths": (
        "2026-11-29-finding-spans",
        "5988edcf44a7bef01b60ff7b9ff2b7df94eec318812bc808418737368bf1a45d",
    ),
    "same-cycle": (
        "2026-11-29-child-write-sites",
        "5e1c9b8d218757cb435eca8c7f23114bff029e8dce5a1fe495643b27c54491ea",
    ),
    "sfc": (
        "2026-11-29-instance-path-notes",
        "5f164bbcee4d09e52a672165a8190ccbab21321819b5facf93f7b867c6bd6c53",
    ),
    "string-capacity": (
        "2026-11-29-instance-path-notes",
        "b16040a93da80a2478a80020c1d2a0bee6068370a73ee9ee32d47e9eaad96063",
    ),
    "string-style": (
        "2026-11-29-instance-path-notes",
        "b16040a93da80a2478a80020c1d2a0bee6068370a73ee9ee32d47e9eaad96063",
    ),
    "variables": (
        "2026-11-29-instance-path-notes",
        "ce6017e6483b873f745d6da81365524a86f3f5c2b9b2d59788fbe20e10c004e3",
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

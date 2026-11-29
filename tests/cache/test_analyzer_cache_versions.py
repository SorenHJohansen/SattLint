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
        "2026-11-29-mapping-request",
        "cff204c7f5ea6c603cc8a309f7031ba879e0a722c8a70a84f3d8271215bff84c",
    ),
    "comment-code": (
        "2026-11-29-wave4b",
        "4b18147b5e2a52d864eac05f57dca84b8f24f096ba90b3fcf04e1e872aef95cd",
    ),
    "cyclomatic-complexity": (
        "2026-11-29-mapping-request",
        "875add5295f83bf496306ad9354121bb30d732e91cb66caedde81956c4645cb3",
    ),
    "dataflow": (
        "2026-11-29-mapping-request",
        "6e02e3f9b30ff95fcde253429abf6bfad061aeee110b02b11c3223c411e97a17",
    ),
    "datatype-fields": (
        "2026-11-29-mapping-request",
        "ee74c1b09ce281eeb4361b3025c7ebba73f7eebbff00cd4b31625ac3e1c95438",
    ),
    "icf": (
        "2026-11-29-wave6-icf-budget",
        "33b82eb459aa1c880743b959a8006cfdac621ecd97a8d006515a92ec34caec23",
    ),
    "library-contracts": (
        "2026-11-29-identity",
        "95f9e5901277f9cbde3c0398a829e47491e82ae049b504eb1ac72cad6b2be0b3",
    ),
    "module-layout": (
        "2026-11-29-mapping-request",
        "b694943953ffbed8f0a0991e968b23ec08a879f4edf786bcb6578d1ef39b7f06",
    ),
    "moduletype-usage": (
        "2026-11-29-mapping-request",
        "035de3e234d5758dbac37118fb7f3bbc0af4dfe12255052c1d15a8224c36555a",
    ),
    "picture-display-paths": (
        "2026-11-25-stable-string-pass",
        "9b4d396a8c9da6b718f13ca1f643ec75f1f336a1ce0d252e0c2971ec0b97ba1c",
    ),
    "same-cycle": (
        "2026-11-29-mapping-request",
        "1c4d3a511c4ded948b906bf4153bf5cbc19a2b3ad2cc0d3693278806a2a8fa71",
    ),
    "sfc": (
        "2026-11-29-mapping-request",
        "6bc4dde2f7bccd43ff3f044c612fc2c83428856f44d3bb34e065bd13d0416668",
    ),
    "string-capacity": (
        "2026-11-29-mapping-request",
        "60aab530e00e31c7a687e0a4b7945945b3271f2efd8d39342649cc3486a3f1a5",
    ),
    "string-style": (
        "2026-11-29-mapping-request",
        "60aab530e00e31c7a687e0a4b7945945b3271f2efd8d39342649cc3486a3f1a5",
    ),
    "variables": (
        "2026-11-29-mapping-request",
        "47c4f453319a267100edf006386bf3d26c7925be3dc146a19e6e1af574b915d9",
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

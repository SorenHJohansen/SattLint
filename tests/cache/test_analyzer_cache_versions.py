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
        "2026-12-21-parser-adoption-plugins",
        "fae7e13499b44edf054f938b056ba41180c4c5cc5f753ac3c797ac2abe55728c",
    ),
    "comment-code": (
        "2026-12-21-parser-adoption-plugins",
        "9596dba79f121102ad141db96a507fcb19abeb994a60f9be1fa9ae671b09446a",
    ),
    "cyclomatic-complexity": (
        "2026-12-21-parser-adoption-plugins",
        "6568637e12bc40137fad4e36d6267f3eca7145ca220a19bba0f508cbd91b9dca",
    ),
    "dataflow": (
        "2026-12-21-parser-adoption-plugins",
        "33091824b5823123cb79c2a9176a43669520c8836da1d78e9a6ec39db46163b7",
    ),
    "datatype-fields": (
        "2026-12-21-parser-adoption-plugins",
        "7951febdf02e4c5ac6dccc190df5d7ff98d03f85b350730bd804c00b6df92437",
    ),
    "icf": (
        "2026-12-21-parser-adoption-plugins",
        "fdb750c02bea3c10a5c1151f9c204f35dfc52978c728b5115a280a52d7815ed5",
    ),
    "library-contracts": (
        "2026-12-21-parser-adoption-plugins",
        "6d8c39a8fce1a14bc62b92e6708a35c01fa53c5338d989c6311711c25395f531",
    ),
    "module-layout": (
        "2026-12-21-parser-adoption-plugins",
        "0bc194621c0788506b3297139473c08c6cacfd5d3d50d46a2ee7a0f26b98e6e6",
    ),
    "moduletype-usage": (
        "2026-12-21-parser-adoption-plugins",
        "ddb2a87903c8953253ec3c72a49292db9481c09a7f56104cf3f8b53d5193db03",
    ),
    "picture-display-paths": (
        "2026-12-21-parser-adoption-plugins",
        "719c51720a592658ac2440d7f48cc597cd6e2c2bcdfd4025829790dd1714db85",
    ),
    "same-cycle": (
        "2026-12-21-parser-adoption-plugins",
        "42b0414714c9337736215914c7d4f5b4cef7a632a98cb672cc6d9ef8165f0fc8",
    ),
    "sfc": (
        "2026-12-21-parser-adoption-plugins",
        "cdbfc21ffd4f7be257cca8e8085f132467bc2561e0a4081b6f53093ed36f71d5",
    ),
    "string-capacity": (
        "2026-12-21-parser-adoption-plugins",
        "54cfe83affb1d889532ae274160342b6ac879550514524ea53812cf0ff9f32f7",
    ),
    "string-style": (
        "2026-12-21-parser-adoption-plugins",
        "54cfe83affb1d889532ae274160342b6ac879550514524ea53812cf0ff9f32f7",
    ),
    "variables": (
        "2026-12-21-parser-adoption-plugins",
        "affcae9b9e17fed27b77329d7aa3f0ed343aa18cdc0c64c55251e6234860f522",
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

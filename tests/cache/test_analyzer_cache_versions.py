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
        "framework/_cache_metadata.py",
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
        "2026-12-26-contract-scope-batch-1",
        "a140cf2e40bf22fbb9bf4d023a590c6acec863ee861780236ff07340d2747d3b",
    ),
    "comment-code": (
        "2026-12-26-comment-code-ast-1",
        "90b866590a3e19a1f99a79e7172179821487aa6ac1baeece154e5a9bf1cc00fe",
    ),
    "cyclomatic-complexity": (
        "2026-12-25-analyzer-metadata-1",
        "c760568125ba087bfffeaf0be63857b8dcd1fcfb1bff02c99f51ccaa1464fda0",
    ),
    "dataflow": (
        "2026-12-26-dataflow-partition-1",
        "ea3e220a6fb922b1e6a6e2b3aebac83e0faff6df7ac219996a9751296a006ec9",
    ),
    "datatype-fields": (
        "2026-12-25-analyzer-metadata-1",
        "88c489a678823171b72d117a8ee61113c78d46e71c291e0c57bfa81457d503ef",
    ),
    "icf": (
        "2026-12-25-analyzer-metadata-1",
        "55148f2d5755a7f8097bd9c2aeaab65e97c69556ccc052c066394c03984aec3a",
    ),
    "library-contracts": (
        "2026-12-26-contract-scope-batch-1",
        "716713428ed36345f137199bcad2786ede6d83ec392490027a7ea440fe1b2c02",
    ),
    "module-layout": (
        "2026-12-25-analyzer-metadata-1",
        "41659010f96a8759396e1bdac959f09e16f4fd29a4d6bcf4b67ad79d050a1a36",
    ),
    "moduletype-usage": (
        "2026-12-25-analyzer-metadata-1",
        "5fcb74727bf648b1f0238e0f6898608fa4a5c049271f94e052bc99998670ffe5",
    ),
    "picture-display-paths": (
        "2026-12-25-analyzer-metadata-1",
        "9d1b53185fde7cfc219d1c2c3cac33790d01080ba833484a7a6306e6ba0cf788",
    ),
    "same-cycle": (
        "2026-12-25-analyzer-metadata-1",
        "106eef376702fa42c9391c2f714492546f6f09f7e2dfd4f33994420754c67598",
    ),
    "sfc": (
        "2026-12-25-analyzer-metadata-1",
        "f2ac10563e0b665eae660f14ea63c8814380bcf157b9a873eb095d5b6a65d939",
    ),
    "string-capacity": (
        "2026-12-25-analyzer-metadata-1",
        "e261aa2e1b7f2c753e1ef3935f6d27a1a6d338c8f00638a9924041b11f74bea0",
    ),
    "string-style": (
        "2026-12-25-analyzer-metadata-1",
        "e261aa2e1b7f2c753e1ef3935f6d27a1a6d338c8f00638a9924041b11f74bea0",
    ),
    "variables": (
        "2026-12-25-analyzer-metadata-1",
        "aa418dcabc136eae7f78b3de1db2ceb5cf014d113055f64d56628ea9b5034c9f",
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

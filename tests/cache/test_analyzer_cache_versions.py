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
        "2026-12-22-parser-adoption-plugins-4",
        "bae3ce5352ad4af42dfe8f4651c3bb4519cf0feb64fb7e67030243326d48802c",
    ),
    "comment-code": (
        "2026-12-22-parser-adoption-plugins-4",
        "153c47f840fd5b9f77fd1d7d3dd9748bbe28d47d1af60594b5195df7c5db10e1",
    ),
    "cyclomatic-complexity": (
        "2026-12-22-parser-adoption-plugins-4",
        "52dc6f5e67627917fdd5e52a963e0ab96b330619e9b1c52d0d1ba129f1e20684",
    ),
    "dataflow": (
        "2026-12-22-parser-adoption-plugins-4",
        "8b233d374ce7c186baff5b20ed1e59baa5683c3b86b6e8e7fea1ccd3cb583ef2",
    ),
    "datatype-fields": (
        "2026-12-22-parser-adoption-plugins-4",
        "b0e23c7aa62e6422ffd2565609da3157dd2a36212a4b6ca7033e3f022dbd0071",
    ),
    "icf": (
        "2026-12-22-parser-adoption-plugins-4",
        "cdaa7d4ac52371e52144669d4e71a54c11710795ee9b51be21986b10b9bcc973",
    ),
    "library-contracts": (
        "2026-12-22-parser-adoption-plugins-4",
        "45366f66fedec493441cca34dc4850048b3f091828d74d5fac45c2899b61c13a",
    ),
    "module-layout": (
        "2026-12-22-parser-adoption-plugins-4",
        "bda37242365b7ab1213b88277ac4d334a5d0d53fc8db1fb53a5a8fef33dec292",
    ),
    "moduletype-usage": (
        "2026-12-22-parser-adoption-plugins-4",
        "905f7c1fb269070a8cc63f82ea6c5f53ae8012103ad7ca836365bc481e9ba239",
    ),
    "picture-display-paths": (
        "2026-12-22-parser-adoption-plugins-4",
        "5d28b22e835997f0e48643556ae42e3ba1ddb75936ca7b13b9d6d9d5561b117a",
    ),
    "same-cycle": (
        "2026-12-22-parser-adoption-plugins-4",
        "79f571caeb6b44d2f1358445ae9e47eb504e59cee2c622f00cda2686fab13bcf",
    ),
    "sfc": (
        "2026-12-22-parser-adoption-plugins-4",
        "eef274774e621e7faf3ca88fd7357179906d6752b706263989d2d4ce10edf10b",
    ),
    "string-capacity": (
        "2026-12-22-parser-adoption-plugins-4",
        "fa68079ad3fb5a08f23323d98e6bad8d6e271bf389463a7e91d9c25f179146df",
    ),
    "string-style": (
        "2026-12-22-parser-adoption-plugins-4",
        "fa68079ad3fb5a08f23323d98e6bad8d6e271bf389463a7e91d9c25f179146df",
    ),
    "variables": (
        "2026-12-22-parser-adoption-plugins-4",
        "c64bf7692cd8f4833dc31be95f7b72d4fd547874125e4f87825e99bb16fb04d4",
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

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
        "2026-12-18-performance-2",
        "93cf5e91567fdb3f7807f4b2d9f1138a71fe03fc4c472f7a3d416b44c317b12e",
    ),
    "comment-code": (
        "2026-12-18-performance-2",
        "d6362982b09ab3e981e1731a856758e1941b7ef9ec65c8b8326b5c7b1678953d",
    ),
    "cyclomatic-complexity": (
        "2026-12-18-performance-2",
        "85999d01763fde05bd312cbd27cffe55a18777007cf86645b5a652f3d1b01bb5",
    ),
    "dataflow": (
        "2026-12-18-performance-2",
        "4ff53c50a08f23a0b1f62a8df2f19e3cf5b8a38ea69350c41765d50e08de6f82",
    ),
    "datatype-fields": (
        "2026-12-18-performance-2",
        "3a216012407d4fa67e0368a598b2d01bb48a97ed776f013d946f35a63ed22df8",
    ),
    "icf": (
        "2026-12-18-performance-2",
        "9c3e15f312e29d0ad32200acb900176f6707acbb10113b3004d71ff3327ae549",
    ),
    "library-contracts": (
        "2026-12-18-performance-2",
        "78a65b189153953dcabc75d04f96e4681695cd44df7cbf7da3a9a17d4b184590",
    ),
    "module-layout": (
        "2026-12-18-performance-2",
        "75327e12a6260c537a4939059e03f96fb69238a54accece45be8e3586f8bada2",
    ),
    "moduletype-usage": (
        "2026-12-18-performance-2",
        "e90a9a3ac724cf21e22068816e35b6ff76a85b04bba258f625ec533adb73bc8a",
    ),
    "picture-display-paths": (
        "2026-12-18-performance-2",
        "668ab2021cbe32d6b0c7a5c32eb9a13216e89e65ea99e82bec215ef7ba3a410a",
    ),
    "same-cycle": (
        "2026-12-18-performance-2",
        "12cffb741243ba4f00cb515647219b5b1020b4795dd523b2ed2e5a503752dfbc",
    ),
    "sfc": (
        "2026-12-18-performance-2",
        "89a799c09570086b68d51f03938c3e3dfb46558e2730a5bb61499be6773c362f",
    ),
    "string-capacity": (
        "2026-12-18-performance-2",
        "23bcdac489214ee0186bd0710dc96c903d5640427820f73ede9d9e04a45c82cd",
    ),
    "string-style": (
        "2026-12-18-performance-2",
        "23bcdac489214ee0186bd0710dc96c903d5640427820f73ede9d9e04a45c82cd",
    ),
    "variables": (
        "2026-12-18-performance-2",
        "6da8464087b0ad48cd867e2950c1882614da801f3345f99b8b53e11764744057",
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

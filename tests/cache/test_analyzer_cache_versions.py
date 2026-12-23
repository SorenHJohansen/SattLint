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
        "2026-12-23-parser-contracts-1",
        "0bce000579161007b6dfa46a5bfb6c5347e126560b33764796c6a9de44b96997",
    ),
    "comment-code": (
        "2026-12-23-project-state-1",
        "8ff82ce69e437488ca5a7719bad143fdaee3a379027fa824d518702b47ca4ec3",
    ),
    "cyclomatic-complexity": (
        "2026-12-23-project-state-1",
        "197d2d3057fe94e8d8f64a1a127f6a42e17ea336984227fcb605b9020b27a6e9",
    ),
    "dataflow": (
        "2026-12-23-project-state-1",
        "d032ceacd0e503a21d3b2c44dbf04e46739d97aca2c487d1bcbdb19f75432fdb",
    ),
    "datatype-fields": (
        "2026-12-23-project-state-1",
        "01e5ae9769ec1c9471dd923650fe4fc8ab471c4ab0e21985c9dc4e4df6616f1a",
    ),
    "icf": (
        "2026-12-23-project-state-1",
        "28415d3d321a15034fd24ffb41184cf7f14bbaaab2c7678aedc101fede1187f9",
    ),
    "library-contracts": (
        "2026-12-23-parser-contracts-1",
        "2fa2f6e932930277b2e87cab5d630f4b84fd24e509b6858bbb1e7875ec6cef92",
    ),
    "module-layout": (
        "2026-12-23-project-state-1",
        "68de47ef93016f0971bf9c5655bffa436d87be9fed180a25e7a261521b7e388f",
    ),
    "moduletype-usage": (
        "2026-12-23-project-state-1",
        "ecfc6ba6c5b707823dba14e22346c3f18b634f6f12b8d0c1169dc3cfe85a50c9",
    ),
    "picture-display-paths": (
        "2026-12-23-project-state-1",
        "2c6cb8f13c1a3c2595dc901ce6904c2989b8f56dbb86f80ea7286a3b493dcac7",
    ),
    "same-cycle": (
        "2026-12-23-project-state-1",
        "358b74e792dd4ab6c9ce65e5a3dc352d73ef86d3ac1ab764757838c3118e4864",
    ),
    "sfc": (
        "2026-12-23-project-state-1",
        "4fff7bdabec29d87cb3f1f3878c14e3a047bb0174bb66d8fdd91c017b139759f",
    ),
    "string-capacity": (
        "2026-12-23-project-state-1",
        "bf14e10db2349430af5ba54483f40d18ec3f677fdd30384783111e557b5fd3cb",
    ),
    "string-style": (
        "2026-12-23-project-state-1",
        "bf14e10db2349430af5ba54483f40d18ec3f677fdd30384783111e557b5fd3cb",
    ),
    "variables": (
        "2026-12-23-project-state-1",
        "4320b050502e792860fbe4661f1d88f7069e6603f76bb3e27eb034280c0c2e6d",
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

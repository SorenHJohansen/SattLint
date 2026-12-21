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
        "2026-12-18-plugins-2",
        "232458409efc874414ab9326469f6aefd96c505420ba7889e05561d9e5226494",
    ),
    "comment-code": (
        "2026-12-18-plugins-2",
        "5f9d2d90443c21e7fb257c0873a4d270301b6fa632a585a36d41b61a2f3c6bd8",
    ),
    "cyclomatic-complexity": (
        "2026-12-18-plugins-2",
        "98e9b81c680ab6f1f0451633339848acc5c0f618172d00b5db53bba1bda378b3",
    ),
    "dataflow": (
        "2026-12-18-plugins-2",
        "510bb7ed5576b51ff924d0ab199675f4798449a1bf77d7aa482b5ed0e25262a9",
    ),
    "datatype-fields": (
        "2026-12-18-plugins-2",
        "026ee38cbd2b1a75cea6550a3c1adef3d40dd62fab2fac2e4e68e836294c14d1",
    ),
    "icf": (
        "2026-12-18-plugins-2",
        "de7ad1a33c76026d17da31ccd55c2ea6b4010d948ff575d4836a6c7546c8880c",
    ),
    "library-contracts": (
        "2026-12-18-plugins-2",
        "ee0900452ee2f17c937cd3393c8273a2018d1b46022e2c4727e753a745925330",
    ),
    "module-layout": (
        "2026-12-18-plugins-2",
        "7b35a394b74c6cbea8cc7839047c8aec5569bc5bea75a9d2c05dc6b73400afb0",
    ),
    "moduletype-usage": (
        "2026-12-18-plugins-2",
        "5db76107e2f9f4c580b04195630112c0f94564315cbe67c7d208ecaf20900604",
    ),
    "picture-display-paths": (
        "2026-12-18-plugins-2",
        "dde4bf05930f580c7581ff6878802962554e1ee1414d73682ac930b761739c85",
    ),
    "same-cycle": (
        "2026-12-18-plugins-2",
        "5119563262fe5cb870777d1866c1a4d501976710b960082a78170f2ffedf991e",
    ),
    "sfc": (
        "2026-12-18-plugins-2",
        "fae0e32d2eacfe5ce8b560efa62df1d8e7180a23879109184588912c9c432f99",
    ),
    "string-capacity": (
        "2026-12-18-plugins-2",
        "5ce5fad8c1d5cf0f76ae872b0dc0f84388ffb59e955c24c2731f0b1e1cd61057",
    ),
    "string-style": (
        "2026-12-18-plugins-2",
        "5ce5fad8c1d5cf0f76ae872b0dc0f84388ffb59e955c24c2731f0b1e1cd61057",
    ),
    "variables": (
        "2026-12-18-plugins-2",
        "4382622f2fba2282c2ce4ee07b1ae205210149bf4476eedc8135f9546349dd06",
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

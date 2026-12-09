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
        "2026-12-09-design-signal",
        "a69dbc79c433fdd3c20c6d59088ae56c8ac3112adcbfefb705bceb0f9cda0586",
    ),
    "comment-code": (
        "2026-12-09-design-signal",
        "3bedab926f9e49d65d816ad8c9026443be19fbfb2a1ec5733078046d9db01296",
    ),
    "cyclomatic-complexity": (
        "2026-12-09-design-signal",
        "b8789a633b336d2617556b7b06134989479379915e21f7d036209c1054f5687e",
    ),
    "dataflow": (
        "2026-12-09-design-signal",
        "6199a3c56d20ae2e371541b0ce6b6141deb98d713c4afbe298d720dc60bf918d",
    ),
    "datatype-fields": (
        "2026-12-09-design-signal",
        "3740a0def3b02df91de4dfcff9866135674287350e01c134a355601bc3db5bf1",
    ),
    "icf": (
        "2026-12-09-design-signal",
        "9e7cba9613bc644978a5780e74dca4be1ef1c81bbbb173cf4644c933bce8fd13",
    ),
    "library-contracts": (
        "2026-12-09-design-signal",
        "ac819b79ca836ab1ef454d31d7db8a4d364831082da5b255e98873fc01a85de7",
    ),
    "module-layout": (
        "2026-12-09-design-signal",
        "03889380d1684d4eab35183b78b89d89f6af45a64724af07afc314713e304bb5",
    ),
    "moduletype-usage": (
        "2026-12-09-design-signal",
        "8d56c4d8be1d0fb3b10817383491e96fd728b765e24653557ba532cf3ae1ef2f",
    ),
    "picture-display-paths": (
        "2026-12-09-design-signal",
        "37bf7989da1f88e169f819f30e9d7118539404d1b26bca76da7b1330e63cc988",
    ),
    "same-cycle": (
        "2026-12-09-design-signal",
        "e0c3264dc6a78b8ab9666787b478d3b689bda88de13aa9670cf474bac230a9cd",
    ),
    "sfc": (
        "2026-12-09-design-signal",
        "dbfcf0e6d5710a87378fadc5a1d0b92ba3061f3d3c1f0ee287580468cf943485",
    ),
    "string-capacity": (
        "2026-12-09-design-signal",
        "4ac4e44f6e0dea8eb934438389a916f3379c92e2eb4e26d2af88f7eed44d233e",
    ),
    "string-style": (
        "2026-12-09-design-signal",
        "4ac4e44f6e0dea8eb934438389a916f3379c92e2eb4e26d2af88f7eed44d233e",
    ),
    "variables": (
        "2026-12-09-design-signal",
        "4f22ff6efe6315bebb79827bbddf57b45b24c2be9a79713bd33690597e1c5de2",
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

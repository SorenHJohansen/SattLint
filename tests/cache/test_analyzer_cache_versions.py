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
        "2026-12-21-parser-adoption-plugins-2",
        "459aa135388e936f23eab506311e8a47c68d1e73519fc24e3c73b719785fe816",
    ),
    "comment-code": (
        "2026-12-21-parser-adoption-plugins-2",
        "84383b05e5395e18de42cd525c4eb8d3e6fb9cd048c19e5555d67ac341779a1e",
    ),
    "cyclomatic-complexity": (
        "2026-12-21-parser-adoption-plugins-2",
        "4e9b83593a36a0889cc99d27f555cab8dea9179433867759821a9ef5e7770d87",
    ),
    "dataflow": (
        "2026-12-21-parser-adoption-plugins-2",
        "e03e594d301bcbc08c2b5ee2829fa1674219789ebd1a18c914c93fba3ad8ef9e",
    ),
    "datatype-fields": (
        "2026-12-21-parser-adoption-plugins-2",
        "e4cfc25adbfe46de54c004dde46323fdb6c6607bfc29ee0e55828601865f2fdc",
    ),
    "icf": (
        "2026-12-21-parser-adoption-plugins-2",
        "308a12dddfd5d06c04b9e254b706e7a1ee0ec1ae622ec502e93e3b34f5e93997",
    ),
    "library-contracts": (
        "2026-12-21-parser-adoption-plugins-2",
        "912a0b0fb98ffdc5eba54e8817de8e0b2401bb8dd8e77b9be5a7e04e1ed96678",
    ),
    "module-layout": (
        "2026-12-21-parser-adoption-plugins-2",
        "d1847d2e0df51d9ffd2bd2591ebb52d8be6a98ceda445281549076c2e39692c0",
    ),
    "moduletype-usage": (
        "2026-12-21-parser-adoption-plugins-2",
        "cdf57e53b2e2673cc6863f96138e0fc382c575fd44cfb0e33ad74b41eba571c0",
    ),
    "picture-display-paths": (
        "2026-12-21-parser-adoption-plugins-2",
        "c4bdc3a04095603b783134809dd2d6cfb32240e7411ec2e37ec045e2ce393405",
    ),
    "same-cycle": (
        "2026-12-21-parser-adoption-plugins-2",
        "790f1f3dd5f26095bc08f3f89aadea975fd3238565e4232d2346b2df07210c6f",
    ),
    "sfc": (
        "2026-12-21-parser-adoption-plugins-2",
        "ec548eb8578a6fa19e9c7ba9ce245b584c814f6fb0637a78b3c3213cf747858b",
    ),
    "string-capacity": (
        "2026-12-21-parser-adoption-plugins-2",
        "e7c53776bea02e7e69d6440b139600d51c9b98c1941afed37283365c2061d0ae",
    ),
    "string-style": (
        "2026-12-21-parser-adoption-plugins-2",
        "e7c53776bea02e7e69d6440b139600d51c9b98c1941afed37283365c2061d0ae",
    ),
    "variables": (
        "2026-12-21-parser-adoption-plugins-2",
        "a69f26356694686aa5e4d433d521be4ad408cf32c7f51fa3694516abf583aa69",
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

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
        "2026-12-21-parser-adoption",
        "891d5afedfc5f3ebc482aced8a54c5563d5b04fbe8134bb71e70b75f754debf8",
    ),
    "comment-code": (
        "2026-12-21-parser-adoption",
        "d89c3bdfa6e3276b85a4c15e11ceb09220683b7d0e53a8fe79f518a213bb9489",
    ),
    "cyclomatic-complexity": (
        "2026-12-21-parser-adoption",
        "7f92e09caac767eb744fef4af535cc9606e0d4151f262ae82b3b0a46956fcb52",
    ),
    "dataflow": (
        "2026-12-21-parser-adoption",
        "ae452473d1c97ed3f594bff75f3bdc3b3b65c68b33d7c6c0c785e68f8fb64a76",
    ),
    "datatype-fields": (
        "2026-12-21-parser-adoption",
        "1cdda5b21047fa2c08ebc7beda2c433fdc0d2a192f1fbd8a8e0a8c38e8edc1c9",
    ),
    "icf": (
        "2026-12-21-parser-adoption",
        "aca5c74424429f20a539e5366e980a6f7490f5851e8db2dab715f2fa14702cc1",
    ),
    "library-contracts": (
        "2026-12-21-parser-adoption",
        "a24c74f87cef23d1fe05fb5be73b18ad0c863880061a0c468436f84584f8ed96",
    ),
    "module-layout": (
        "2026-12-21-parser-adoption",
        "16dbbe29bc592bda268ca7ea3a0fb16438bd26afb863e27fecfda6834cecf513",
    ),
    "moduletype-usage": (
        "2026-12-21-parser-adoption",
        "36b1ab5756975ab1c5292afe83bf1619e6e350f452f0fa073d298d56d81fc438",
    ),
    "picture-display-paths": (
        "2026-12-21-parser-adoption",
        "0a5f399e8db621a2a021f5e322475d6f3dba4115f95e0cd2b11beeb5ae58f39f",
    ),
    "same-cycle": (
        "2026-12-21-parser-adoption",
        "d39bcbf5f701c12263169a0a53843604f6750b17bdcafc3ea96d368c1cd6f9ca",
    ),
    "sfc": (
        "2026-12-21-parser-adoption",
        "df3e1633190e84a05b88e3697f432b00ca4d32ff1c8893164734ab95dbb52eac",
    ),
    "string-capacity": (
        "2026-12-21-parser-adoption",
        "88dff37941815eb2f35de5cb1ff76f2696478d36e03973683485f313af46ca9a",
    ),
    "string-style": (
        "2026-12-21-parser-adoption",
        "88dff37941815eb2f35de5cb1ff76f2696478d36e03973683485f313af46ca9a",
    ),
    "variables": (
        "2026-12-21-parser-adoption",
        "adc3dd17dd814be4c4cf1f0aab1e634df78c5b8543815e986c509570b785022a",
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

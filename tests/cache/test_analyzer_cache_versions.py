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
        "2026-12-02-object-narrowing",
        "4df7a9df3f76a6da57ba15d3c9140477c2d2aa309c978b817d8d65978799e987",
    ),
    "comment-code": (
        "2026-12-02-object-narrowing",
        "af4187813cbdff67b4014f7e8172a7684e683c5ae53cc0a7ce7a10e520e51336",
    ),
    "cyclomatic-complexity": (
        "2026-12-02-object-narrowing",
        "2fde5f5393f342b8e0ba9df07906b891b84526c1c74d0eac822666999d243a66",
    ),
    "dataflow": (
        "2026-12-07-multisite-removed",
        "b5ff9da4a8115eef73d95dc3c5bfadbf362aea716ff8878e986cafb8b5b346ba",
    ),
    "datatype-fields": (
        "2026-12-02-object-narrowing",
        "db900f3710226e4183fdc024e2696ae735390f5c210886ef04322122473d1b54",
    ),
    "icf": (
        "2026-12-02-object-narrowing",
        "dabac78d28972dc1d2241720d5cca039b44791fce14658c969bb750d7fba92a9",
    ),
    "library-contracts": (
        "2026-12-02-object-narrowing",
        "4f423f119ce19335d19e3925fb4ec9055d83082892a59da8aa17a904513e25d0",
    ),
    "module-layout": (
        "2026-12-02-object-narrowing",
        "3973be3bad5a06d191f878497887e20edf82e1c27693a2d2f6326855967c92a5",
    ),
    "moduletype-usage": (
        "2026-12-02-object-narrowing",
        "3a59ac536e16d009596ef0ebedab9a9316c95a9c270226b559bacb7c5539f87a",
    ),
    "picture-display-paths": (
        "2026-12-07-private-runtime-tree",
        "a459adc6e4375037a9381542ba7826caab6dde341267f3231f450c66fdd15e03",
    ),
    "same-cycle": (
        "2026-12-07-multisite-removed",
        "b8e1bc7fa66460cc79030131082209e3167af9bef26288c0f163a15d1637feb9",
    ),
    "sfc": (
        "2026-12-02-sfc-compare-guards",
        "8ca546bf5c228a6cb159a3005a27882fcb5d13241b636419a20dded3675e513b",
    ),
    "string-capacity": (
        "2026-12-02-object-narrowing",
        "4e4a4d225b0b9288a2ea92fdcbc460c694e8896043e86d738418281b80f9cfc6",
    ),
    "string-style": (
        "2026-12-02-object-narrowing",
        "4e4a4d225b0b9288a2ea92fdcbc460c694e8896043e86d738418281b80f9cfc6",
    ),
    "variables": (
        "2026-12-07-magic-number-exemptions",
        "fb54b014e90f627d81291db8ac526fc2af635a5ebc80361712f862e4df7fe7d6",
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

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
        "2026-12-08-concise-fan-in-out",
        "8771010d9c0f9817008deddbcaf85538333e204fd2bbb7b9775bb39138a7fc21",
    ),
    "comment-code": (
        "2026-12-08-concise-fan-in-out",
        "3ffeea01cba9270977b6163a0de30f71e7112111d75e6b74382281e8eaa3b352",
    ),
    "cyclomatic-complexity": (
        "2026-12-08-concise-fan-in-out",
        "f7655e8dd3f837448ac54239334aff8024cd75f464b70fb196606e14e028ac2a",
    ),
    "dataflow": (
        "2026-12-08-concise-fan-in-out",
        "c74fd67d94682f8fe3d575c13368ff1f974bc8840673b6686c4fb284e86b5aac",
    ),
    "datatype-fields": (
        "2026-12-08-concise-fan-in-out",
        "4c2ead366a9c871557565cd404440682170daca926df267b91e74442b272c40d",
    ),
    "icf": (
        "2026-12-08-concise-fan-in-out",
        "da7cbf59a94e5cc66c5b9996065bfbafe414878e376e6108c7f0a34797dcc6aa",
    ),
    "library-contracts": (
        "2026-12-08-concise-fan-in-out",
        "f79512737a3d441948fc34b9ddd5c860a5403c641714f4b0eb728882b8adf4e6",
    ),
    "module-layout": (
        "2026-12-08-concise-fan-in-out",
        "db78eb8cc34cbf267bd4884152d0bdab1c74642330ef83bce69bddd9608d522f",
    ),
    "moduletype-usage": (
        "2026-12-08-concise-fan-in-out",
        "6993e8411c2d17228e68dcf9102fefba9d4f675ff4540b29d05097ea32b7b551",
    ),
    "picture-display-paths": (
        "2026-12-08-concise-fan-in-out",
        "a891586ae07dbf1090c057e5164e1c2e14c3b6722c0ccbf02f6ef4d477b9d905",
    ),
    "same-cycle": (
        "2026-12-08-concise-fan-in-out",
        "532a5fd7f8782c78e04cf6213e1339810e595a1a2155ccd79fbac8af1136e344",
    ),
    "sfc": (
        "2026-12-08-concise-fan-in-out",
        "5312ab7ffbe73e0f3fe4a389057564a766957292f90bd2d4cd93f71533db626a",
    ),
    "string-capacity": (
        "2026-12-08-concise-fan-in-out",
        "916b6330fbb2e8ce902cae53ab2d21f2ef634f55ae14174b9c0604962065d0ec",
    ),
    "string-style": (
        "2026-12-08-concise-fan-in-out",
        "916b6330fbb2e8ce902cae53ab2d21f2ef634f55ae14174b9c0604962065d0ec",
    ),
    "variables": (
        "2026-12-08-concise-fan-in-out",
        "568b4478a8c53fc06b091043b101670702061ef993dc6f92d1b9ac3696647644",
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

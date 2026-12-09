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
        "2026-12-09-findings-package",
        "7365a734987336152cc4d481831350811af2e069d901a2bc2c6afb9464a1c2c4",
    ),
    "comment-code": (
        "2026-12-09-findings-package",
        "08e9f8178414e7c328280391da9f71d1fd0b789146ebdf78e664056286e3ba51",
    ),
    "cyclomatic-complexity": (
        "2026-12-09-findings-package",
        "86747e8328a34b80f587d0d5b5a31daf8b2c48ea60bfb05f2f21759b5fe0538e",
    ),
    "dataflow": (
        "2026-12-09-findings-package",
        "8fc9a690884f9b8c8843dfa1cdb05134fa7a3e4b6d792a56b3d6afb71ab639ce",
    ),
    "datatype-fields": (
        "2026-12-09-findings-package",
        "2f8ed545859560926617ad3c1f8abe2c10704c929cb234bb3b6e496e7774bd6c",
    ),
    "icf": (
        "2026-12-09-findings-package",
        "4d99808c3fd7b4f7bb18c8cca9b228fe0cce2be97e1415b917679c0194c89aaf",
    ),
    "library-contracts": (
        "2026-12-09-findings-package",
        "3180785041f9218fbb3dc4ea636cef0f9da795ff284510a4a190ed416a48bb60",
    ),
    "module-layout": (
        "2026-12-09-findings-package",
        "9c26693e1c65869e84d2495b602ba9d6aac7479d301ae975d2e285f72a146aef",
    ),
    "moduletype-usage": (
        "2026-12-09-findings-package",
        "0adab6f4581f946e913588a58e9f3f360bcc34c6d63209bb94f2dc9d5c38a5f0",
    ),
    "picture-display-paths": (
        "2026-12-09-findings-package",
        "7aea284a65608bdc8819ee806e9919ee9ad607409eaadab85d8d2817a24443bd",
    ),
    "same-cycle": (
        "2026-12-09-findings-package",
        "513a3cc803c06592622c01a2315d5bbc3473cec43e8ea5380a875c39ec105532",
    ),
    "sfc": (
        "2026-12-09-findings-package",
        "5c9bf6ae61921e471b0c340e9c0e76ddd4c8e0c824120feb8b0992291abf92f0",
    ),
    "string-capacity": (
        "2026-12-09-findings-package",
        "fdbe47a313df8061697850df6670d960fade2dde8db4906bbda6bb5191272bb3",
    ),
    "string-style": (
        "2026-12-09-findings-package",
        "fdbe47a313df8061697850df6670d960fade2dde8db4906bbda6bb5191272bb3",
    ),
    "variables": (
        "2026-12-09-findings-package",
        "d93ba3546202d6c49045ff433540a2598d3cf11419c9240378c06eb0616d9db7",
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

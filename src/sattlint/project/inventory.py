"""Read-only parser root inventory helpers shared by SattLint discovery seams.

SattLint still owns which configured roots are searched and in what order; the
parser's ``SourceIndex`` performs the one-level directory listings and exposes
their metadata. These helpers reuse an active parser session's inventory when
one is supplied and otherwise open a short-lived parser session, so callers
never walk configured roots with their own ``iterdir`` passes.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from ..parser_api import (
    InventoryFile,
    LoadMode,
    ProjectLoadError,
    ProjectLoadSession,
    RootInventory,
)
from ..utils.root_order import ordered_roots


def configured_source_roots(cfg: Mapping[str, object]) -> tuple[Path, ...]:
    """Configured source roots in the loader's search order, without shadowed roots."""
    other_dirs = cfg.get("other_lib_dirs") or ()
    if not isinstance(other_dirs, (list, tuple)):
        other_dirs = ()
    raw_roots: list[object] = [cfg.get("program_dir"), *other_dirs, cfg.get("ABB_lib_dir")]
    roots = [Path(text).expanduser() for raw_root in raw_roots if (text := str(raw_root or "").strip())]
    return ordered_roots(roots)


def load_mode_for_config(cfg: Mapping[str, object]) -> LoadMode:
    """The parser load mode the configured ``mode`` selects."""
    mode = str(cfg.get("mode", "official")).strip().casefold()
    return LoadMode.DRAFT if mode == "draft" else LoadMode.OFFICIAL


def _single_root_inventory(root: Path, mode: LoadMode) -> RootInventory | None:
    """Inventory one root, or answer ``None`` when the parser cannot open it."""
    try:
        session = ProjectLoadSession((root,), mode, strict=True)
    except (OSError, ProjectLoadError, ValueError):
        return None
    try:
        return session.inventory()
    except (OSError, ProjectLoadError):
        return None
    finally:
        session.close()


def _local_inventory(roots: tuple[Path, ...], mode: LoadMode) -> tuple[tuple[InventoryFile, ...], tuple[Path, ...]]:
    """Inventory readable roots, skipping roots the parser cannot open."""
    if not roots:
        return (), ()
    inventory: RootInventory | None = None
    try:
        session = ProjectLoadSession(roots, mode, strict=True)
    except (OSError, ProjectLoadError, ValueError):
        session = None
    if session is not None:
        try:
            inventory = session.inventory()
        except (OSError, ProjectLoadError):
            inventory = None
        finally:
            session.close()
        if inventory is not None:
            return inventory.files, inventory.roots
    files: list[InventoryFile] = []
    effective: list[Path] = []
    for root in roots:
        single = _single_root_inventory(root, mode)
        if single is None:
            continue
        files.extend(single.files)
        effective.extend(single.roots)
    return tuple(files), tuple(effective)


def collect_inventory_files(
    cfg: Mapping[str, object],
    *,
    session: ProjectLoadSession | None = None,
) -> tuple[tuple[InventoryFile, ...], tuple[Path, ...]]:
    """Inventory files and effective roots for *cfg*.

    An active session's inventory is reused so one root listing serves the
    whole run. A caller with no session gets a fresh short-lived inventory;
    configured roots that cannot be read contribute nothing here and stay the
    parser load's failure to report.
    """
    if session is not None:
        try:
            inventory = session.inventory()
            return inventory.files, inventory.roots
        except (OSError, ProjectLoadError):
            readable = tuple(root for root in session.roots if root.is_dir())
            return _local_inventory(readable, load_mode_for_config(cfg))
    roots = configured_source_roots(cfg)
    existing = tuple(root for root in roots if root.is_dir())
    return _local_inventory(existing, load_mode_for_config(cfg))

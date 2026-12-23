# pyright: reportPrivateUsage=false
"""Parser inventory helpers skip unreadable roots and skip invalid directories."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import cast

import pytest

from sattlint.parser_api import (
    FileMetadata,
    InventoryFile,
    LoadMode,
    ProjectLoadError,
    ProjectLoadSession,
    RootInventory,
    UnitIdentity,
)
from sattlint.project import inventory as inventory_module


def _inventory_file(root: Path, name: str) -> InventoryFile:
    return InventoryFile(
        root=root,
        path=root / name,
        name=name,
        extension=Path(name).suffix,
        artifact_kind=None,
        family=None,
        unit_identity=UnitIdentity(key=name.rsplit(".", 1)[0].casefold(), spelling=name.rsplit(".", 1)[0]),
        unit_name_valid=True,
        metadata=FileMetadata(size=4, mtime_ns=1, ctime_ns=1, mode=0o100644, device=1, inode=1),
    )


def _root_inventory(roots: tuple[Path, ...], files: tuple[InventoryFile, ...]) -> RootInventory:
    return RootInventory(roots=roots, files=files, collisions=())


def test_non_sequence_other_library_directories_are_ignored(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    abb = tmp_path / "abb"
    cfg = {
        "program_dir": str(programs),
        "other_lib_dirs": "not-a-list",
        "ABB_lib_dir": str(abb),
    }

    assert inventory_module.configured_source_roots(cfg) == (programs, abb)


def test_a_failed_whole_inventory_falls_back_to_each_readable_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    third = tmp_path / "third"
    closed: list[tuple[Path, ...]] = []

    class _FakeSession:
        def __init__(self, roots: tuple[Path, ...]) -> None:
            self.roots = roots

        def inventory(self) -> RootInventory:
            if self.roots == (second,):
                raise OSError("second root inventory failed")
            root = next(iter(self.roots))
            return _root_inventory((root,), (_inventory_file(root, "Only.s"),))

        def close(self) -> None:
            closed.append(self.roots)

    def fake_session(roots: Sequence[Path], mode: LoadMode, *, strict: bool) -> ProjectLoadSession:
        del mode, strict
        directories = tuple(roots)
        if len(directories) > 1:
            raise OSError("whole inventory cannot start")
        if directories == (first,):
            raise ValueError("first root invalid")
        return cast(ProjectLoadSession, _FakeSession(directories))

    monkeypatch.setattr(inventory_module, "ProjectLoadSession", fake_session)

    files, roots = inventory_module._local_inventory((first, second, third), LoadMode.DRAFT)

    assert [file.root for file in files] == [third]
    assert roots == (third,)
    assert closed == [(second,), (third,)]


def test_a_whole_inventory_error_falls_back_to_per_root_sessions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    closed: list[tuple[Path, ...]] = []

    class _FakeSession:
        def __init__(self, roots: tuple[Path, ...]) -> None:
            self.roots = roots

        def inventory(self) -> RootInventory:
            if len(self.roots) > 1:
                raise ProjectLoadError("all", "whole inventory failed")
            root = next(iter(self.roots))
            return _root_inventory((root,), (_inventory_file(root, "Only.s"),))

        def close(self) -> None:
            closed.append(self.roots)

    def fake_session(roots: Sequence[Path], mode: LoadMode, *, strict: bool) -> ProjectLoadSession:
        del mode, strict
        return cast(ProjectLoadSession, _FakeSession(tuple(roots)))

    monkeypatch.setattr(inventory_module, "ProjectLoadSession", fake_session)

    files, roots = inventory_module._local_inventory((first, second), LoadMode.OFFICIAL)

    assert [file.root for file in files] == [first, second]
    assert roots == (first, second)
    assert closed == [(first, second), (first,), (second,)]


def test_an_empty_root_list_has_no_inventory() -> None:
    assert inventory_module._local_inventory((), LoadMode.DRAFT) == ((), ())

"""The shared root ordering rule: real paths, one root per language name."""

from __future__ import annotations

from pathlib import Path

import pytest

from sattlint.utils.root_order import ordered_root_entries, ordered_roots


def _directory(root: Path, name: str) -> Path:
    directory = root / name
    directory.mkdir(parents=True)
    return directory


def test_a_repeated_path_is_kept_once(tmp_path: Path) -> None:
    root = _directory(tmp_path, "Libs")

    assert ordered_roots([root, root]) == (root,)


def test_a_symlink_to_an_earlier_root_is_dropped(tmp_path: Path) -> None:
    root = _directory(tmp_path, "Libs")
    alias = tmp_path / "Alias"
    alias.symlink_to(root, target_is_directory=True)

    assert ordered_roots([root, alias]) == (root,)


def test_a_later_root_with_the_same_directory_name_is_shadowed(tmp_path: Path) -> None:
    first = _directory(tmp_path / "first", "Libs")
    shadowed = _directory(tmp_path / "second", "Libs")

    assert ordered_roots([first, shadowed]) == (first,)


def test_directory_names_fold_by_language_identity(tmp_path: Path) -> None:
    library = _directory(tmp_path / "a", "Library")
    lower = _directory(tmp_path / "b", "library")
    street = _directory(tmp_path / "c", "Straße")
    upper = _directory(tmp_path / "d", "STRASSE")

    assert ordered_roots([library, lower, street, upper]) == (library, street, upper)


def test_named_entries_keep_their_kind_and_order(tmp_path: Path) -> None:
    programs = _directory(tmp_path / "a", "Programs")
    first_library = _directory(tmp_path / "b", "Libs")
    shadowed = _directory(tmp_path / "c", "libs")

    entries = (
        (programs, "program"),
        (first_library, "library"),
        (shadowed, "library"),
    )

    assert ordered_root_entries(entries) == ((programs, "program"), (first_library, "library"))


def test_empty_roots_keep_an_empty_order() -> None:
    assert ordered_roots([]) == ()


def test_unresolvable_root_keeps_the_written_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _directory(tmp_path, "Libs")

    def _fail_resolve(self: Path, strict: bool = False) -> Path:
        del self, strict
        raise RuntimeError("symlink loop")

    monkeypatch.setattr(Path, "resolve", _fail_resolve)

    assert ordered_roots([root]) == (root,)

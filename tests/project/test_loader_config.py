from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from sattlint.config.types import ConfigDict
from sattlint.project.loader_config import build_parser_binding
from sattlint.project.parser_adapter import find_code_path
from sattlint.project.targets import scan_project_targets


def _config(
    program_dir: object,
    *,
    abb_lib_dir: object = "",
    other_lib_dirs: tuple[object, ...] = (),
) -> ConfigDict:
    return cast(
        ConfigDict,
        {
            "program_dir": program_dir,
            "ABB_lib_dir": abb_lib_dir,
            "other_lib_dirs": list(other_lib_dirs),
            "mode": "official",
            "debug": False,
        },
    )


def test_blank_program_dir_adds_no_search_root(tmp_path: Path) -> None:
    library = tmp_path / "lib"
    library.mkdir()

    binding = build_parser_binding(_config("", abb_lib_dir=str(library)))

    assert binding.program_dir is None
    assert binding.roots == (library,)


def test_blank_abb_library_is_not_a_root(tmp_path: Path) -> None:
    binding = build_parser_binding(_config(str(tmp_path), abb_lib_dir="   "))

    assert binding.abb_lib_dir is None
    assert binding.roots == (tmp_path,)


def test_blank_other_library_entries_are_dropped(tmp_path: Path) -> None:
    first = tmp_path / "first"
    first.mkdir()

    binding = build_parser_binding(_config(str(tmp_path), other_lib_dirs=("", "   ", str(first))))

    assert binding.other_lib_dirs == (first,)


def test_path_objects_are_accepted(tmp_path: Path) -> None:
    library = tmp_path / "lib"

    binding = build_parser_binding(_config(tmp_path, abb_lib_dir=library))

    assert binding.program_dir == tmp_path
    assert binding.abb_lib_dir == library


def test_blank_program_dir_does_not_search_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = tmp_path / "lib"
    library.mkdir()
    library_body = library / "Main.x"
    library_body.write_text("library body", encoding="utf-8")
    working_directory = tmp_path / "cwd"
    working_directory.mkdir()
    (working_directory / "Main.x").write_text("working directory body", encoding="utf-8")
    monkeypatch.chdir(working_directory)

    binding = build_parser_binding(_config("", abb_lib_dir=str(library)))

    assert find_code_path(binding, "Main") == library_body


def _set_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def test_home_relative_roots_are_expanded_for_the_binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    library = home / "SattLine" / "Libraries"
    _set_home(monkeypatch, home)

    binding = build_parser_binding(
        _config("~/SattLine/Programs", abb_lib_dir="~/SattLine/ABB", other_lib_dirs=("~/SattLine/Libraries",))
    )

    assert binding.program_dir == home / "SattLine" / "Programs"
    assert binding.abb_lib_dir == home / "SattLine" / "ABB"
    assert binding.other_lib_dirs == (library,)


def test_home_relative_program_dir_resolves_the_targets_that_are_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    programs = home / "SattLine" / "Programs"
    program_path = programs / "Demo.x"
    program_path.parent.mkdir(parents=True)
    program_path.write_text("(* module *)\n", encoding="utf-8")
    _set_home(monkeypatch, home)
    cfg = _config("~/SattLine/Programs")

    binding = build_parser_binding(cfg)
    scan = scan_project_targets(cfg)

    assert [target.name for target in scan.targets] == ["Demo"]
    assert binding.program_dir == scan.targets[0].path.parent
    assert find_code_path(binding, "Demo") == program_path


def test_absolute_program_dir_is_left_unchanged(tmp_path: Path) -> None:
    binding = build_parser_binding(_config(tmp_path))

    assert binding.program_dir == tmp_path
    assert str(binding.program_dir) == str(tmp_path)


class _FspathValue:
    def __init__(self, value: Path) -> None:
        self._value = value

    def __fspath__(self) -> str:
        return str(self._value)


def test_an_fspath_program_directory_is_accepted(tmp_path: Path) -> None:
    binding = build_parser_binding(_config(_FspathValue(tmp_path)))

    assert binding.program_dir == tmp_path


def test_a_missing_optional_path_is_not_configured(tmp_path: Path) -> None:
    binding = build_parser_binding(_config(str(tmp_path), abb_lib_dir=None))

    assert binding.abb_lib_dir is None

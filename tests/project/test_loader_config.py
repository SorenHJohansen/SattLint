from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from sattlint.config.types import ConfigDict
from sattlint.project.loader_config import build_parser_binding
from sattlint.project.parser_adapter import find_code_path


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

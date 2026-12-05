"""The setup target preview follows the loader's root order and shadowing rule."""

from __future__ import annotations

from pathlib import Path

from sattlint import ui as app_textual
from sattlint.project.targets import scan_project_target_candidates
from tests.helpers.app_textual_support import typed_cfg


def _write(root: Path, name: str) -> None:
    root.mkdir(parents=True)
    (root / f"{name}.s").write_text("draft")


def test_setup_preview_skips_a_root_shadowed_by_directory_name(tmp_path: Path) -> None:
    first = tmp_path / "first" / "Libs"
    shadowed = tmp_path / "second" / "Libs"
    _write(first, "Visible")
    _write(shadowed, "Hidden")

    candidates = app_textual.discover_setup_target_candidates(
        typed_cfg(
            {
                "program_dir": str(first),
                "other_lib_dirs": [str(shadowed)],
                "ABB_lib_dir": "",
                "mode": "draft",
            }
        )
    )

    assert [candidate.name for candidate in candidates] == ["Visible"]


def test_setup_preview_keeps_roots_whose_names_the_language_keeps_apart(tmp_path: Path) -> None:
    street = tmp_path / "a" / "Straße"
    upper = tmp_path / "b" / "STRASSE"
    _write(street, "Street")
    _write(upper, "Upper")

    candidates = app_textual.discover_setup_target_candidates(
        typed_cfg(
            {
                "program_dir": str(street),
                "other_lib_dirs": [str(upper)],
                "ABB_lib_dir": "",
                "mode": "draft",
            }
        )
    )

    assert [candidate.name for candidate in candidates] == ["Street", "Upper"]


def test_setup_preview_searches_program_dir_before_library_dirs(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    libraries = tmp_path / "libraries"
    _write(programs, "Shared")
    _write(libraries, "Shared")

    candidates = app_textual.discover_setup_target_candidates(
        typed_cfg(
            {
                "program_dir": str(programs),
                "other_lib_dirs": [],
                "ABB_lib_dir": str(libraries),
                "mode": "draft",
            }
        )
    )

    assert [candidate.name for candidate in candidates] == ["Shared"]
    assert [path.parent for path in candidates[0].files] == [programs, libraries]


def test_candidate_kind_follows_the_active_file(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    libraries = tmp_path / "libraries"
    programs.mkdir()
    libraries.mkdir()
    (programs / "Shared.s").write_text("draft", encoding="utf-8")
    (libraries / "Shared.x").write_text("official", encoding="utf-8")

    candidates = scan_project_target_candidates(
        typed_cfg(
            {
                "program_dir": str(programs),
                "other_lib_dirs": [],
                "ABB_lib_dir": str(libraries),
                "mode": "official",
            }
        )
    )

    assert len(candidates) == 1
    assert candidates[0].kind == "library"
    assert candidates[0].path.parent == libraries
    assert candidates[0].available is True


def test_candidate_scan_ignores_companion_only_units(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "OnlyDeps.l").write_text("deps", encoding="utf-8")

    assert (
        scan_project_target_candidates(
            typed_cfg(
                {
                    "program_dir": str(programs),
                    "other_lib_dirs": [],
                    "ABB_lib_dir": "",
                    "mode": "draft",
                }
            )
        )
        == ()
    )


def test_candidate_scan_uses_the_first_inactive_root_when_no_mode_file_exists(
    tmp_path: Path,
) -> None:
    programs = tmp_path / "programs"
    libraries = tmp_path / "libraries"
    programs.mkdir()
    libraries.mkdir()
    (programs / "Shared.s").write_text("draft", encoding="utf-8")
    (libraries / "Shared.s").write_text("draft", encoding="utf-8")

    candidates = scan_project_target_candidates(
        typed_cfg(
            {
                "program_dir": str(programs),
                "other_lib_dirs": [],
                "ABB_lib_dir": str(libraries),
                "mode": "official",
            }
        )
    )

    assert len(candidates) == 1
    assert candidates[0].kind == "program"
    assert candidates[0].available is False

# pyright: reportPrivateUsage=false
"""Target discovery and identity checks used by the project commands."""

from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest

from sattlint.config.defaults import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.project.targets import (
    CANDIDATE_CODE_SUFFIXES,
    _same_suffix_warnings,
    duplicate_target_warnings,
    infer_project_mode,
    scan_project_target_candidates,
    scan_project_targets,
)


def _config(program_dir: Path, **overrides: object) -> ConfigDict:
    values: dict[str, object] = {
        **deepcopy(DEFAULT_CONFIG),
        "program_dir": str(program_dir),
        "ABB_lib_dir": "",
        "other_lib_dirs": [],
        "analyzed_programs_and_libraries": [],
        "mode": "official",
    }
    values.update(overrides)
    return cast(ConfigDict, values)


def _write(root: Path, name: str, suffix: str = ".x") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{name}{suffix}"
    path.write_text("(* module *)\n", encoding="utf-8")
    return path


def test_scan_reports_programs_and_libraries_with_their_paths(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    libraries = tmp_path / "libraries"
    program_path = _write(programs, "Demo")
    library_path = _write(libraries, "SharedLib")

    scan = scan_project_targets(
        _config(programs, ABB_lib_dir=str(libraries), analyzed_programs_and_libraries=["Demo", "SharedLib"])
    )

    assert not scan.errors
    assert [(target.name, target.kind, target.path) for target in scan.targets] == [
        ("Demo", "program", program_path),
        ("SharedLib", "library", library_path),
    ]


def test_scan_warns_when_two_roots_provide_the_same_target(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    libraries = tmp_path / "libraries"
    program_path = _write(programs, "Demo")
    _write(libraries, "Demo")

    scan = scan_project_targets(_config(programs, ABB_lib_dir=str(libraries)))

    assert not scan.errors
    duplicate_warnings = [warning for warning in scan.warnings if "provided by both" in warning]
    assert len(duplicate_warnings) == 1
    warning = duplicate_warnings[0]
    assert "program root 'programs'" in warning
    assert f"({programs})" in warning
    assert "library root 'libraries'" in warning
    assert f"({libraries})" in warning
    assert "The loader uses 'programs'" in warning
    assert f"({program_path})" in warning
    assert [target.path for target in scan.targets] == [program_path]


def test_program_dir_wins_over_the_abb_library(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    abb = tmp_path / "ABB"
    program_path = _write(programs, "Demo")
    _write(abb, "Demo")

    scan = scan_project_targets(_config(programs, ABB_lib_dir=str(abb), analyzed_programs_and_libraries=["Demo"]))

    assert not scan.errors
    assert [target.path for target in scan.targets] == [program_path]
    warning = next(warning for warning in scan.warnings if "provided by both" in warning)
    assert "The loader uses 'programs'" in warning


def test_first_other_library_wins_over_later_roots(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    first = tmp_path / "one" / "LibOne"
    second = tmp_path / "two" / "LibTwo"
    abb = tmp_path / "three" / "LibAbb"
    programs.mkdir()
    first_path = _write(first, "Demo")
    _write(second, "Demo")
    _write(abb, "Demo")

    scan = scan_project_targets(_config(programs, other_lib_dirs=[str(first), str(second)], ABB_lib_dir=str(abb)))

    assert not scan.errors
    assert [target.path for target in scan.targets] == [first_path]
    duplicate_warnings = [warning for warning in scan.warnings if "provided by both" in warning]
    assert len(duplicate_warnings) == 2
    assert all("The loader uses 'LibOne'" in warning for warning in duplicate_warnings)


def test_scan_ignores_a_root_shadowed_by_directory_name(tmp_path: Path) -> None:
    first = tmp_path / "first" / "Libs"
    shadowed = tmp_path / "second" / "Libs"
    _write(first, "Visible")
    _write(shadowed, "Hidden")

    scan = scan_project_targets(_config(first, other_lib_dirs=[str(shadowed)]))

    assert not scan.errors
    assert [target.name for target in scan.targets] == ["Visible"]


def test_scan_errors_when_a_configured_target_keeps_its_suffix(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write(programs, "Demo")

    scan = scan_project_targets(_config(programs, analyzed_programs_and_libraries=["Demo.x"]))

    assert any("includes the file suffix" in error and "'Demo'" in error for error in scan.errors)


def test_scan_errors_when_a_configured_target_is_missing(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()

    scan = scan_project_targets(_config(programs, analyzed_programs_and_libraries=["Missing"]))

    assert any("was not found" in error for error in scan.errors)


def test_scan_treats_a_version_pair_as_one_target_without_a_warning(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write(programs, "Demo", ".s")
    _write(programs, "Demo", ".x")

    scan = scan_project_targets(_config(programs, mode="draft"))

    assert [target.name for target in scan.targets] == ["Demo"]
    assert not [warning for warning in scan.warnings if "Duplicate target" in warning]


@pytest.mark.skipif(
    os.name != "posix",
    reason="a case-insensitive filesystem cannot hold both spellings in one directory",
)
def test_scan_warns_when_two_files_share_one_extension(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write(programs, "Demo", ".x")
    _write(programs, "demo", ".x")

    scan = scan_project_targets(_config(programs, mode="official"))

    assert [target.name for target in scan.targets] == ["Demo"]
    duplicate_warnings = [warning for warning in scan.warnings if "Duplicate target" in warning]
    assert len(duplicate_warnings) == 1
    assert "Demo.x, demo.x" in duplicate_warnings[0]
    assert "Both files use the .x extension" in duplicate_warnings[0]


def test_same_suffix_warning_is_reported_for_two_distinct_paths() -> None:
    warnings = _same_suffix_warnings("Demo", [Path("Demo.x"), Path("demo.x")], Path("programs"))

    assert len(warnings) == 1
    assert "Both files use the .x extension" in warnings[0]


def test_duplicate_target_warning_names_both_entries_and_the_kept_spelling() -> None:
    assert duplicate_target_warnings(["Demo", "Demo"]) == [
        "Duplicate target in analyzed_programs_and_libraries: "
        "'Demo' and 'Demo' name one unit; the spelling 'Demo' is kept."
    ]


def test_case_only_duplicate_target_warning_names_the_kept_spelling() -> None:
    assert duplicate_target_warnings(["Demo", "demo"]) == [
        "Duplicate target in analyzed_programs_and_libraries: "
        "'Demo' and 'demo' name one unit; the spelling 'Demo' is kept."
    ]


def test_distinct_and_blank_targets_produce_no_duplicate_warning() -> None:
    assert duplicate_target_warnings(["Demo", "Other", " "]) == []


def test_scan_warns_without_failing_for_a_repeated_configured_target(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write(programs, "Demo")

    scan = scan_project_targets(_config(programs, analyzed_programs_and_libraries=["Demo", "Demo"]))

    assert not scan.errors
    assert [target.name for target in scan.targets] == ["Demo"]
    duplicate_warnings = [warning for warning in scan.warnings if "Duplicate target" in warning]
    assert len(duplicate_warnings) == 1
    assert "'Demo' and 'Demo'" in duplicate_warnings[0]
    assert "the spelling 'Demo' is kept" in duplicate_warnings[0]


def test_scan_warns_without_failing_for_a_case_only_repeated_target(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write(programs, "Demo")

    scan = scan_project_targets(_config(programs, analyzed_programs_and_libraries=["Demo", "demo"]))

    assert not scan.errors
    duplicate_warnings = [warning for warning in scan.warnings if "Duplicate target" in warning]
    assert len(duplicate_warnings) == 1
    assert "'Demo' and 'demo'" in duplicate_warnings[0]
    assert "the spelling 'Demo' is kept" in duplicate_warnings[0]


def test_scan_reports_files_the_official_mode_ignores(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write(programs, "One", ".s")
    _write(programs, "Two", ".s")
    _write(programs, "Three", ".s")

    scan = scan_project_targets(_config(programs, mode="official"))

    assert scan.mode == "official"
    assert scan.targets == []
    assert sorted(path.name for path in scan.ignored_files) == ["One.s", "Three.s", "Two.s"]
    assert "3 .s file(s) ignored because mode is official; use mode = draft." in scan.warnings


def test_scan_reports_an_ignored_draft_version_beside_its_official_file(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write(programs, "Demo", ".s")
    _write(programs, "Demo", ".x")

    scan = scan_project_targets(_config(programs, mode="official"))

    assert [target.name for target in scan.targets] == ["Demo"]
    assert [path.name for path in scan.ignored_files] == ["Demo.s"]
    assert "1 .s file(s) ignored because mode is official; use mode = draft." in scan.warnings


def test_scan_reports_no_ignored_files_in_draft_mode(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write(programs, "Demo", ".s")
    _write(programs, "Demo", ".x")

    scan = scan_project_targets(_config(programs, mode="draft"))

    assert scan.mode == "draft"
    assert scan.ignored_files == []


def test_candidate_suffixes_cover_both_modes_without_repetition() -> None:
    assert CANDIDATE_CODE_SUFFIXES == (".x", ".s")


def test_infer_project_mode_uses_draft_for_only_s_files(tmp_path: Path) -> None:
    (tmp_path / "Demo.s").write_text("(* module *)\n", encoding="utf-8")

    inference = infer_project_mode(tmp_path)

    assert inference.mode == "draft"
    assert "official mode reads only .x" in inference.reason


def test_infer_project_mode_uses_official_for_only_x_files(tmp_path: Path) -> None:
    (tmp_path / "Demo.x").write_text("(* module *)\n", encoding="utf-8")

    inference = infer_project_mode(tmp_path)

    assert inference.mode == "official"
    assert "official mode reads them" in inference.reason


def test_infer_project_mode_uses_draft_for_a_mixed_tree(tmp_path: Path) -> None:
    (tmp_path / "Demo.s").write_text("(* module *)\n", encoding="utf-8")
    (tmp_path / "Demo.x").write_text("(* module *)\n", encoding="utf-8")

    inference = infer_project_mode(tmp_path)

    assert inference.mode == "draft"
    assert "draft mode reads both" in inference.reason


def test_infer_project_mode_keeps_official_for_an_empty_tree(tmp_path: Path) -> None:
    inference = infer_project_mode(tmp_path)

    assert inference.mode == "official"
    assert "No .s or .x source files were found" in inference.reason


def test_infer_project_mode_ignores_unrelated_files(tmp_path: Path) -> None:
    (tmp_path / "Notes.txt").write_text("notes\n", encoding="utf-8")

    inference = infer_project_mode(tmp_path)

    assert inference.mode == "official"
    assert "No .s or .x source files were found" in inference.reason


def test_shadowed_library_root_is_not_searched(tmp_path: Path) -> None:
    first = tmp_path / "first" / "libs"
    second = tmp_path / "second" / "libs"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    _write(second, "Hidden")

    scan = scan_project_targets(_config(first, ABB_lib_dir=str(second), analyzed_programs_and_libraries=["Hidden"]))

    assert [target.name for target in scan.targets] == []
    assert any("Hidden" in error for error in scan.errors)


def test_scan_ignores_stems_that_cannot_be_unit_names(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    space_path = _write(programs, "Bad Name", ".s")
    dot_path = _write(programs, "Bad.Name", ".s")

    scan = scan_project_targets(_config(programs, mode="draft"))

    assert scan.targets == []
    assert set(scan.ignored_files) == {space_path, dot_path}
    assert any("not a valid unit name" in warning for warning in scan.warnings)
    warning = next(warning for warning in scan.warnings if "not a valid unit name" in warning)
    assert "Bad Name.s" in warning
    assert "Bad.Name.s" in warning


def test_candidate_scan_does_not_offer_stems_that_cannot_be_unit_names(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    _write(programs, "Bad Name", ".s")
    _write(programs, "Bad.Name", ".s")
    _write(programs, "Good", ".s")

    candidates = scan_project_target_candidates(_config(programs, mode="draft"))

    assert [candidate.name for candidate in candidates] == ["Good"]


def test_scan_accepts_unicode_and_full_length_unit_names(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    long_name = "A" * 21
    _write(programs, "Straße", ".s")
    _write(programs, long_name, ".s")

    scan = scan_project_targets(_config(programs, mode="draft"))

    assert not scan.errors
    assert sorted(target.name for target in scan.targets) == sorted(["Straße", long_name])
    assert scan.ignored_files == []

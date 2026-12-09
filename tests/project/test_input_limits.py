# pyright: reportPrivateUsage=false
"""Input size limits: config validation, preflight rejection, and partial runs."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from sattline_parser.models.ast_model import BasePicture

from sattlint.cache import ASTCache, compute_cache_key
from sattlint.config.analysis import (
    DEFAULT_ICF_BYTE_LIMIT,
    DEFAULT_ICF_BYTE_LIMIT_CEILING,
    DEFAULT_ICF_FILE_LIMIT,
    DEFAULT_ICF_PROJECT_BYTE_LIMIT,
    DEFAULT_PROJECT_BYTE_LIMIT,
    DEFAULT_PROJECT_BYTE_LIMIT_CEILING,
    DEFAULT_SOURCE_BYTE_LIMIT,
    DEFAULT_SOURCE_BYTE_LIMIT_CEILING,
    icf_byte_limit,
    icf_byte_limit_ceiling,
    icf_file_limit,
    icf_project_byte_limit,
    limit_override_notices,
    project_byte_limit,
    project_byte_limit_ceiling,
    source_byte_limit,
    source_byte_limit_ceiling,
)
from sattlint.config.types import ConfigDict
from sattlint.config.validation import validate_config
from sattlint.models.project_graph import ProjectGraph
from sattlint.project.io import init_project
from sattlint.project.io import load_project as load_project_file
from sattlint.project.loading import (
    _configured_source_roots,
    _enforce_input_limits,
    _source_size_snapshot,
    _source_suffixes,
    _SourceSizeSnapshot,
    cache_manifest_files,
    iter_loaded_projects,
    load_program_ast,
    load_project,
)
from sattlint.project.support import cache_key_for_target, require_analyzed_targets

_LIMIT_KEYS = (
    "source_byte_limit",
    "icf_byte_limit",
    "project_byte_limit",
    "icf_project_byte_limit",
    "icf_file_limit",
    "source_byte_limit_ceiling",
    "project_byte_limit_ceiling",
    "icf_byte_limit_ceiling",
    "icf_project_byte_limit_ceiling",
    "icf_file_limit_ceiling",
)

_PROGRAM = """"Syntax version 2.23, date: 2026-02-02-11:05:04.749 N"
"Original file date: ---"
"Program date: 2026-02-02-11:05:04.749, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   vUnused: integer;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""


def _config(program_dir: Path, *, mode: str = "official", **analysis: object) -> ConfigDict:
    return cast(
        ConfigDict,
        {
            "program_dir": program_dir,
            "ABB_lib_dir": "",
            "other_lib_dirs": [],
            "icf_dir": "",
            "mode": mode,
            "debug": False,
            "analysis": analysis,
        },
    )


def _unexpected_cache_dir() -> Path | None:
    raise AssertionError("the input preflight must reject before the cache is used")


def _unexpected_cache_key(_cfg: ConfigDict, _target: str) -> str:
    raise AssertionError("the input preflight must reject before the parser is used")


def _source_snapshot(cfg: ConfigDict) -> _SourceSizeSnapshot:
    """The stat snapshot the preflight accepts, exposed for the test's assertion."""
    return _source_size_snapshot(
        _configured_source_roots(cfg),
        _source_suffixes(cfg),
        source_byte_limit(cfg),
        project_byte_limit(cfg),
    )


def test_source_file_over_the_limit_fails_before_parsing(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    oversized = programs / "Big.s"
    oversized.write_bytes(b"x" * 4096)

    with pytest.raises(ValueError) as excinfo:
        load_project(
            _config(programs, mode="draft", source_byte_limit=1024),
            target_name="Big",
            require_analyzed_targets_fn=lambda _cfg: ["Big"],
            cache_key_for_target_fn=_unexpected_cache_key,
            target_load_error_factory=None,
            get_cache_dir_fn=_unexpected_cache_dir,
            ast_cache_cls=object,
        )

    message = str(excinfo.value)
    assert str(oversized) in message
    assert "4096" in message
    assert "1024" in message
    assert "[analysis].source_byte_limit" in message


def test_default_source_limit_accepts_a_multi_megabyte_library_body(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    body = programs / "Large.s"
    with body.open("wb") as handle:
        handle.truncate(9 * 1024 * 1024)
    cfg = _config(programs, mode="draft")

    _enforce_input_limits(
        cfg,
        target_name="Large",
        target_names=["Large"],
    )

    snapshot = _source_snapshot(cfg)
    assert snapshot.file_count == 1
    assert snapshot.total_bytes == 9 * 1024 * 1024


def test_project_total_over_the_limit_fails_with_the_total(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    for name in ("One", "Two"):
        (programs / f"{name}.s").write_bytes(b"x" * 4096)

    with pytest.raises(ValueError) as excinfo:
        load_project(
            _config(programs, mode="draft", project_byte_limit=4096),
            target_name="One",
            require_analyzed_targets_fn=lambda _cfg: ["One", "Two"],
            cache_key_for_target_fn=_unexpected_cache_key,
            target_load_error_factory=None,
            get_cache_dir_fn=_unexpected_cache_dir,
            ast_cache_cls=object,
        )

    message = str(excinfo.value)
    assert "8192" in message
    assert "4096" in message
    assert "[analysis].project_byte_limit" in message


def test_only_the_parser_code_suffixes_count_toward_the_limits(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "Small.S").write_bytes(b"x" * 128)
    (programs / "Small.x").write_bytes(b"x" * 128)
    (programs / "Small.sattline").write_bytes(b"x" * 8192)
    (programs / "Notes.txt").write_bytes(b"x" * 8192)
    cfg = _config(programs, mode="draft", source_byte_limit=1024, project_byte_limit=1024)

    _enforce_input_limits(
        cfg,
        target_name="Small",
        target_names=["Small"],
    )

    snapshot = _source_snapshot(cfg)
    assert snapshot.file_count == 2
    assert snapshot.total_bytes == 256


def test_the_official_mode_counts_only_the_official_extension(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "Small.s").write_bytes(b"x" * 8192)
    (programs / "Small.x").write_bytes(b"x" * 128)
    cfg = _config(programs, mode="official", source_byte_limit=1024, project_byte_limit=1024)

    _enforce_input_limits(
        cfg,
        target_name="Small",
        target_names=["Small"],
    )

    snapshot = _source_snapshot(cfg)
    assert snapshot.file_count == 1
    assert snapshot.total_bytes == 128


def test_source_limit_fails_only_the_oversized_target(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "Good.s").write_text(_PROGRAM.format(name="Good"), encoding="utf-8")
    oversized = programs / "Huge.s"
    oversized.write_bytes(b"x" * 4096)
    cfg = _config(programs, mode="draft", source_byte_limit=1024)
    cfg["analyzed_programs_and_libraries"] = ["Huge", "Good"]

    def real_load_project(
        load_cfg: ConfigDict,
        *,
        target_name: str,
        refresh_ast: bool,
        collect_stage_timings: bool,
    ) -> tuple[BasePicture, ProjectGraph]:
        return load_project(
            load_cfg,
            target_name,
            refresh_ast=refresh_ast,
            collect_stage_timings=collect_stage_timings,
            require_analyzed_targets_fn=require_analyzed_targets,
            cache_key_for_target_fn=lambda key_cfg, name: cache_key_for_target(
                key_cfg,
                name,
                compute_cache_key_fn=compute_cache_key,
            ),
            target_load_error_factory=None,
            get_cache_dir_fn=lambda: None,
            ast_cache_cls=ASTCache,
        )

    emitted: list[str] = []
    failures: list[tuple[str, str]] = []
    loaded = list(
        iter_loaded_projects(
            cfg,
            refresh_ast=True,
            require_analyzed_targets_fn=require_analyzed_targets,
            load_project_fn=real_load_project,
            emit_output_fn=emitted.append,
            failure_sink=lambda name, detail: failures.append((name, detail.message)),
        )
    )

    assert [name for name, _bp, _graph in loaded] == ["Good"]
    assert [name for name, _message in failures] == ["Huge"]
    assert str(oversized) in failures[0][1]
    assert "4096" in failures[0][1]
    assert "1024" in failures[0][1]
    assert "[analysis].source_byte_limit" in failures[0][1]


def test_analysis_limits_do_not_change_the_project_cache_key() -> None:
    base: dict[str, object] = {
        "mode": "official",
        "debug": False,
        "program_dir": "/tmp/programs",
        "ABB_lib_dir": "",
        "icf_dir": "",
        "other_lib_dirs": [],
        "string_capacities": {},
    }
    with_limits = {
        **base,
        "analysis": {
            "source_byte_limit": 1,
            "icf_byte_limit": 1,
            "project_byte_limit": 1,
        },
    }

    assert compute_cache_key(with_limits, analysis_target="Unit") == compute_cache_key(base, analysis_target="Unit")


@pytest.mark.parametrize("key", _LIMIT_KEYS)
@pytest.mark.parametrize("value", [0, -1, True, 1.5, "8MiB"])
def test_input_limits_reject_non_positive_or_wrong_typed_values(key: str, value: object) -> None:
    result = validate_config({"analysis": {key: value}})

    assert not result.passed
    assert any(error.key_path == f"analysis.{key}" for error in result.errors)


@pytest.mark.parametrize("key", _LIMIT_KEYS)
def test_input_limits_accept_one_or_more(key: str) -> None:
    result = validate_config({"analysis": {key: 1}})

    assert result.passed


def test_input_limit_accessors_use_defaults_and_reject_invalid_values() -> None:
    assert source_byte_limit(None) == DEFAULT_SOURCE_BYTE_LIMIT == 32 * 1024 * 1024
    assert icf_byte_limit(None) == DEFAULT_ICF_BYTE_LIMIT == 16 * 1024 * 1024
    assert project_byte_limit(None) == DEFAULT_PROJECT_BYTE_LIMIT == 512 * 1024 * 1024
    assert icf_project_byte_limit(None) == DEFAULT_ICF_PROJECT_BYTE_LIMIT
    assert icf_file_limit(None) == DEFAULT_ICF_FILE_LIMIT
    assert source_byte_limit_ceiling(None) == DEFAULT_SOURCE_BYTE_LIMIT_CEILING
    assert project_byte_limit_ceiling(None) == DEFAULT_PROJECT_BYTE_LIMIT_CEILING
    assert icf_byte_limit_ceiling(None) == DEFAULT_ICF_BYTE_LIMIT_CEILING

    overrides: dict[str, object] = {
        "analysis": {
            "source_byte_limit": 11,
            "icf_byte_limit": 12,
            "project_byte_limit": 13,
        }
    }
    assert source_byte_limit(overrides) == 11
    assert icf_byte_limit(overrides) == 12
    assert project_byte_limit(overrides) == 13

    invalid: dict[str, object] = {
        "analysis": {
            "source_byte_limit": 0,
            "icf_byte_limit": True,
            "project_byte_limit": "big",
        }
    }
    assert source_byte_limit(invalid) == DEFAULT_SOURCE_BYTE_LIMIT
    assert icf_byte_limit(invalid) == DEFAULT_ICF_BYTE_LIMIT
    assert project_byte_limit(invalid) == DEFAULT_PROJECT_BYTE_LIMIT

    above_ceiling = {"analysis": {"source_byte_limit": 2_000_000_000}}
    assert source_byte_limit(above_ceiling) == DEFAULT_SOURCE_BYTE_LIMIT_CEILING


def test_extreme_source_limit_is_clamped_and_the_message_names_both_values(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    oversized = programs / "Big.s"
    with oversized.open("wb") as handle:
        handle.truncate(DEFAULT_SOURCE_BYTE_LIMIT_CEILING + 1)
    size = DEFAULT_SOURCE_BYTE_LIMIT_CEILING + 1
    cfg = _config(programs, mode="draft", source_byte_limit=2_000_000_000)

    with pytest.raises(ValueError) as excinfo:
        _enforce_input_limits(cfg, target_name="Big", target_names=["Big"])

    message = str(excinfo.value)
    assert str(oversized) in message
    assert str(size) in message
    assert "2000000000" in message
    assert str(DEFAULT_SOURCE_BYTE_LIMIT_CEILING) in message
    assert "[analysis].source_byte_limit_ceiling" in message


def test_a_configured_ceiling_allows_a_larger_limit(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "Small.s").write_bytes(b"x" * 4096)
    cfg = _config(
        programs,
        mode="draft",
        source_byte_limit=2_000_000_000,
        source_byte_limit_ceiling=3_000_000_000,
    )

    _enforce_input_limits(cfg, target_name="Small", target_names=["Small"])

    # The raised ceiling is accepted and the limit is not narrowed back down.
    assert source_byte_limit(cfg) == 2_000_000_000
    assert _source_snapshot(cfg).total_bytes == 4096


def _write_project_limits(path: Path) -> None:
    init_project(path)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("source_byte_limit = 2000000000\nsource_byte_limit_ceiling = 4000000000\n")


def test_a_project_cannot_raise_its_own_byte_limit_ceiling(tmp_path: Path) -> None:
    path = tmp_path / "proj.slproj"
    _write_project_limits(path)

    project = load_project_file(path)
    cfg = project.to_default_merged_config_dict()

    assert source_byte_limit_ceiling(cfg) == DEFAULT_SOURCE_BYTE_LIMIT_CEILING
    assert source_byte_limit(cfg) == DEFAULT_SOURCE_BYTE_LIMIT_CEILING
    # The project configuration alone drops the ceiling key as well, so no
    # caller that skips the merge can inherit a project-authored bound.
    assert "source_byte_limit_ceiling" not in project.to_config_dict()["analysis"]
    assert source_byte_limit(project.to_config_dict()) == DEFAULT_SOURCE_BYTE_LIMIT_CEILING


def test_a_user_config_ceiling_bounds_a_project_limit(tmp_path: Path) -> None:
    path = tmp_path / "proj.slproj"
    _write_project_limits(path)

    cfg = load_project_file(path).to_default_merged_config_dict(
        {"analysis": {"source_byte_limit_ceiling": 4_000_000_000}}
    )

    assert source_byte_limit(cfg) == 2_000_000_000
    assert limit_override_notices(cfg) == ()


def test_limit_override_notices_name_the_project_and_ceiling_values(tmp_path: Path) -> None:
    path = tmp_path / "proj.slproj"
    _write_project_limits(path)

    cfg = load_project_file(path).to_default_merged_config_dict()
    notices = limit_override_notices(cfg)

    assert len(notices) == 1
    assert "[analysis].source_byte_limit is 2000000000 bytes" in notices[0]
    assert f"[analysis].source_byte_limit_ceiling of {DEFAULT_SOURCE_BYTE_LIMIT_CEILING} bytes" in notices[0]


def test_nested_source_files_are_not_counted(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "Small.s").write_text(_PROGRAM.format(name="Small"), encoding="utf-8", newline="\n")
    nested = programs / "nested"
    nested.mkdir()
    (nested / "Huge.s").write_bytes(b"x" * 4096)
    cfg = _config(programs, mode="draft", source_byte_limit=1024, project_byte_limit=1024)

    _enforce_input_limits(
        cfg,
        target_name="Small",
        target_names=["Small"],
    )

    snapshot = _source_snapshot(cfg)
    assert snapshot.file_count == 1
    assert snapshot.total_bytes == len(_PROGRAM.format(name="Small").encode("utf-8"))


def test_overlapping_roots_count_a_file_once(tmp_path: Path) -> None:
    libraries = tmp_path / "libs"
    libraries.mkdir()
    (libraries / "UnitA.s").write_bytes(b"x" * 477)
    cfg = _config(tmp_path, mode="draft", project_byte_limit=700)
    cfg["ABB_lib_dir"] = str(libraries)

    _enforce_input_limits(cfg, target_name="UnitA", target_names=["UnitA"])

    snapshot = _source_snapshot(cfg)
    assert snapshot.file_count == 1
    assert snapshot.total_bytes == 477


def test_a_root_shadowed_by_directory_name_is_not_counted(tmp_path: Path) -> None:
    first = tmp_path / "first" / "Libs"
    first.mkdir(parents=True)
    (first / "Small.s").write_bytes(b"x" * 128)
    shadowed = tmp_path / "second" / "Libs"
    shadowed.mkdir(parents=True)
    (shadowed / "Huge.s").write_bytes(b"x" * 4096)
    cfg = _config(first, mode="draft", source_byte_limit=1024, project_byte_limit=1024)
    cfg["other_lib_dirs"] = [str(shadowed)]

    _enforce_input_limits(cfg, target_name="Small", target_names=["Small"])

    assert _configured_source_roots(cfg) == (first,)


def test_a_root_reached_through_a_symlink_is_counted_once(tmp_path: Path) -> None:
    real = tmp_path / "real" / "Libs"
    real.mkdir(parents=True)
    (real / "Only.s").write_bytes(b"x" * 477)
    alias = tmp_path / "alias" / "Linked"
    alias.parent.mkdir()
    alias.symlink_to(real, target_is_directory=True)
    programs = tmp_path / "programs"
    programs.mkdir()
    cfg = _config(programs, mode="draft", project_byte_limit=700)
    cfg["other_lib_dirs"] = [str(alias)]
    cfg["ABB_lib_dir"] = str(real)

    _enforce_input_limits(cfg, target_name="Only", target_names=["Only"])

    assert _configured_source_roots(cfg) == (programs, alias)


def test_distinct_roots_are_all_kept_in_the_configured_order(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    abb = tmp_path / "abb"
    abb.mkdir()
    cfg = _config(programs, mode="draft")
    cfg["other_lib_dirs"] = [str(other)]
    cfg["ABB_lib_dir"] = str(abb)

    assert _configured_source_roots(cfg) == (programs, other, abb)


def test_distinct_files_in_separate_roots_still_sum(tmp_path: Path) -> None:
    libraries = tmp_path / "libs"
    libraries.mkdir()
    (libraries / "One.s").write_bytes(b"x" * 477)
    other = tmp_path / "other"
    other.mkdir()
    (other / "Two.s").write_bytes(b"x" * 477)
    cfg = _config(tmp_path, mode="draft", project_byte_limit=700)
    cfg["ABB_lib_dir"] = str(libraries)
    cfg["other_lib_dirs"] = [str(other)]

    with pytest.raises(ValueError) as excinfo:
        _enforce_input_limits(cfg, target_name="One", target_names=["One", "Two"])

    assert "954" in str(excinfo.value)


def test_missing_optional_root_is_omitted_from_the_manifest_and_changes_the_key(
    tmp_path: Path,
) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    icf_dir = tmp_path / "icf"
    cfg = _config(programs, mode="official")
    cfg["icf_dir"] = str(icf_dir)

    files = cache_manifest_files(
        cfg,
        ProjectGraph(),
        find_dependency_path_fn=lambda _name: None,
        resolve_graphics_companion_path_fn=lambda *_args, **_kwargs: None,
    )

    assert icf_dir not in files
    before = compute_cache_key(cfg, analysis_target="Unit")
    icf_dir.mkdir()
    after = compute_cache_key(cfg, analysis_target="Unit")
    assert before != after


def test_single_program_load_skips_an_oversized_other_configured_target(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "Small.s").write_text(_PROGRAM.format(name="Small"), encoding="utf-8")
    oversized = programs / "Big.s"
    oversized.write_bytes(b"x" * 4096)
    cfg = _config(programs, mode="draft", source_byte_limit=1024)
    cfg["analyzed_programs_and_libraries"] = ["Small", "Big"]

    small_bp, small_graph = load_program_ast(cfg, "Small")

    assert small_graph.program_name_for(small_bp) == "Small"
    with pytest.raises(ValueError) as excinfo:
        load_program_ast(cfg, "Big")

    assert str(oversized) in str(excinfo.value)


def test_single_program_load_enforces_the_source_limit_before_parsing(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    programs.mkdir()
    oversized = programs / "Big.s"
    oversized.write_bytes(b"x" * 4096)

    with pytest.raises(ValueError) as excinfo:
        load_program_ast(
            _config(programs, mode="draft", source_byte_limit=1024),
            "Big",
        )

    message = str(excinfo.value)
    assert str(oversized) in message
    assert "4096" in message
    assert "1024" in message
    assert "[analysis].source_byte_limit" in message

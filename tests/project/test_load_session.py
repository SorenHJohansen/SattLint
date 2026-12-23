# pyright: reportPrivateUsage=false
"""Parser discovery reuse across the targets of one load session."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from sattlint.cache import compute_cache_key
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core.progress import AnalysisProgressEvent, ProgressCallback, ProgressPhase
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture, LoadMode, ProjectLoadSession, ProjectLookup
from sattlint.project import loading as loading_module
from sattlint.project.support import cache_key_for_target, require_analyzed_targets

_SOURCE = """
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Acc: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""


def _write_project(root: Path, targets: Sequence[str]) -> None:
    (root / "programs").mkdir(parents=True)
    libs = root / "libs"
    libs.mkdir()
    for name in targets:
        (libs / f"{name}.s").write_text(
            _SOURCE.format(name=name),
            encoding="utf-8",
            newline="\n",
        )


def _config(root: Path, targets: Sequence[str]) -> ConfigDict:
    cfg = ConfigDict(**DEFAULT_CONFIG)
    cfg["program_dir"] = str(root / "programs")
    cfg["ABB_lib_dir"] = str(root / "libs")
    cfg["icf_dir"] = ""
    cfg["other_lib_dirs"] = []
    cfg["mode"] = "draft"
    cfg["debug"] = False
    cfg["analyzed_programs_and_libraries"] = list(targets)
    return cfg


def _load(
    cfg: ConfigDict,
    *,
    target_name: str,
    refresh_ast: bool = False,
    collect_stage_timings: bool = False,
) -> tuple[BasePicture, ProjectGraph]:
    del refresh_ast
    return loading_module.load_project(
        cfg,
        target_name,
        collect_stage_timings=collect_stage_timings,
        require_analyzed_targets_fn=require_analyzed_targets,
        cache_key_for_target_fn=lambda key_cfg, name: cache_key_for_target(
            key_cfg,
            name,
            compute_cache_key_fn=compute_cache_key,
        ),
        target_load_error_factory=None,
        # A hermetic load: no parser cache, so the only file discovery in the
        # test is the parser's own.
        get_cache_dir_fn=lambda: None,
    )


def _count_discovery_indexes(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    created: list[object] = []
    real_session = loading_module._new_project_session

    def factory(
        roots: Sequence[Path],
        mode: LoadMode,
        *,
        cache_dir: Path | None = None,
        lookup: ProjectLookup | None = None,
        debug: Callable[[str], None] | None = None,
    ) -> ProjectLoadSession:
        session = real_session(
            roots,
            mode,
            cache_dir=cache_dir,
            lookup=lookup,
            debug=debug,
        )
        created.append(session)
        return session

    monkeypatch.setattr(loading_module, "_new_project_session", factory)
    return created


def _iter(cfg: ConfigDict, *, progress_fn: ProgressCallback | None = None):
    return loading_module.iter_loaded_projects(
        cfg,
        refresh_ast=False,
        require_analyzed_targets_fn=require_analyzed_targets,
        load_project_fn=_load,
        emit_output_fn=lambda *_args, **_kwargs: None,
        progress_fn=progress_fn,
    )


def test_one_discovery_index_serves_every_target_of_a_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_project(tmp_path, ("TargetA", "TargetB"))
    cfg = _config(tmp_path, ("TargetA", "TargetB"))
    created = _count_discovery_indexes(monkeypatch)

    loaded = list(_iter(cfg))

    assert [name for name, _bp, _graph in loaded] == ["TargetA", "TargetB"]
    assert len(created) == 1
    assert loading_module._LOAD_SESSIONS == []


def test_session_writes_a_fresh_index_after_it_ends(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_project(tmp_path, ("TargetA",))
    cfg = _config(tmp_path, ("TargetA",))
    created = _count_discovery_indexes(monkeypatch)

    list(_iter(cfg))
    assert len(created) == 1
    assert loading_module._LOAD_SESSIONS == []

    _load(cfg, target_name="TargetA", collect_stage_timings=False)

    # The ended session's index is gone, so the next load builds its own.
    assert len(created) == 2


def test_proven_targets_are_skipped_and_keep_their_progress_index(tmp_path: Path) -> None:
    _write_project(tmp_path, ("TargetA", "TargetB"))
    cfg = _config(tmp_path, ("TargetA", "TargetB"))
    events: list[AnalysisProgressEvent] = []

    with loading_module.parser_discovery_session(
        cfg,
        targets=("TargetA", "TargetB"),
        skip_targets=("TargetA",),
    ):
        loaded = list(_iter(cfg, progress_fn=events.append))

    assert [name for name, _bp, _graph in loaded] == ["TargetB"]
    assert [(event.phase, event.target_index, event.target_total) for event in events] == [
        (ProgressPhase.LOADING, 2, 2)
    ]


def test_skip_set_does_not_apply_to_a_different_target_list(tmp_path: Path) -> None:
    _write_project(tmp_path, ("TargetA", "TargetB"))
    cfg = _config(tmp_path, ("TargetA",))
    full_cfg = _config(tmp_path, ("TargetA", "TargetB"))

    with loading_module.parser_discovery_session(
        full_cfg,
        targets=("TargetA", "TargetB"),
        skip_targets=("TargetA",),
    ):
        loaded = list(_iter(cfg))

    # The session proved TargetA current for another project's target list, so
    # this load still has to produce it.
    assert [name for name, _bp, _graph in loaded] == ["TargetA"]


def test_target_classification_uses_the_session_discovery_index(tmp_path: Path) -> None:
    _write_project(tmp_path, ("TargetA",))
    cfg = _config(tmp_path, ("TargetA",))

    assert loading_module.target_is_library_by_name(cfg, "TargetA") is None

    with loading_module.parser_discovery_session(cfg, targets=("TargetA",)):
        # The body lives in the library root, so the target is a library even
        # though no graph was built.
        assert loading_module.target_is_library_by_name(cfg, "TargetA") is True
        assert loading_module.target_is_library_by_name(cfg, "Missing") is None


def test_skip_set_does_not_apply_to_a_different_discovery_root(tmp_path: Path) -> None:
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    _write_project(root_a, ("TargetA",))
    _write_project(root_b, ("TargetA",))
    cfg_a = _config(root_a, ("TargetA",))
    cfg_b = _config(root_b, ("TargetA",))

    with loading_module.parser_discovery_session(
        cfg_a,
        targets=("TargetA",),
        skip_targets=("TargetA",),
    ):
        loaded = list(_iter(cfg_b))

    assert [name for name, _bp, _graph in loaded] == ["TargetA"]

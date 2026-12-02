"""The load loop samples memory instead of releasing it at every target."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core import memory as memory_module
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture, ModuleHeader
from sattlint.project import loading as loading_module
from sattlint.project.support import require_analyzed_targets


def _config(root: Path, targets: tuple[str, ...]) -> ConfigDict:
    (root / "programs").mkdir(parents=True, exist_ok=True)
    (root / "libs").mkdir(exist_ok=True)
    cfg = ConfigDict(**DEFAULT_CONFIG)
    cfg["program_dir"] = str(root / "programs")
    cfg["ABB_lib_dir"] = str(root / "libs")
    cfg["icf_dir"] = ""
    cfg["other_lib_dirs"] = []
    cfg["mode"] = "draft"
    cfg["debug"] = False
    cfg["analyzed_programs_and_libraries"] = list(targets)
    return cfg


def _picture() -> BasePicture:
    return BasePicture(
        header=ModuleHeader(name="TargetA", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        modulecode=None,
        moduledef=None,
    )


def _fake_load(
    _cfg: ConfigDict,
    *,
    target_name: str,
    refresh_ast: bool,
    collect_stage_timings: bool,
) -> tuple[BasePicture, ProjectGraph]:
    del target_name, refresh_ast, collect_stage_timings
    return _picture(), ProjectGraph()


def _iter(cfg: ConfigDict) -> list[str]:
    return [
        name
        for name, _bp, _graph in loading_module.iter_loaded_projects(
            cfg,
            refresh_ast=False,
            require_analyzed_targets_fn=require_analyzed_targets,
            load_project_fn=_fake_load,
            emit_output_fn=lambda *_args, **_kwargs: None,
        )
    ]


class _EveryTargetSampler(memory_module.MemoryReleaseSampler):
    """A sampler that samples at every target, so a short run reaches it."""

    def __init__(self) -> None:
        super().__init__(sample_interval=1, growth_threshold_bytes=1)


def _reader(values: Iterator[int | None]) -> Callable[[], int | None]:
    def read() -> int | None:
        return next(values)

    return read


def test_a_short_run_never_reads_or_releases_memory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two targets are far below the sample interval, so nothing is measured."""
    cfg = _config(tmp_path, ("TargetA", "TargetB"))
    monkeypatch.setattr(memory_module, "current_rss_bytes", lambda: pytest.fail("sampled too early"))
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: pytest.fail("released too early"))

    assert _iter(cfg) == ["TargetA", "TargetB"]


def test_the_loader_consults_the_sampler_at_every_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ("TargetA", "TargetB", "TargetC"))
    samples: list[int] = []

    def read() -> int:
        samples.append(1)
        return 40_000_000

    monkeypatch.setattr(memory_module, "current_rss_bytes", read)
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: pytest.fail("flat footprint released"))
    monkeypatch.setattr(loading_module, "MemoryReleaseSampler", _EveryTargetSampler)

    assert _iter(cfg) == ["TargetA", "TargetB", "TargetC"]
    assert samples == [1, 1, 1]


def test_a_growing_footprint_is_released_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ("TargetA", "TargetB", "TargetC"))
    releases: list[int] = []
    # Baseline at the first target, growth at the second, then the footprint
    # the release left behind for the third.
    monkeypatch.setattr(
        memory_module,
        "current_rss_bytes",
        _reader(iter([40_000_000, 90_000_000, 40_000_000, 40_000_000])),
    )
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: releases.append(1))
    monkeypatch.setattr(loading_module, "MemoryReleaseSampler", _EveryTargetSampler)

    assert _iter(cfg) == ["TargetA", "TargetB", "TargetC"]
    assert releases == [1]


def test_each_run_starts_from_its_own_footprint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second run must not compare its RSS with the first run's baseline."""
    cfg = _config(tmp_path, ("TargetA",))
    created: list[object] = []

    class _TrackingSampler(memory_module.MemoryReleaseSampler):
        def __init__(self) -> None:
            super().__init__(sample_interval=1, growth_threshold_bytes=1)
            created.append(self)

    monkeypatch.setattr(memory_module, "current_rss_bytes", lambda: 40_000_000)
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: pytest.fail("nothing grew"))
    monkeypatch.setattr(loading_module, "MemoryReleaseSampler", _TrackingSampler)

    assert _iter(cfg) == ["TargetA"]
    assert _iter(cfg) == ["TargetA"]
    assert len(created) == 2
    assert created[0] is not created[1]

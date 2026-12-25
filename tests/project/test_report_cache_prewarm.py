# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Report cache probing and background prewarm for interactive project open."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from sattlint import cache as cache_module
from sattlint import config as config_module
from sattlint.application import checks as checks_module
from sattlint.application import prewarm as prewarm_module
from sattlint.application.prewarm import (
    prewarm_project_reports,
    probe_project_reports_current,
    project_reports_are_current,
    report_cache_needs_prewarm,
)
from sattlint.config.types import ConfigDict
from sattlint.core.progress import AnalysisProgressEvent
from tests.helpers.app_projects import build_mini_project_context


@pytest.fixture(autouse=True)
def _isolated_xdg_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for variable, leaf in (
        ("XDG_CACHE_HOME", "xdg-cache"),
        ("XDG_CONFIG_HOME", "xdg-config"),
        ("XDG_DATA_HOME", "xdg-data"),
        ("XDG_STATE_HOME", "xdg-state"),
    ):
        directory = tmp_path / leaf
        directory.mkdir()
        monkeypatch.setenv(variable, str(directory))


def _project(tmp_path: Path) -> ConfigDict:
    context = build_mini_project_context(tmp_path / "project")
    return cast(ConfigDict, context["cfg"])


def _report_pickles(cache_dir: Path) -> tuple[Path, ...]:
    reports = cache_dir / "analysis_reports"
    if not reports.exists():
        return ()
    return tuple(reports.rglob("*.pickle"))


def _forbid_collect(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def collect(*_args: object, **_kwargs: object) -> object:
        calls.append("collect")
        raise AssertionError("prewarm must not run checks when the cache is unavailable")

    monkeypatch.setattr(checks_module, "collect_run_checks_result", collect)
    return calls


def test_probe_reports_missing_then_prewarm_persists_and_proves_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _project(tmp_path)
    cache_dir = tmp_path / "custom-cache"
    cache_dir.mkdir(mode=0o700)
    default_cache_root = tmp_path / "xdg-cache" / "sattlint"

    def resolver() -> Path:
        return cache_dir

    state = probe_project_reports_current(cfg, ["variables"], get_cache_dir_fn=resolver)
    assert state.current is False
    assert state.cache_available is True
    assert state.target_names == ("TargetA",)
    assert state.missing_targets == ("TargetA",)
    assert project_reports_are_current(cfg, ["variables"], get_cache_dir_fn=resolver) is False
    assert report_cache_needs_prewarm(cfg, ["variables"], get_cache_dir_fn=resolver) is True

    lines: list[str] = []
    assert (
        prewarm_project_reports(
            cfg,
            ["variables"],
            emit_output_fn=lines.append,
            get_cache_dir_fn=resolver,
        )
        is True
    )

    assert lines[0] == "Prewarming analysis reports for 1 target(s)..."
    assert any("--- Running checks ---" in line for line in lines)
    assert any("TargetA" in line for line in lines)
    assert _report_pickles(cache_dir)
    assert (cache_dir / "file_ast").exists()
    assert not default_cache_root.exists()

    after = probe_project_reports_current(cfg, ["variables"], get_cache_dir_fn=resolver)
    assert after.current is True
    assert after.missing_targets == ()
    assert project_reports_are_current(cfg, ["variables"], get_cache_dir_fn=resolver) is True
    assert report_cache_needs_prewarm(cfg, ["variables"], get_cache_dir_fn=resolver) is False

    _forbid_collect(monkeypatch)
    assert prewarm_project_reports(cfg, ["variables"], emit_output_fn=lines.append, get_cache_dir_fn=resolver) is True
    assert len(lines) > 2


def test_prewarm_without_output_callback_uses_the_silent_sink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert prewarm_module._discard_output("ignored") is None
    cfg = _project(tmp_path)
    cache_dir = tmp_path / "custom-cache"
    emitted: list[str] = []

    def spy(message: str) -> None:
        emitted.append(message)

    monkeypatch.setattr(prewarm_module, "_discard_output", spy)

    assert prewarm_project_reports(cfg, ["variables"], emit_output_fn=None, get_cache_dir_fn=lambda: cache_dir) is True
    assert emitted[0] == "Prewarming analysis reports for 1 target(s)..."
    assert len(emitted) > 1
    assert _report_pickles(cache_dir)


def test_prewarm_without_available_cache_directory_skips_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _project(tmp_path)
    blocked = tmp_path / "blocked-cache"
    blocked.write_text("not a directory", encoding="utf-8")
    calls = _forbid_collect(monkeypatch)

    for resolver in (lambda: None, lambda: blocked):
        state = probe_project_reports_current(cfg, ["variables"], get_cache_dir_fn=resolver)
        assert state.current is False
        assert state.cache_available is False
        assert state.missing_targets == ("TargetA",)
        assert project_reports_are_current(cfg, ["variables"], get_cache_dir_fn=resolver) is False
        assert report_cache_needs_prewarm(cfg, ["variables"], get_cache_dir_fn=resolver) is False

        lines: list[str] = []
        assert (
            prewarm_project_reports(
                cfg,
                ["variables"],
                emit_output_fn=lines.append,
                get_cache_dir_fn=resolver,
            )
            is False
        )
        assert lines == []

    assert calls == []


def test_prewarm_skips_debug_mode_before_touching_the_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = deepcopy(_project(tmp_path))
    cfg["debug"] = True
    cache_dir = tmp_path / "custom-cache"
    resolver_calls: list[Path | None] = []
    calls = _forbid_collect(monkeypatch)

    def resolver() -> Path:
        resolver_calls.append(cache_dir)
        return cache_dir

    state = probe_project_reports_current(cfg, ["variables"], get_cache_dir_fn=resolver)
    assert state.current is False
    assert state.cache_available is False
    assert resolver_calls == []
    assert report_cache_needs_prewarm(cfg, ["variables"], get_cache_dir_fn=resolver) is False

    lines: list[str] = []
    assert (
        prewarm_project_reports(
            cfg,
            ["variables"],
            emit_output_fn=lines.append,
            get_cache_dir_fn=resolver,
        )
        is False
    )
    assert lines == []
    assert resolver_calls == []
    assert calls == []
    assert not cache_dir.exists()


def test_prewarm_returns_false_when_self_check_aborts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _project(tmp_path)
    cache_dir = tmp_path / "custom-cache"
    monkeypatch.setattr(config_module, "self_check", lambda _cfg: False)
    lines: list[str] = []

    assert (
        prewarm_project_reports(
            cfg,
            ["variables"],
            emit_output_fn=lines.append,
            get_cache_dir_fn=lambda: cache_dir,
        )
        is False
    )
    assert any("Self-check failed" in line for line in lines)
    assert _report_pickles(cache_dir) == ()
    assert probe_project_reports_current(cfg, ["variables"], get_cache_dir_fn=lambda: cache_dir).current is False


def test_prewarm_returns_false_without_matching_analyzer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _project(tmp_path)
    cache_dir = tmp_path / "custom-cache"
    calls = _forbid_collect(monkeypatch)

    state = probe_project_reports_current(cfg, ["not-an-analyzer"], get_cache_dir_fn=lambda: cache_dir)
    assert state.current is False
    assert state.cache_available is False
    assert state.missing_targets == ("TargetA",)
    assert report_cache_needs_prewarm(cfg, ["not-an-analyzer"], get_cache_dir_fn=lambda: cache_dir) is False

    lines: list[str] = []
    assert (
        prewarm_project_reports(
            cfg,
            ["not-an-analyzer"],
            emit_output_fn=lines.append,
            get_cache_dir_fn=lambda: cache_dir,
        )
        is False
    )
    assert lines == []
    assert calls == []


def test_prewarm_requires_persisted_reports_despite_a_successful_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _project(tmp_path)
    cache_dir = tmp_path / "custom-cache"
    fake_result = SimpleNamespace(
        failures=(),
        analyzer_failures=(),
        cancelled=False,
        targets=(SimpleNamespace(),),
    )

    def collect(*_args: object, **kwargs: object) -> object:
        emit = kwargs.get("emit_output")
        if callable(emit):
            emit("Pretending to prewarm")
        return fake_result

    monkeypatch.setattr(checks_module, "collect_run_checks_result", collect)
    lines: list[str] = []

    assert (
        prewarm_project_reports(
            cfg,
            ["variables"],
            emit_output_fn=lines.append,
            get_cache_dir_fn=lambda: cache_dir,
        )
        is False
    )
    assert "Pretending to prewarm" in lines
    assert _report_pickles(cache_dir) == ()
    assert probe_project_reports_current(cfg, ["variables"], get_cache_dir_fn=lambda: cache_dir).current is False


def test_default_report_cache_probe_uses_the_configured_cache_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _project(tmp_path)
    cache_dir = tmp_path / "xdg-cache" / "sattlint"
    monkeypatch.setattr(cache_module, "get_cache_dir_or_none", lambda: cache_dir)

    state = probe_project_reports_current(cfg, ["variables"])
    assert state.current is False
    assert state.cache_available is True
    assert cache_dir.exists()


def test_probe_without_selected_keys_analyzer_or_targets_is_current(tmp_path: Path) -> None:
    cfg = _project(tmp_path)
    cache_dir = tmp_path / "custom-cache"
    assert prewarm_module._selected_specs([], lambda: []) == []

    no_keys = probe_project_reports_current(cfg, [], get_cache_dir_fn=lambda: cache_dir)
    assert no_keys.current is True
    assert no_keys.cache_available is True
    assert no_keys.target_names == ("TargetA",)
    assert not cache_dir.exists()

    cfg["analyzed_programs_and_libraries"] = []
    no_targets = probe_project_reports_current(cfg, ["variables"], get_cache_dir_fn=lambda: cache_dir)
    assert no_targets.current is True
    assert no_targets.cache_available is True
    assert no_targets.target_names == ()
    assert not cache_dir.exists()


def test_prewarm_filters_to_per_target_analyzers_and_skips_per_run_only_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _project(tmp_path)
    cache_dir = tmp_path / "custom-cache"
    cache_dir.mkdir(mode=0o700)
    captured: list[list[str]] = []
    fake_result = SimpleNamespace(
        failures=(),
        analyzer_failures=(),
        cancelled=False,
        targets=(SimpleNamespace(),),
    )

    def recording_collect(_cfg: ConfigDict, keys: list[str] | None, **_kwargs: object) -> object:
        captured.append(list(keys or []))
        return fake_result

    monkeypatch.setattr(checks_module, "collect_run_checks_result", recording_collect)
    monkeypatch.setattr(prewarm_module, "_verify_prewarm", lambda *_args, **_kwargs: True)
    assert (
        prewarm_project_reports(
            cfg,
            ["variables", "icf"],
            get_cache_dir_fn=lambda: cache_dir,
        )
        is True
    )
    assert captured == [["variables"]]

    _forbid_collect(monkeypatch)
    only_per_run_dir = tmp_path / "unused-cache"
    assert (
        prewarm_project_reports(
            cfg,
            ["icf"],
            get_cache_dir_fn=lambda: only_per_run_dir,
        )
        is True
    )
    assert not only_per_run_dir.exists()


def test_collect_run_checks_threads_custom_cache_with_progress(tmp_path: Path) -> None:
    cfg = _project(tmp_path)
    cache_dir = tmp_path / "custom-cache"
    progress_events: list[AnalysisProgressEvent] = []

    result = checks_module.collect_run_checks_result(
        cfg,
        ["variables"],
        use_cache=False,
        persist_run=False,
        progress=progress_events.append,
        get_cache_dir_fn=lambda: cache_dir,
        self_check_fn=lambda _cfg: True,
        report_detail="none",
    )

    assert result.targets
    assert progress_events

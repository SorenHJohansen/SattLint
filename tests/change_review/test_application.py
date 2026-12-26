# pyright: reportPrivateUsage=false
"""Application-seam tests for the structured Change Review result."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn

import pytest

from sattlint.application import change_review as change_review_application
from sattlint.application.change_review import (
    ChangeReviewError,
    ChangeReviewNoTargetsError,
    ChangeReviewOutputError,
    format_change_review_summary,
    run_change_review,
)
from sattlint.config.types import ConfigDict
from tests.helpers.change_review_support import build_cfg

pytestmark = pytest.mark.unit


def _no_source_problem(_cfg: ConfigDict, _target: str) -> str | None:
    return None


def test_run_change_review_returns_structured_per_target_detail(tmp_path: Path) -> None:
    output_dir = tmp_path / "configured-review"
    cfg = build_cfg(tmp_path, review_output_dir=str(output_dir))

    outcome = run_change_review(cfg, ["Demo"])

    assert outcome.output_dir == output_dir
    assert output_dir.is_dir()
    assert outcome.generated_targets == 1
    assert outcome.failed_targets == 0
    generated = outcome.generated[0]
    assert generated.target == "Demo"
    assert generated.html_path.exists()
    assert generated.html_path.parent == output_dir
    if os.name == "posix":
        assert stat.S_IMODE(output_dir.stat().st_mode) == 0o700


def test_the_extracted_formatter_matches_the_string_wrapper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = build_cfg(tmp_path)
    output_dir = tmp_path / "out"
    html_path = output_dir / "Demo - Change Review.html"

    def fake_run_review(_cfg: ConfigDict, _target: str, *, output_dir: Path) -> object:
        return SimpleNamespace(html_path=html_path)

    monkeypatch.setattr(change_review_application, "run_review", fake_run_review)

    outcome = change_review_application.run_change_review(cfg, ["Demo"], output_dir=output_dir)
    summary = change_review_application.generate_change_review(cfg, ["Demo"], output_dir=output_dir)

    assert format_change_review_summary(outcome) == summary
    assert "Demo: Demo - Change Review.html" in summary


def test_the_extracted_formatter_matches_the_string_wrapper_for_a_failed_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = build_cfg(tmp_path)
    monkeypatch.setattr(change_review_application, "review_target_source_problem", _no_source_problem)

    def fake_run_review(_cfg: ConfigDict, target: str, *, output_dir: Path) -> object:
        if target == "Bad":
            raise ValueError("target is stale")
        return SimpleNamespace(html_path=output_dir / "Good - Change Review.html")

    monkeypatch.setattr(change_review_application, "run_review", fake_run_review)

    outcome = change_review_application.run_change_review(cfg, ["Bad", "Good"], output_dir=tmp_path)
    summary = change_review_application.generate_change_review(cfg, ["Bad", "Good"], output_dir=tmp_path)

    assert format_change_review_summary(outcome) == summary
    assert "Bad: target is stale" in summary
    assert "Good: Good - Change Review.html" in summary


def test_run_change_review_collects_every_target_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = build_cfg(tmp_path)
    monkeypatch.setattr(change_review_application, "review_target_source_problem", _no_source_problem)

    def fake_run_review(_cfg: ConfigDict, target: str, *, output_dir: Path) -> NoReturn:
        raise ValueError(f"{target} is stale")

    monkeypatch.setattr(change_review_application, "run_review", fake_run_review)

    outcome = run_change_review(cfg, ["Bad", "Worse"], output_dir=tmp_path / "out")

    assert outcome.generated == ()
    assert outcome.generated_targets == 0
    assert outcome.failed_targets == 2
    assert [(failure.target, failure.message) for failure in outcome.failures] == [
        ("Bad", "Bad is stale"),
        ("Worse", "Worse is stale"),
    ]


def test_run_change_review_rejects_a_target_without_a_draft_s_source(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    (Path(str(cfg["program_dir"])) / "Demo.s").unlink()
    output_dir = tmp_path / "out"

    with pytest.raises(ChangeReviewError, match="requires a draft \\.s source"):
        run_change_review(cfg, ["Demo"], output_dir=output_dir)

    assert not output_dir.exists()


def test_run_change_review_keeps_valid_targets_when_another_has_no_draft_source(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    (Path(str(cfg["program_dir"])) / "Ghost.x").write_text("official placeholder", encoding="utf-8")
    cfg["analyzed_programs_and_libraries"] = ["Demo", "Ghost"]
    output_dir = tmp_path / "out"

    outcome = run_change_review(cfg, ["Demo", "Ghost"], output_dir=output_dir)

    assert outcome.generated_targets == 1
    assert outcome.generated[0].target == "Demo"
    assert outcome.failed_targets == 1
    assert outcome.failures[0].target == "Ghost"
    assert "requires a draft .s source" in outcome.failures[0].message
    assert output_dir.is_dir()


def test_run_change_review_requires_a_target(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    cfg["analyzed_programs_and_libraries"] = []

    with pytest.raises(ChangeReviewNoTargetsError):
        run_change_review(cfg, [])


def test_run_change_review_reports_an_unusable_output_directory(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")

    with pytest.raises(ChangeReviewOutputError):
        run_change_review(cfg, ["Demo"], output_dir=blocked)


def test_run_change_review_reports_an_unresolvable_configured_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = build_cfg(tmp_path)

    def fail(_cfg: ConfigDict) -> Path:
        raise OSError("configured directory is unusable")

    monkeypatch.setattr(change_review_application, "resolve_review_output_dir", fail)

    with pytest.raises(ChangeReviewOutputError, match="not usable: configured directory is unusable"):
        run_change_review(cfg, ["Demo"])


posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits are the subject")


def _always_default(_path: Path) -> bool:
    return True


@posix_only
def test_the_default_output_directory_is_left_alone_when_it_is_already_owner_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "default"
    directory.mkdir()
    directory.chmod(0o700)
    monkeypatch.setattr(change_review_application, "is_default_review_output_dir", _always_default)

    prepared = change_review_application._prepare_output_dir(directory)

    assert prepared == directory
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700

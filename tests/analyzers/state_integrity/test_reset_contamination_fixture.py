"""Fixture-backed regressions for implicit-latch scanning on the performance corpus."""

from __future__ import annotations

from pathlib import Path

from sattlint.analyzers.reset_contamination import detect_implicit_latching
from sattlint.reporting.variables_report import ImplicitLatchIssue, VariableIssue
from tests.helpers.project_loading import load_target_project

FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "perf_corpus" / "latching"


def _latch_issues(name: str) -> list[ImplicitLatchIssue]:
    base_picture, _graph = load_target_project(FIXTURE_DIR / f"{name}.s")
    issues: list[VariableIssue] = []
    detect_implicit_latching(base_picture, issues)
    return [issue for issue in issues if isinstance(issue, ImplicitLatchIssue)]


def test_a_long_sequential_branch_chain_keeps_a_real_latch() -> None:
    issues = _latch_issues("SequentialLatch")

    assert any(issue.variable.name == "Stage00" for issue in issues)


def test_an_sfc_sequence_keeps_a_real_latch() -> None:
    issues = _latch_issues("SequenceLatch")

    assert any(issue.variable.name == "Flag00" for issue in issues)


def test_a_record_field_keeps_a_real_latch() -> None:
    issues = _latch_issues("RecordLatch")

    assert any(issue.variable.name == "Data" and issue.field_path == "Armed" for issue in issues)

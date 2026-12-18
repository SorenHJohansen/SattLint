# pyright: reportPrivateUsage=false
"""The run store reuses the serialization it measures for the size cap."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from sattlint.findings.analysis import AnalysisFinding
from sattlint.runs import RunAnalyzerRecord, RunRecord, RunTargetRecord, save_run
from sattlint.runs import io as runs_io


def _record() -> RunRecord:
    return RunRecord(
        run_id="",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="Demo",
        targets=(
            RunTargetRecord(
                target_name="Demo",
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        issue_count=1,
                        findings=(AnalysisFinding(kind="unused", message="unused variable", module_path=("Demo",)),),
                    ),
                ),
            ),
        ),
    )


def test_save_run_serializes_the_record_once_for_the_cap_and_the_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    real_serialize = runs_io._serialized_text

    def counting_serialize(payload: object) -> str:
        calls.append(payload)
        return real_serialize(payload)

    monkeypatch.setattr(runs_io, "_serialized_text", counting_serialize)

    stored = save_run(_record(), runs_dir=tmp_path)

    # One serialization measures the record against the cap, and one writes the
    # summary sidecar. The record payload itself is not serialized again.
    assert len(calls) == 2
    record_payload = cast(dict[str, object], calls[0])
    assert record_payload.get("run_id") == stored.run_id
    written = (tmp_path / f"{stored.run_id}.json").read_bytes()
    assert written == real_serialize(record_payload).encode("utf-8")


def test_save_run_still_truncates_after_reusing_the_measured_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cap = 8 * 1024
    monkeypatch.setattr(runs_io, "RUN_RECORD_MAX_BYTES", cap)
    findings = tuple(
        AnalysisFinding(kind="unused", message=f"finding {index} " + "x" * 1000, module_path=("Demo",))
        for index in range(50)
    )
    record = RunRecord(
        run_id="",
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="Demo",
        targets=(
            RunTargetRecord(
                target_name="Demo",
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        issue_count=len(findings),
                        findings=findings,
                    ),
                ),
            ),
        ),
    )

    stored = save_run(record, runs_dir=tmp_path)

    assert stored.truncated is True
    written = (tmp_path / f"{stored.run_id}.json").read_bytes()
    assert len(written) <= cap
    assert stored.reported_occurrences == len(findings)

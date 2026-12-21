"""The cache keeps its current working set and drops what it can never read again."""

from __future__ import annotations

from pathlib import Path

from sattlint.cache.classes import AnalysisReportCache


def test_a_payload_written_before_the_versioned_layout_is_removed(tmp_path: Path) -> None:
    root = tmp_path / "analysis_reports"
    root.mkdir()
    stray = root / "stray.pickle"
    stray.write_bytes(b"x")

    cache = AnalysisReportCache(tmp_path)

    assert not stray.exists()
    assert cache.cache_dir.is_dir()


def test_the_current_generation_is_kept(tmp_path: Path) -> None:
    cache = AnalysisReportCache(tmp_path)
    kept = cache.cache_dir / "kept.pickle"
    kept.write_bytes(b"x")

    AnalysisReportCache(tmp_path)

    assert kept.exists()

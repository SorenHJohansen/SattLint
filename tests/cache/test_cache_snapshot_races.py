# pyright: reportPrivateUsage=false
"""A cache write must describe the bytes the expensive step actually read.

A manifest captured after a parse or an analysis describes whatever is on disk
at that moment, not what the cached graph or report was built from. An edit in
between would otherwise bless the older result with the newer snapshot, and the
next run would serve it indefinitely.
"""

from __future__ import annotations

from pathlib import Path
from typing import TypeIs

from sattlint import cache as cache_module
from sattlint.cache import AnalysisReportCache
from sattlint.cache.classes import ASTCache
from sattlint.models.cache_provenance import CacheProvenance
from sattlint.models.project_graph import ProjectGraph
from sattlint.project.cache import run_with_analysis_report_cache


def _source(tmp_path: Path, text: str = "x := 1;") -> Path:
    source = tmp_path / "mod.sl"
    source.write_text(text, encoding="utf-8")
    return source


def _stored_payload(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def _payload(cache: ASTCache, key: str) -> dict[str, object] | None:
    payload = cache.load_validated(key)
    return payload if _stored_payload(payload) else None


def test_an_ast_entry_is_refused_when_a_source_changed_after_the_snapshot(tmp_path: Path) -> None:
    source = _source(tmp_path, "x := 1;")
    cache = ASTCache(tmp_path / "caches")
    # The parse read these bytes; the graph below describes them.
    snapshot = cache_module._snapshot_manifest([source])
    assert snapshot is not None

    source.write_text("y := 2;", encoding="utf-8")
    cache.save("key", project={"generation": 1}, files=[source], snapshot=snapshot)

    assert cache.has_payload("key") is False
    assert cache.has_cache_artifact("key") is False
    assert _payload(cache, "key") is None

    # The next run starts from the bytes on disk and writes a coherent entry.
    current = cache_module._snapshot_manifest([source])
    assert current is not None
    cache.save("key", project={"generation": 2}, files=[source], snapshot=current)
    payload = _payload(cache, "key")
    assert payload is not None and payload["project"] == {"generation": 2}


def test_an_ast_entry_with_an_unchanged_snapshot_is_written(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = ASTCache(tmp_path / "caches")
    snapshot = cache_module._snapshot_manifest([source])

    cache.save("key", project={"generation": 1}, files=[source], snapshot=snapshot)

    payload = _payload(cache, "key")
    assert payload is not None and payload["project"] == {"generation": 1}
    assert cache.manifest_paths("key") == {source}


def test_a_report_entry_is_refused_when_a_source_changed_after_the_snapshot(tmp_path: Path) -> None:
    source = _source(tmp_path)
    cache = AnalysisReportCache(tmp_path / "caches")
    snapshot = cache_module._snapshot_manifest([source])
    assert snapshot is not None

    source.write_text("y := 2;", encoding="utf-8")
    assert cache.save("key", report={"report": "old"}, files=[source], snapshot=snapshot) is False

    assert cache.load("key") is None

    current = cache_module._snapshot_manifest([source])
    assert current is not None
    assert cache.save("key", report={"report": "new"}, files=[source], snapshot=current) is True
    payload = cache.load("key")
    assert payload is not None
    assert _stored_payload(payload) and payload["report"] == {"report": "new"}


def test_the_report_run_refuses_a_report_built_before_the_edit(tmp_path: Path) -> None:
    """The loader-level path: an edit during the analyzer is not blessed."""
    source = _source(tmp_path, "x := 1;")
    graph = ProjectGraph(
        cache_provenance=CacheProvenance(
            analysis_cache_key="project-key",
            analysis_manifest_files=frozenset({source}),
        )
    )
    cache = AnalysisReportCache(tmp_path / "caches")
    key = cache_module.compute_analysis_report_cache_key("project-key", "variables")
    runs: list[str] = []

    def first_run() -> dict[str, object]:
        runs.append("first")
        source.write_text("y := 2;", encoding="utf-8")
        return {"report": "old"}

    report = run_with_analysis_report_cache(
        graph,
        report_cache=cache,
        analyzer_cache_key="variables",
        run_fn=first_run,
        compute_analysis_report_cache_key_fn=cache_module.compute_analysis_report_cache_key,
    )

    assert report == {"report": "old"}
    assert runs == ["first"]
    assert cache.load(key) is None

    def second_run() -> dict[str, object]:
        runs.append("second")
        return {"report": "new"}

    assert run_with_analysis_report_cache(
        graph,
        report_cache=cache,
        analyzer_cache_key="variables",
        run_fn=second_run,
        compute_analysis_report_cache_key_fn=cache_module.compute_analysis_report_cache_key,
    ) == {"report": "new"}
    assert runs == ["first", "second"]
    payload = cache.load(key)
    assert payload is not None
    assert _stored_payload(payload) and payload["report"] == {"report": "new"}

    # The coherent entry is now served without running the analyzer again.
    assert run_with_analysis_report_cache(
        graph,
        report_cache=cache,
        analyzer_cache_key="variables",
        run_fn=lambda: runs.append("third") or {"report": "never"},
        compute_analysis_report_cache_key_fn=cache_module.compute_analysis_report_cache_key,
    ) == {"report": "new"}
    assert runs == ["first", "second"]

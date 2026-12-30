"""Slice 6 expansion: per-unit cache tests for newly enabled UNIT-scope analyzers.

Proves that dataflow, cyclomatic-complexity, comment-code, and module-layout
produce byte-identical findings on a warm cache hit and miss correctly when
the unit source changes.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from sattlint.analyzers._registry_specs import build_default_analyzers
from sattlint.analyzers.framework import AnalyzerSpec
from sattlint.cache import UnitResultCache, compute_unit_result_cache_key
from sattlint.findings.analysis import AnalysisFinding

# Test digests must stay filename-safe: UnitResultCache embeds the unit
# snapshot digest in the entry filename, and characters such as ":" are
# illegal in Windows filenames, which turns every warm hit into a miss there.
# Production digests are plain hex; keep test digests colon-free too.


def _spec(key: str) -> AnalyzerSpec:
    specs = {s.key: s for s in build_default_analyzers()}
    return specs[key]


def _make_findings(kind: str) -> list[AnalysisFinding]:
    return [
        AnalysisFinding(
            kind=kind,
            message=f"{kind} finding in Main",
            module_path=("Main", "Module1"),
            severity="warning",
            file="/project/Main.s",
            line=10,
            column=5,
        ),
        AnalysisFinding(
            kind=kind,
            message=f"{kind} second finding",
            module_path=("Main",),
            severity="info",
            file="/project/Main.s",
            line=20,
        ),
    ]


def _assert_findings_identical(
    cold: list[AnalysisFinding],
    warm: list[AnalysisFinding],
) -> None:
    assert len(warm) == len(cold)
    for c, w in zip(cold, warm, strict=True):
        assert w.kind == c.kind
        assert w.message == c.message
        assert w.module_path == c.module_path
        assert w.severity == c.severity
        assert w.file == c.file
        assert w.line == c.line
        assert w.column == c.column


class TestDataflowCache:
    """dataflow: UNIT scope, no artifacts, foundation-only shared state."""

    def test_warm_hit_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _spec("dataflow")
            assert spec.result_cache_version == "1"

            cold_findings = _make_findings("dataflow.dead_overwrite")
            digest = "sha256-dataflow-unit-v1"
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=cold_findings,
            )

            warm_cache = UnitResultCache(Path(tmpdir))
            loaded = warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=digest,
                entry_digest=entry,
            )
            assert loaded is not None
            assert warm_cache.hits == 1
            warm_findings = [cf.to_finding() for cf in loaded.findings]
            _assert_findings_identical(cold_findings, warm_findings)

    def test_edit_miss(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _spec("dataflow")

            findings = _make_findings("dataflow.dead_overwrite")
            old_digest = "sha256-dataflow-old"
            new_digest = "sha256-dataflow-new"

            old_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=old_digest)
            new_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=new_digest)

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=old_digest,
                entry_digest=old_entry,
                findings=findings,
            )

            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=new_digest,
                entry_digest=new_entry,
            )
            assert loaded is None
            assert cache.misses == 1


class TestCyclomaticComplexityCache:
    """cyclomatic-complexity: UNIT scope, no artifacts, no shared state."""

    def test_warm_hit_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _spec("cyclomatic-complexity")
            assert spec.result_cache_version == "1"

            cold_findings = _make_findings("module.cyclomatic_complexity")
            digest = "sha256-cyclo-unit-v1"
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=cold_findings,
            )

            warm_cache = UnitResultCache(Path(tmpdir))
            loaded = warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=digest,
                entry_digest=entry,
            )
            assert loaded is not None
            assert warm_cache.hits == 1
            warm_findings = [cf.to_finding() for cf in loaded.findings]
            _assert_findings_identical(cold_findings, warm_findings)

    def test_edit_miss(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _spec("cyclomatic-complexity")

            findings = _make_findings("module.cyclomatic_complexity")
            old_digest = "sha256-cyclo-old"
            new_digest = "sha256-cyclo-new"

            old_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=old_digest)
            new_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=new_digest)

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=old_digest,
                entry_digest=old_entry,
                findings=findings,
            )

            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=new_digest,
                entry_digest=new_entry,
            )
            assert loaded is None
            assert cache.misses == 1


class TestCommentCodeCache:
    """comment-code: UNIT scope, no artifacts, no shared state."""

    def test_warm_hit_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _spec("comment-code")
            assert spec.result_cache_version == "1"

            cold_findings = _make_findings("comment_code")
            digest = "sha256-comment-unit-v1"
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=cold_findings,
            )

            warm_cache = UnitResultCache(Path(tmpdir))
            loaded = warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=digest,
                entry_digest=entry,
            )
            assert loaded is not None
            assert warm_cache.hits == 1
            warm_findings = [cf.to_finding() for cf in loaded.findings]
            _assert_findings_identical(cold_findings, warm_findings)

    def test_edit_miss(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _spec("comment-code")

            findings = _make_findings("comment_code")
            old_digest = "sha256-comment-old"
            new_digest = "sha256-comment-new"

            old_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=old_digest)
            new_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=new_digest)

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=old_digest,
                entry_digest=old_entry,
                findings=findings,
            )

            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=new_digest,
                entry_digest=new_entry,
            )
            assert loaded is None
            assert cache.misses == 1


class TestModuleLayoutCache:
    """module-layout: UNIT scope, GRAPHICS artifact, no shared state."""

    def test_warm_hit_byte_identical(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _spec("module-layout")
            assert spec.result_cache_version == "1"

            cold_findings = _make_findings("module_layout.size_off_grid")
            digest = "sha256-layout-unit-v1"
            entry = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=digest,
                graphics_digest="sha256-graphics-v1",
            )

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=cold_findings,
            )

            warm_cache = UnitResultCache(Path(tmpdir))
            loaded = warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=digest,
                entry_digest=entry,
            )
            assert loaded is not None
            assert warm_cache.hits == 1
            warm_findings = [cf.to_finding() for cf in loaded.findings]
            _assert_findings_identical(cold_findings, warm_findings)

    def test_edit_miss(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _spec("module-layout")

            findings = _make_findings("module_layout.size_off_grid")
            old_digest = "sha256-layout-old"
            new_digest = "sha256-layout-new"

            old_entry = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=old_digest,
                graphics_digest="sha256-graphics-v1",
            )
            new_entry = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=new_digest,
                graphics_digest="sha256-graphics-v1",
            )

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=old_digest,
                entry_digest=old_entry,
                findings=findings,
            )

            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=new_digest,
                entry_digest=new_entry,
            )
            assert loaded is None
            assert cache.misses == 1

    def test_graphics_change_miss(self) -> None:
        """A graphics companion edit invalidates module-layout cache entries."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _spec("module-layout")

            findings = _make_findings("module_layout.size_off_grid")
            unit_digest = "sha256-layout-unit"

            entry_g1 = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=unit_digest,
                graphics_digest="sha256-graphics-v1",
            )
            entry_g2 = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=unit_digest,
                graphics_digest="sha256-graphics-v2",
            )

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry_g1,
                findings=findings,
            )

            # Same unit source, changed graphics: miss
            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry_g2,
            )
            assert loaded is None
            assert cache.misses == 1


class TestMultipleUnitsIndependentEntries:
    """Each enabled analyzer caches per-unit independently."""

    def test_edit_one_unit_others_unaffected(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            for analyzer_key, finding_kind in (
                ("dataflow", "dataflow.dead_overwrite"),
                ("cyclomatic-complexity", "module.cyclomatic_complexity"),
                ("comment-code", "comment_code"),
            ):
                cache = UnitResultCache(Path(tmpdir))
                spec = _spec(analyzer_key)

                units: dict[str, str] = {
                    "Main": "sha256-main-v1",
                    "Module1": "sha256-mod1-v1",
                }

                for unit_key, digest in units.items():
                    entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
                    cache.save(
                        spec,
                        unit_key=unit_key,
                        unit_snapshot_digest=digest,
                        entry_digest=entry,
                        findings=_make_findings(finding_kind),
                    )

                # Edit Module1 only
                edited_digest = "sha256-mod1-v2"
                edited_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=edited_digest)
                loaded = cache.load(
                    spec,
                    unit_key="Module1",
                    unit_snapshot_digest=edited_digest,
                    entry_digest=edited_entry,
                )
                assert loaded is None, f"{analyzer_key}: Module1 should miss after edit"

                # Main still hits
                main_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=units["Main"])
                loaded = cache.load(
                    spec,
                    unit_key="Main",
                    unit_snapshot_digest=units["Main"],
                    entry_digest=main_entry,
                )
                assert loaded is not None, f"{analyzer_key}: Main should still hit"

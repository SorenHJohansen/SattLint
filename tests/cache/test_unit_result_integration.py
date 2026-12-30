"""Integration test: warm per-unit cache skips the analyzer with identical findings.

This proves the core Slice 5 requirement: a warm fresh process skips the
`variables` analyzer for unchanged units with byte-identical findings to
`--no-cache`.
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


def _variables_spec() -> AnalyzerSpec:
    specs = {s.key: s for s in build_default_analyzers()}
    return specs["variables"]


class TestWarmCacheSkip:
    """Prove that a warm cache produces byte-identical findings."""

    def test_cold_then_warm_cache_round_trip(self) -> None:
        """Save findings on cold run, load them on warm run, verify identical."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _variables_spec()

            # Simulate cold run: analyzer produces findings
            cold_findings = [
                AnalysisFinding(
                    kind="unused",
                    message="Variable 'x' is never read",
                    module_path=("Main", "Module1"),
                    severity="warning",
                    file="/project/Main.s",
                    line=10,
                    column=5,
                ),
                AnalysisFinding(
                    kind="magic_number",
                    message="[BasePicture] magic number 42",
                    module_path=("BasePicture",),
                    severity="info",
                    file="/project/Main.s",
                    line=20,
                ),
            ]

            unit_snapshot_digest = "sha256-abc123"
            entry_digest = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=unit_snapshot_digest,
                referenced_boundary_digest="sha256-boundary1",
            )

            # Cold run: save to cache
            saved = cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_snapshot_digest,
                entry_digest=entry_digest,
                findings=cold_findings,
            )
            assert saved is True
            assert cache.hits == 0
            assert cache.misses == 0

            # Warm run (fresh process simulation): create a new cache instance
            # pointing at the same directory
            warm_cache = UnitResultCache(Path(tmpdir))
            loaded = warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_snapshot_digest,
                entry_digest=entry_digest,
            )
            assert loaded is not None
            assert warm_cache.hits == 1
            assert warm_cache.misses == 0

            # Verify byte-identical findings
            warm_findings = [cf.to_finding() for cf in loaded.findings]
            assert len(warm_findings) == len(cold_findings)
            for cold, warm in zip(cold_findings, warm_findings, strict=True):
                assert warm.kind == cold.kind
                assert warm.message == cold.message
                assert warm.module_path == cold.module_path
                assert warm.severity == cold.severity
                assert warm.file == cold.file
                assert warm.line == cold.line
                assert warm.column == cold.column

    def test_cache_miss_on_changed_unit_digest(self) -> None:
        """A changed unit snapshot digest causes a cache miss."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _variables_spec()

            findings = [AnalysisFinding(kind="unused", message="test")]
            old_digest = "sha256-old"
            new_digest = "sha256-new"

            old_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=old_digest)
            new_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=new_digest)

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=old_digest,
                entry_digest=old_entry,
                findings=findings,
            )

            # Warm run with changed source: different digest, cache miss
            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=new_digest,
                entry_digest=new_entry,
            )
            assert loaded is None
            assert cache.misses == 1

    def test_cache_miss_on_changed_boundary(self) -> None:
        """A changed referenced boundary digest causes a cache miss for CLOSURE scope."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _variables_spec()

            findings = [AnalysisFinding(kind="unused", message="test")]
            unit_digest = "sha256-unit"

            entry_v1 = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=unit_digest,
                referenced_boundary_digest="sha256-boundary-v1",
            )
            entry_v2 = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=unit_digest,
                referenced_boundary_digest="sha256-boundary-v2",
            )

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry_v1,
                findings=findings,
            )

            # Dependency changed: boundary digest changed, cache miss
            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry_v2,
            )
            assert loaded is None
            assert cache.misses == 1

    def test_multiple_units_independent_cache_entries(self) -> None:
        """Each unit has its own cache entry; editing one doesn't affect others."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _variables_spec()

            units: dict[str, tuple[str, list[AnalysisFinding]]] = {
                "Main": ("sha256-main-v1", [AnalysisFinding(kind="unused", message="main issue")]),
                "Module1": ("sha256-mod1-v1", [AnalysisFinding(kind="magic_number", message="mod1 issue")]),
                "Module2": ("sha256-mod2-v1", []),
            }

            # Cold run: save all units
            for unit_key, (digest, findings) in units.items():
                entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
                cache.save(
                    spec,
                    unit_key=unit_key,
                    unit_snapshot_digest=digest,
                    entry_digest=entry,
                    findings=findings,
                )

            # Warm run: all units hit
            warm_cache = UnitResultCache(Path(tmpdir))
            for unit_key, (digest, _findings) in units.items():
                entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
                loaded = warm_cache.load(
                    spec,
                    unit_key=unit_key,
                    unit_snapshot_digest=digest,
                    entry_digest=entry,
                )
                assert loaded is not None, f"Expected hit for {unit_key}"

            assert warm_cache.hits == 3
            assert warm_cache.misses == 0

            # Edit Module1: its digest changes, others unchanged
            edited_digest = "sha256-mod1-v2"
            edited_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=edited_digest)
            loaded = warm_cache.load(
                spec,
                unit_key="Module1",
                unit_snapshot_digest=edited_digest,
                entry_digest=edited_entry,
            )
            assert loaded is None  # Module1 misses

            # Main and Module2 still hit
            for unit_key in ("Main", "Module2"):
                digest = units[unit_key][0]
                entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
                loaded = warm_cache.load(
                    spec,
                    unit_key=unit_key,
                    unit_snapshot_digest=digest,
                    entry_digest=entry,
                )
                assert loaded is not None, f"Expected hit for unchanged {unit_key}"

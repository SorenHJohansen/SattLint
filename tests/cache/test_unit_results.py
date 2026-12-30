"""Tests for the per-unit analyzer result cache."""

from __future__ import annotations

import tempfile
from pathlib import Path

from sattlint.analyzers.framework import (
    AnalysisContext,
    AnalyzerInputArtifact,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
    AnalyzerSpec,
    Report,
)
from sattlint.cache import (
    CachedFinding,
    UnitResultCache,
    compute_unit_result_cache_key,
    unit_result_cache_generation,
)
from sattlint.findings.analysis import AnalysisFinding


def _noop_run(context: AnalysisContext) -> Report:
    raise NotImplementedError


def _make_spec(
    *,
    key: str = "variables",
    input_scope: AnalyzerInputScope = AnalyzerInputScope.CLOSURE,
    output_granularity: AnalyzerOutputGranularity = AnalyzerOutputGranularity.PER_UNIT,
    input_artifacts: tuple[AnalyzerInputArtifact, ...] = (),
    result_cache_version: str = "1",
) -> AnalyzerSpec:
    return AnalyzerSpec(
        key=key,
        name="Test analyzer",
        description="Test",
        run=_noop_run,
        version="2026-12-25-test-1",
        input_scope=input_scope,
        output_granularity=output_granularity,
        input_artifacts=input_artifacts,
        result_cache_version=result_cache_version,
    )


class TestUnitResultCacheGeneration:
    def test_generation_includes_versions(self) -> None:
        gen = unit_result_cache_generation()
        assert gen.startswith("v1-s1-m1-f")
        assert "-p" in gen


class TestComputeUnitResultCacheKey:
    def test_key_is_deterministic(self) -> None:
        spec = _make_spec()
        key1 = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
        key2 = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
        assert key1 == key2
        assert len(key1) == 64

    def test_different_unit_digest_produces_different_key(self) -> None:
        spec = _make_spec()
        key1 = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
        key2 = compute_unit_result_cache_key(spec, unit_snapshot_digest="def456")
        assert key1 != key2

    def test_different_analyzer_produces_different_key(self) -> None:
        spec1 = _make_spec(key="variables")
        spec2 = _make_spec(key="dataflow")
        key1 = compute_unit_result_cache_key(spec1, unit_snapshot_digest="abc123")
        key2 = compute_unit_result_cache_key(spec2, unit_snapshot_digest="abc123")
        assert key1 != key2

    def test_result_cache_version_affects_key(self) -> None:
        spec1 = _make_spec(result_cache_version="1")
        spec2 = _make_spec(result_cache_version="2")
        key1 = compute_unit_result_cache_key(spec1, unit_snapshot_digest="abc123")
        key2 = compute_unit_result_cache_key(spec2, unit_snapshot_digest="abc123")
        assert key1 != key2

    def test_referenced_boundary_included_for_closure_scope(self) -> None:
        spec = _make_spec(input_scope=AnalyzerInputScope.CLOSURE)
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            referenced_boundary_digest="boundary1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            referenced_boundary_digest="boundary2",
        )
        assert key1 != key2

    def test_sidecar_digest_included_when_declared(self) -> None:
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.SIDECAR,))
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            sidecar_digest="side1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            sidecar_digest="side2",
        )
        assert key1 != key2

    def test_sidecar_digest_ignored_when_not_declared(self) -> None:
        spec = _make_spec(input_artifacts=())
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            sidecar_digest="side1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            sidecar_digest="side2",
        )
        assert key1 == key2

    def test_graphics_digest_included_when_declared(self) -> None:
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.GRAPHICS,))
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            graphics_digest="gfx1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            graphics_digest="gfx2",
        )
        assert key1 != key2

    def test_graphics_digest_ignored_when_not_declared(self) -> None:
        spec = _make_spec(input_artifacts=())
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            graphics_digest="gfx1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            graphics_digest="gfx2",
        )
        assert key1 == key2

    def test_distribution_digest_included_when_declared(self) -> None:
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.DISTRIBUTION,))
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            distribution_digest="dist1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            distribution_digest="dist2",
        )
        assert key1 != key2

    def test_distribution_digest_ignored_when_not_declared(self) -> None:
        spec = _make_spec(input_artifacts=())
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            distribution_digest="dist1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            distribution_digest="dist2",
        )
        assert key1 == key2

    def test_icf_digest_included_when_declared(self) -> None:
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.ICF,))
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            icf_digest="icf1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            icf_digest="icf2",
        )
        assert key1 != key2

    def test_icf_digest_ignored_when_not_declared(self) -> None:
        spec = _make_spec(input_artifacts=())
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            icf_digest="icf1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            icf_digest="icf2",
        )
        assert key1 == key2

    def test_invocation_path_digest_included_when_declared(self) -> None:
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.INVOCATION_PATHS,))
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            invocation_path_digest="inv1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            invocation_path_digest="inv2",
        )
        assert key1 != key2

    def test_invocation_path_digest_ignored_when_not_declared(self) -> None:
        spec = _make_spec(input_artifacts=())
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            invocation_path_digest="inv1",
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            invocation_path_digest="inv2",
        )
        assert key1 == key2

    def test_scope_aware_invalidation_sidecar_change_only_affects_sidecar_analyzers(self) -> None:
        """Changing the sidecar digest invalidates only analyzers declaring SIDECAR."""
        sidecar_spec = _make_spec(key="with-sidecar", input_artifacts=(AnalyzerInputArtifact.SIDECAR,))
        plain_spec = _make_spec(key="without-sidecar", input_artifacts=())

        # Baseline: same unit, same sidecar
        base_sidecar = compute_unit_result_cache_key(
            sidecar_spec, unit_snapshot_digest="unit1", sidecar_digest="side-v1"
        )
        base_plain = compute_unit_result_cache_key(plain_spec, unit_snapshot_digest="unit1", sidecar_digest="side-v1")

        # Sidecar changes
        changed_sidecar = compute_unit_result_cache_key(
            sidecar_spec, unit_snapshot_digest="unit1", sidecar_digest="side-v2"
        )
        changed_plain = compute_unit_result_cache_key(
            plain_spec, unit_snapshot_digest="unit1", sidecar_digest="side-v2"
        )

        assert base_sidecar != changed_sidecar, "SIDECAR analyzer must miss on sidecar change"
        assert base_plain == changed_plain, "non-SIDECAR analyzer must not miss on sidecar change"

    def test_scope_aware_invalidation_graphics_change_only_affects_graphics_analyzers(self) -> None:
        """Changing the graphics digest invalidates only analyzers declaring GRAPHICS."""
        graphics_spec = _make_spec(key="with-graphics", input_artifacts=(AnalyzerInputArtifact.GRAPHICS,))
        plain_spec = _make_spec(key="without-graphics", input_artifacts=())

        base_graphics = compute_unit_result_cache_key(
            graphics_spec, unit_snapshot_digest="unit1", graphics_digest="gfx-v1"
        )
        base_plain = compute_unit_result_cache_key(plain_spec, unit_snapshot_digest="unit1", graphics_digest="gfx-v1")

        changed_graphics = compute_unit_result_cache_key(
            graphics_spec, unit_snapshot_digest="unit1", graphics_digest="gfx-v2"
        )
        changed_plain = compute_unit_result_cache_key(
            plain_spec, unit_snapshot_digest="unit1", graphics_digest="gfx-v2"
        )

        assert base_graphics != changed_graphics, "GRAPHICS analyzer must miss on graphics change"
        assert base_plain == changed_plain, "non-GRAPHICS analyzer must not miss on graphics change"

    def test_scope_aware_invalidation_all_artifacts_independent(self) -> None:
        """Each artifact digest independently affects only its declaring analyzers."""
        all_artifacts = (
            AnalyzerInputArtifact.SIDECAR,
            AnalyzerInputArtifact.GRAPHICS,
            AnalyzerInputArtifact.DISTRIBUTION,
            AnalyzerInputArtifact.ICF,
            AnalyzerInputArtifact.INVOCATION_PATHS,
        )
        full_spec = _make_spec(key="full", input_artifacts=all_artifacts)
        empty_spec = _make_spec(key="empty", input_artifacts=())

        def _key(spec: AnalyzerSpec, **overrides: str) -> str:
            params: dict[str, str] = {
                "sidecar_digest": "s1",
                "graphics_digest": "g1",
                "distribution_digest": "d1",
                "icf_digest": "i1",
                "invocation_path_digest": "p1",
            }
            params.update(overrides)
            return compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest="u1",
                sidecar_digest=params["sidecar_digest"],
                graphics_digest=params["graphics_digest"],
                distribution_digest=params["distribution_digest"],
                icf_digest=params["icf_digest"],
                invocation_path_digest=params["invocation_path_digest"],
            )

        base_full = _key(full_spec)
        base_empty = _key(empty_spec)

        # Changing any single artifact must change the full spec key but not the empty spec key
        for artifact_key in (
            "sidecar_digest",
            "graphics_digest",
            "distribution_digest",
            "icf_digest",
            "invocation_path_digest",
        ):
            changed_full = _key(full_spec, **{artifact_key: "changed"})
            changed_empty = _key(empty_spec, **{artifact_key: "changed"})
            assert base_full != changed_full, f"full spec must miss when {artifact_key} changes"
            assert base_empty == changed_empty, f"empty spec must not miss when {artifact_key} changes"

    def test_settings_fingerprint_affects_key(self) -> None:
        spec = _make_spec()
        key1 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            analyzer_settings={"threshold": 3},
        )
        key2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="abc123",
            analyzer_settings={"threshold": 5},
        )
        assert key1 != key2


class TestCachedFinding:
    def test_round_trip(self) -> None:
        original = AnalysisFinding(
            kind="unused",
            message="Variable 'x' is never read",
            module_path=("Main", "Module1"),
            rule_id="var-001",
            severity="warning",
            explanation="Unused variables add noise",
            suggestion="Remove or use the variable",
            file="/path/to/file.s",
            line=10,
            column=5,
            end_line=10,
            data={"key": "value"},
        )
        cached = CachedFinding.from_finding(original)
        restored = cached.to_finding()
        assert restored.kind == original.kind
        assert restored.message == original.message
        assert restored.module_path == original.module_path
        assert restored.rule_id == original.rule_id
        assert restored.severity == original.severity
        assert restored.explanation == original.explanation
        assert restored.suggestion == original.suggestion
        assert restored.file == original.file
        assert restored.line == original.line
        assert restored.column == original.column
        assert restored.end_line == original.end_line
        assert dict(restored.data) == dict(original.data)

    def test_round_trip_with_none_fields(self) -> None:
        original = AnalysisFinding(kind="unused", message="test")
        cached = CachedFinding.from_finding(original)
        restored = cached.to_finding()
        assert restored.kind == original.kind
        assert restored.message == original.message
        assert restored.module_path == ()
        assert restored.severity is None
        assert restored.line is None


class TestUnitResultCache:
    def test_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _make_spec()
            finding = AnalysisFinding(kind="unused", message="test", module_path=("Main",))
            entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")

            saved = cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
                findings=[finding],
            )
            assert saved is True

            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
            )
            assert loaded is not None
            assert loaded.analyzer_key == "variables"
            assert loaded.unit_key == "Main"
            assert len(loaded.findings) == 1
            assert loaded.findings[0].kind == "unused"
            assert loaded.findings[0].message == "test"
            assert cache.hits == 1
            assert cache.misses == 0

    def test_load_miss_on_missing_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _make_spec()
            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest="nonexistent",
            )
            assert loaded is None
            assert cache.misses == 1
            assert cache.hits == 0

    def test_load_miss_on_key_digest_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _make_spec()
            finding = AnalysisFinding(kind="unused", message="test")
            entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
                findings=[finding],
            )

            # Try to load with a different entry digest
            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest="wrong-digest",
            )
            assert loaded is None
            assert cache.misses == 1

    def test_load_miss_on_unit_key_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _make_spec()
            finding = AnalysisFinding(kind="unused", message="test")
            entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
                findings=[finding],
            )

            # Try to load with a different unit key
            loaded = cache.load(
                spec,
                unit_key="Other",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
            )
            assert loaded is None
            assert cache.corrupt_records == 1

    def test_save_with_shared_facts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _make_spec()
            entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
                findings=[],
                shared_facts={"count": 42, "name": "test"},
            )

            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
            )
            assert loaded is not None
            assert loaded.shared_facts == {"count": 42, "name": "test"}

    def test_clear_analyzer(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _make_spec()
            entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")

            cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
                findings=[],
            )

            removed = cache.clear_analyzer("variables")
            assert removed == 1

            loaded = cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
            )
            assert loaded is None

    def test_clear_nonexistent_analyzer(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            removed = cache.clear_analyzer("nonexistent")
            assert removed == 0

    def test_multiple_units(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir))
            spec = _make_spec()

            for unit_name in ("Main", "Module1", "Module2"):
                digest = compute_unit_result_cache_key(spec, unit_snapshot_digest=f"digest-{unit_name}")
                cache.save(
                    spec,
                    unit_key=unit_name,
                    unit_snapshot_digest=f"digest-{unit_name}",
                    entry_digest=digest,
                    findings=[AnalysisFinding(kind="unused", message=f"issue in {unit_name}")],
                )

            for unit_name in ("Main", "Module1", "Module2"):
                digest = compute_unit_result_cache_key(spec, unit_snapshot_digest=f"digest-{unit_name}")
                loaded = cache.load(
                    spec,
                    unit_key=unit_name,
                    unit_snapshot_digest=f"digest-{unit_name}",
                    entry_digest=digest,
                )
                assert loaded is not None
                assert loaded.unit_key == unit_name

            assert cache.hits == 3
            assert cache.misses == 0

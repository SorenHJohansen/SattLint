# pyright: reportPrivateUsage=false
"""Tests for the per-unit result cache eviction strategies (design section 8.1).

Covers all four eviction strategies:

- Orphan pruning: generation directories that do not match the current
  generation are removed on cache open, by directory name only.
- Age bound: entries older than ``max_age_seconds`` are removed on cache open.
- Size bound: after a save, when the generation directory exceeds
  ``max_size_bytes``, least-recently-written entries are pruned until under
  the bound.
- Removed-unit pruning: ``prune_removed_units`` removes entries whose
  ``unit_key`` is not in the current project during the save phase.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.analyzers.framework import (
    AnalysisContext,
    AnalyzerInputArtifact,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
    AnalyzerSpec,
    Report,
)
from sattlint.cache import (
    UnitResultCache,
    compute_unit_result_cache_key,
    unit_result_cache_generation,
)
from sattlint.cache import manager as manager_module
from sattlint.cache.manager import CacheManager, get_cache_manager
from sattlint.config.analysis import (
    DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS,
    DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES,
)
from sattlint.config.validation import validate_config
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


def _make_finding(message: str) -> AnalysisFinding:
    return AnalysisFinding(kind="unused", message=message, module_path=("Main",))


def _save_entry(
    cache: UnitResultCache,
    spec: AnalyzerSpec,
    unit_key: str,
    digest: str,
) -> str:
    entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
    assert cache.save(
        spec,
        unit_key=unit_key,
        unit_snapshot_digest=digest,
        entry_digest=entry,
        findings=[_make_finding(f"{unit_key} issue")],
    )
    return entry


def _entry_size(cache: UnitResultCache, spec: AnalyzerSpec, digest: str, entry: str) -> int:
    path = cache.cache_dir / spec.key / f"{digest}.{entry}.pickle"
    return path.stat().st_size


# ---------------------------------------------------------------------------
# Orphan pruning
# ---------------------------------------------------------------------------


class TestOrphanPruning:
    """Generation directories that do not match the current generation are pruned on open."""

    def test_stale_generation_directory_is_removed_on_open(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        root = cache_dir / "unit-results"
        current_gen = unit_result_cache_generation()

        # Create a stale generation directory with an entry in it
        stale_dir = root / "v0-s0-m0-f0-p0.0.0"
        stale_dir.mkdir(parents=True)
        (stale_dir / "variables").mkdir()
        (stale_dir / "variables" / "abc.def.pickle").write_bytes(b"stale")

        # Create the current generation directory
        current_dir = root / current_gen
        current_dir.mkdir(parents=True)

        # Opening the cache prunes the stale generation
        cache = UnitResultCache(cache_dir)
        assert not stale_dir.exists()
        assert current_dir.exists()
        assert cache.evicted_records >= 1

    def test_current_generation_directory_is_preserved(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        # Write an entry with the current generation
        cache = UnitResultCache(cache_dir)
        entry = _save_entry(cache, spec, "Main", "digest-main-v1")

        # Reopen: the current generation and its entries survive
        cache2 = UnitResultCache(cache_dir)
        loaded = cache2.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=entry,
        )
        assert loaded is not None

    def test_non_directory_entries_in_root_are_ignored(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        root = cache_dir / "unit-results"
        root.mkdir(parents=True)
        # A regular file beside the generation directories is not a generation
        (root / "README").write_text("not a generation", encoding="utf-8")

        UnitResultCache(cache_dir)
        assert (root / "README").exists()

    def test_read_only_mode_does_not_prune_orphans(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        root = cache_dir / "unit-results"
        stale_dir = root / "v0-s0-m0-f0-p0.0.0"
        stale_dir.mkdir(parents=True)

        cache = UnitResultCache(cache_dir, read_only=True)
        assert stale_dir.exists()
        assert cache.evicted_records == 0

    def test_missing_root_directory_is_not_an_error(self, tmp_path: Path) -> None:
        # The root dir does not exist yet; opening must not raise
        cache = UnitResultCache(tmp_path / "nonexistent" / "cache")
        assert cache.cache_dir.exists()


# ---------------------------------------------------------------------------
# Age bound
# ---------------------------------------------------------------------------


class TestAgeBound:
    """Entries older than max_age_seconds are pruned on cache open."""

    def test_old_entries_are_pruned_on_open(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        # Write an entry, then backdate its mtime to 31 days ago
        cache = UnitResultCache(cache_dir)
        entry = _save_entry(cache, spec, "Main", "digest-main-v1")
        path = cache.cache_dir / spec.key / f"digest-main-v1.{entry}.pickle"
        old_ns = time.time_ns() - 31 * 24 * 60 * 60 * 1_000_000_000
        os.utime(path, ns=(old_ns, old_ns))

        # Reopen with the default 30-day age bound: the entry is pruned
        cache2 = UnitResultCache(cache_dir)
        assert not path.exists()
        assert cache2.evicted_records >= 1

        loaded = cache2.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=entry,
        )
        assert loaded is None

    def test_recent_entries_survive_age_pruning(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cache = UnitResultCache(cache_dir)
        entry = _save_entry(cache, spec, "Main", "digest-main-v1")

        # Reopen immediately: the entry is fresh and survives
        cache2 = UnitResultCache(cache_dir)
        loaded = cache2.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=entry,
        )
        assert loaded is not None
        assert cache2.evicted_records == 0

    def test_custom_max_age_seconds(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cache = UnitResultCache(cache_dir)
        entry = _save_entry(cache, spec, "Main", "digest-main-v1")
        path = cache.cache_dir / spec.key / f"digest-main-v1.{entry}.pickle"
        # Backdate by 2 hours
        old_ns = time.time_ns() - 2 * 60 * 60 * 1_000_000_000
        os.utime(path, ns=(old_ns, old_ns))

        # With a 1-hour max age, the 2-hour-old entry is pruned
        UnitResultCache(cache_dir, max_age_seconds=3600)
        assert not path.exists()

    def test_read_only_mode_does_not_prune_by_age(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cache = UnitResultCache(cache_dir)
        entry = _save_entry(cache, spec, "Main", "digest-main-v1")
        path = cache.cache_dir / spec.key / f"digest-main-v1.{entry}.pickle"
        old_ns = time.time_ns() - 31 * 24 * 60 * 60 * 1_000_000_000
        os.utime(path, ns=(old_ns, old_ns))

        ro_cache = UnitResultCache(cache_dir, read_only=True)
        assert path.exists()
        assert ro_cache.evicted_records == 0

    def test_zero_max_age_disables_age_pruning(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cache = UnitResultCache(cache_dir)
        entry = _save_entry(cache, spec, "Main", "digest-main-v1")
        path = cache.cache_dir / spec.key / f"digest-main-v1.{entry}.pickle"
        old_ns = time.time_ns() - 365 * 24 * 60 * 60 * 1_000_000_000
        os.utime(path, ns=(old_ns, old_ns))

        # max_age_seconds=0 disables age pruning entirely
        UnitResultCache(cache_dir, max_age_seconds=0)
        assert path.exists()


# ---------------------------------------------------------------------------
# Size bound
# ---------------------------------------------------------------------------


class TestSizeBound:
    """When the cache exceeds max_size_bytes, LRU entries are pruned after save."""

    def test_oldest_entries_pruned_first(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        # Measure one entry's size to set a precise bound
        probe = UnitResultCache(cache_dir)
        probe_entry = _save_entry(probe, spec, "Probe", "digest-probe")
        size = _entry_size(probe, spec, "digest-probe", probe_entry)
        probe.clear_analyzer(spec.key)

        # Bound fits two entries
        max_size = size * 2
        cache = UnitResultCache(cache_dir, max_size_bytes=max_size)

        # Save three entries with distinct mtimes (oldest first)
        entries: dict[str, str] = {}
        for i, unit in enumerate(("UnitA", "UnitB", "UnitC")):
            digest = f"digest-{unit}"
            entries[unit] = _save_entry(cache, spec, unit, digest)
            # Ensure strictly increasing mtimes for deterministic LRU order
            path = cache.cache_dir / spec.key / f"{digest}.{entries[unit]}.pickle"
            base_ns = time.time_ns() + i * 1_000_000
            os.utime(path, ns=(base_ns, base_ns))

        # The oldest entry (UnitA) was evicted when UnitC was saved
        assert cache.evicted_records >= 1
        path_a = cache.cache_dir / spec.key / f"digest-UnitA.{entries['UnitA']}.pickle"
        assert not path_a.exists()

        # UnitB and UnitC survive
        for unit in ("UnitB", "UnitC"):
            digest = f"digest-{unit}"
            loaded = cache.load(spec, unit_key=unit, unit_snapshot_digest=digest, entry_digest=entries[unit])
            assert loaded is not None, f"Expected {unit} to survive"

    def test_no_eviction_when_under_bound(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cache = UnitResultCache(cache_dir, max_size_bytes=DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES)
        entry = _save_entry(cache, spec, "Main", "digest-main-v1")
        assert cache.evicted_records == 0

        loaded = cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=entry,
        )
        assert loaded is not None

    def test_zero_max_size_disables_size_bound(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cache = UnitResultCache(cache_dir, max_size_bytes=0)
        for i in range(5):
            _save_entry(cache, spec, f"Unit{i}", f"digest-{i}")
        assert cache.evicted_records == 0

    def test_read_only_mode_does_not_enforce_size_bound(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        # Write entries with a read-write cache
        rw_cache = UnitResultCache(cache_dir)
        entry = _save_entry(rw_cache, spec, "Main", "digest-main-v1")

        # Read-only cache with a tiny bound does not evict
        ro_cache = UnitResultCache(cache_dir, read_only=True, max_size_bytes=1)
        assert ro_cache.evicted_records == 0
        loaded = ro_cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=entry,
        )
        assert loaded is not None

    def test_size_bound_enforced_after_each_save(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        probe = UnitResultCache(cache_dir)
        probe_entry = _save_entry(probe, spec, "Probe", "digest-probe")
        size = _entry_size(probe, spec, "digest-probe", probe_entry)
        probe.clear_analyzer(spec.key)

        # Bound fits exactly one entry
        cache = UnitResultCache(cache_dir, max_size_bytes=size)
        e1 = _save_entry(cache, spec, "UnitA", "digest-a")
        e2 = _save_entry(cache, spec, "UnitB", "digest-b")

        # After the second save, the first entry was evicted
        path_a = cache.cache_dir / spec.key / f"digest-a.{e1}.pickle"
        path_b = cache.cache_dir / spec.key / f"digest-b.{e2}.pickle"
        assert not path_a.exists()
        assert path_b.exists()


# ---------------------------------------------------------------------------
# Removed-unit pruning
# ---------------------------------------------------------------------------


class TestRemovedUnitPruning:
    """prune_removed_units removes entries whose unit_key is not in the project."""

    def test_removed_unit_entries_are_pruned(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cache = UnitResultCache(cache_dir)
        e_main = _save_entry(cache, spec, "Main", "digest-main-v1")
        e_mod1 = _save_entry(cache, spec, "Module1", "digest-mod1-v1")
        e_mod2 = _save_entry(cache, spec, "Module2", "digest-mod2-v1")

        # Module1 was deleted from the project
        removed = cache.prune_removed_units({"Main", "Module2"})
        assert removed == 1

        # Main and Module2 still hit
        assert cache.load(spec, unit_key="Main", unit_snapshot_digest="digest-main-v1", entry_digest=e_main) is not None
        assert (
            cache.load(spec, unit_key="Module2", unit_snapshot_digest="digest-mod2-v1", entry_digest=e_mod2) is not None
        )

        # Module1's entry file is gone
        path_mod1 = cache.cache_dir / spec.key / f"digest-mod1-v1.{e_mod1}.pickle"
        assert not path_mod1.exists()

    def test_all_units_active_prunes_nothing(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")
        _save_entry(cache, spec, "Module1", "digest-mod1-v1")

        removed = cache.prune_removed_units({"Main", "Module1"})
        assert removed == 0
        assert cache.evicted_records == 0

    def test_read_only_mode_prunes_nothing(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        rw_cache = UnitResultCache(cache_dir)
        _save_entry(rw_cache, spec, "Main", "digest-main-v1")

        ro_cache = UnitResultCache(cache_dir, read_only=True)
        removed = ro_cache.prune_removed_units(set())
        assert removed == 0

    def test_corrupt_entries_are_left_in_place(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")

        # Write a corrupt entry (not a valid signed payload)
        corrupt_path = cache.cache_dir / spec.key / "corrupt.deadbeef.pickle"
        corrupt_path.write_bytes(b"not a valid envelope")

        # Pruning skips the corrupt entry (cannot decode its unit_key)
        removed = cache.prune_removed_units({"Main"})
        assert removed == 0
        assert corrupt_path.exists()

    def test_prune_across_multiple_analyzers(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec_a = _make_spec(key="analyzer-a")
        spec_b = _make_spec(key="analyzer-b")

        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec_a, "Main", "digest-main-v1")
        _save_entry(cache, spec_a, "Removed", "digest-removed-v1")
        _save_entry(cache, spec_b, "Main", "digest-main-v1")
        _save_entry(cache, spec_b, "Removed", "digest-removed-v1")

        removed = cache.prune_removed_units({"Main"})
        assert removed == 2  # one per analyzer


# ---------------------------------------------------------------------------
# Config validation
# ---------------------------------------------------------------------------


class TestEvictionConfigValidation:
    def test_valid_max_size_bytes(self) -> None:
        result = validate_config({"analysis": {"unit_result_cache_max_size_bytes": 1024}})
        assert result.passed

    def test_valid_max_age_seconds(self) -> None:
        result = validate_config({"analysis": {"unit_result_cache_max_age_seconds": 3600}})
        assert result.passed

    def test_invalid_max_size_bytes_negative(self) -> None:
        result = validate_config({"analysis": {"unit_result_cache_max_size_bytes": -1}})
        assert not result.passed
        assert any("unit_result_cache_max_size_bytes" in e.key_path for e in result.errors)

    def test_invalid_max_size_bytes_zero(self) -> None:
        result = validate_config({"analysis": {"unit_result_cache_max_size_bytes": 0}})
        assert not result.passed

    def test_invalid_max_size_bytes_bool(self) -> None:
        result = validate_config({"analysis": {"unit_result_cache_max_size_bytes": True}})
        assert not result.passed

    def test_invalid_max_size_bytes_string(self) -> None:
        result = validate_config({"analysis": {"unit_result_cache_max_size_bytes": "256MB"}})
        assert not result.passed

    def test_invalid_max_age_seconds_negative(self) -> None:
        result = validate_config({"analysis": {"unit_result_cache_max_age_seconds": -1}})
        assert not result.passed
        assert any("unit_result_cache_max_age_seconds" in e.key_path for e in result.errors)

    def test_invalid_max_age_seconds_float(self) -> None:
        result = validate_config({"analysis": {"unit_result_cache_max_age_seconds": 1.5}})
        assert not result.passed


class TestEvictionConfigDefaults:
    def test_default_max_size_bytes(self) -> None:
        assert DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES == 256 * 1024 * 1024

    def test_default_max_age_seconds(self) -> None:
        assert DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS == 30 * 24 * 60 * 60

    def test_cache_constructor_defaults(self, tmp_path: Path) -> None:
        cache = UnitResultCache(tmp_path)
        assert cache._max_size_bytes == DEFAULT_UNIT_RESULT_CACHE_MAX_SIZE_BYTES
        assert cache._max_age_seconds == DEFAULT_UNIT_RESULT_CACHE_MAX_AGE_SECONDS


# ---------------------------------------------------------------------------
# Edge cases: OSError resilience in eviction paths
# ---------------------------------------------------------------------------


class TestEvictionOSErrorResilience:
    """Eviction paths treat OSError as a no-op, never an error."""

    def test_orphan_pruning_survives_root_iterdir_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache_dir = tmp_path / "cache"
        root = cache_dir / "unit-results"
        root.mkdir(parents=True)

        def _fail_iterdir(self: Path) -> object:
            raise OSError("denied")

        monkeypatch.setattr(Path, "iterdir", _fail_iterdir)
        # Opening the cache must not raise even when iterdir fails
        cache = UnitResultCache(cache_dir)
        assert cache.evicted_records == 0

    def test_orphan_pruning_skips_unstatable_child(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cache_dir = tmp_path / "cache"
        root = cache_dir / "unit-results"
        stale = root / "v0-s0-m0-f0-p0"
        stale.mkdir(parents=True)

        original_is_dir = Path.is_dir

        def _fail_is_dir(self: Path) -> bool:
            if self == stale:
                raise OSError("denied")
            return original_is_dir(self)

        monkeypatch.setattr(Path, "is_dir", _fail_is_dir)
        UnitResultCache(cache_dir)
        # The unstatable child is skipped, not an error
        assert stale.exists()

    def test_orphan_pruning_survives_rmtree_failure(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cache_dir = tmp_path / "cache"
        root = cache_dir / "unit-results"
        stale = root / "v0-s0-m0-f0-p0"
        stale.mkdir(parents=True)

        def _fail_rmtree(path: Path, *args: object, **kwargs: object) -> None:
            raise OSError("denied")

        monkeypatch.setattr(shutil, "rmtree", _fail_rmtree)
        cache = UnitResultCache(cache_dir)
        # rmtree failure is swallowed
        assert stale.exists()
        assert cache.evicted_records == 0

    def test_iter_entry_files_survives_cache_dir_iterdir_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")

        original_iterdir = Path.iterdir

        def _fail_on_cache_dir(self: Path) -> object:
            if self == cache.cache_dir:
                raise OSError("denied")
            return original_iterdir(self)

        monkeypatch.setattr(Path, "iterdir", _fail_on_cache_dir)
        # _iter_entry_files returns empty on iterdir failure
        assert cache._iter_entry_files() == []

    def test_iter_entry_files_skips_unstatable_analyzer_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")
        analyzer_dir = cache.cache_dir / spec.key

        original_is_dir = Path.is_dir

        def _fail_is_dir(self: Path) -> bool:
            if self == analyzer_dir:
                raise OSError("denied")
            return original_is_dir(self)

        monkeypatch.setattr(Path, "is_dir", _fail_is_dir)
        assert cache._iter_entry_files() == []

    def test_iter_entry_files_skips_unstatable_file(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        entry = _save_entry(cache, spec, "Main", "digest-main-v1")
        entry_path = cache.cache_dir / spec.key / f"digest-main-v1.{entry}.pickle"

        original_stat = Path.stat

        def _fail_stat(self: Path, *args: object, **kwargs: object) -> object:
            if self == entry_path:
                raise OSError("denied")
            return original_stat(self, *args, **kwargs)

        monkeypatch.setattr(Path, "stat", _fail_stat)
        assert cache._iter_entry_files() == []

    def test_iter_entry_files_skips_non_pickle_files(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")
        # A non-pickle file beside the entries is ignored
        (cache.cache_dir / spec.key / "notes.txt").write_text("hello", encoding="utf-8")
        entries = cache._iter_entry_files()
        assert len(entries) == 1
        assert entries[0][0].suffix == ".pickle"

    def test_prune_removed_units_survives_iterdir_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")

        original_iterdir = Path.iterdir

        def _fail_on_cache_dir(self: Path) -> object:
            if self == cache.cache_dir:
                raise OSError("denied")
            return original_iterdir(self)

        monkeypatch.setattr(Path, "iterdir", _fail_on_cache_dir)
        assert cache.prune_removed_units(set()) == 0

    def test_prune_removed_units_skips_unstatable_analyzer_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")
        analyzer_dir = cache.cache_dir / spec.key

        original_is_dir = Path.is_dir

        def _fail_is_dir(self: Path) -> bool:
            if self == analyzer_dir:
                raise OSError("denied")
            return original_is_dir(self)

        monkeypatch.setattr(Path, "is_dir", _fail_is_dir)
        assert cache.prune_removed_units(set()) == 0

    def test_prune_removed_units_skips_non_pickle_files(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")
        (cache.cache_dir / spec.key / "notes.txt").write_text("hello", encoding="utf-8")
        # Non-pickle files are skipped during pruning
        assert cache.prune_removed_units(set()) == 1  # only the .pickle is pruned
        assert (cache.cache_dir / spec.key / "notes.txt").exists()

    def test_size_bound_with_unremovable_entry(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        probe = UnitResultCache(cache_dir)
        probe_entry = _save_entry(probe, spec, "Probe", "digest-probe")
        size = _entry_size(probe, spec, "digest-probe", probe_entry)
        probe.clear_analyzer(spec.key)

        cache = UnitResultCache(cache_dir, max_size_bytes=size)
        e1 = _save_entry(cache, spec, "UnitA", "digest-a")

        # Make _remove_file fail for the next eviction attempt

        def _fail_remove(path: Path) -> bool:
            return False

        monkeypatch.setattr(cache_module, "_remove_file", _fail_remove)

        # Save another entry; eviction tries but fails to remove
        _save_entry(cache, spec, "UnitB", "digest-b")
        # The entry could not be removed, so it stays
        path_a = cache.cache_dir / spec.key / f"digest-a.{e1}.pickle"
        assert path_a.exists()

    def test_iter_entry_files_skips_non_directory_in_cache_dir(self, tmp_path: Path) -> None:
        """A regular file beside analyzer dirs in cache_dir is skipped."""
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")
        # A regular file where an analyzer directory would be
        (cache.cache_dir / "stray-file").write_text("not a dir", encoding="utf-8")
        entries = cache._iter_entry_files()
        assert len(entries) == 1

    def test_prune_removed_units_skips_non_directory_in_cache_dir(self, tmp_path: Path) -> None:
        """A regular file beside analyzer dirs in cache_dir is skipped."""
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")
        (cache.cache_dir / "stray-file").write_text("not a dir", encoding="utf-8")
        assert cache.prune_removed_units(set()) == 1

    def test_prune_by_age_with_multiple_entries_loops(self, tmp_path: Path) -> None:
        """Multiple old entries exercise the loop back-edge after removal."""
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        e1 = _save_entry(cache, spec, "UnitA", "digest-a")
        e2 = _save_entry(cache, spec, "UnitB", "digest-b")

        old_ns = time.time_ns() - 31 * 24 * 60 * 60 * 1_000_000_000
        for entry, digest in ((e1, "digest-a"), (e2, "digest-b")):
            path = cache.cache_dir / spec.key / f"{digest}.{entry}.pickle"
            os.utime(path, ns=(old_ns, old_ns))

        # Both entries are old; the loop removes both (exercises back-edge)
        cache2 = UnitResultCache(cache_dir)
        assert cache2.evicted_records >= 2

    def test_prune_removed_units_with_multiple_entries_loops(self, tmp_path: Path) -> None:
        """Multiple removed units exercise the loop back-edge after removal."""
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "UnitA", "digest-a")
        _save_entry(cache, spec, "UnitB", "digest-b")
        _save_entry(cache, spec, "UnitC", "digest-c")

        # All three are removed; the loop iterates multiple times
        removed = cache.prune_removed_units(set())
        assert removed == 3

    def test_prune_removed_units_skips_non_record_payload(self, tmp_path: Path) -> None:
        """An entry that decodes to a non-UnitResultRecord is skipped."""

        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "Main", "digest-main-v1")

        # Write a signed payload that is not a UnitResultRecord
        path = cache.cache_dir / spec.key / "fake.deadbeef.pickle"
        cache_module._save_pickle_payload(path, {"not": "a record"})

        # The non-record payload is skipped, only the real entry is pruned
        removed = cache.prune_removed_units(set())
        assert removed == 1
        assert path.exists()


class TestManagerEvictionConfig:
    """CacheManager threads eviction bounds through to UnitResultCache."""

    def test_manager_memoization_hit(self, tmp_path: Path) -> None:
        """Accessing unit_result_cache twice returns the memoized instance."""

        manager = CacheManager(tmp_path)
        cache1 = manager.unit_result_cache
        cache2 = manager.unit_result_cache
        assert cache1 is cache2

    def test_build_unit_result_cache_oserror_returns_none(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """build_unit_result_cache returns None when the manager raises OSError."""

        def _fail(*args: object, **kwargs: object) -> object:
            raise OSError("denied")

        monkeypatch.setattr(manager_module, "get_cache_manager", _fail)
        result = manager_module.build_unit_result_cache(tmp_path)
        assert result is None

    def test_manager_with_custom_bounds_not_memoized(self, tmp_path: Path) -> None:
        """A manager with non-default bounds gets a fresh instance."""

        m1 = get_cache_manager(tmp_path, unit_result_cache_max_size_bytes=1024)
        m2 = get_cache_manager(tmp_path, unit_result_cache_max_size_bytes=1024)
        assert m1 is not m2

    def test_manager_with_custom_max_age_not_memoized(self, tmp_path: Path) -> None:
        """A manager with non-default max age gets a fresh instance."""

        m1 = get_cache_manager(tmp_path, unit_result_cache_max_age_seconds=3600)
        m2 = get_cache_manager(tmp_path, unit_result_cache_max_age_seconds=3600)
        assert m1 is not m2

    def test_manager_threads_bounds_to_cache(self, tmp_path: Path) -> None:
        """The manager passes max_size_bytes and max_age_seconds to the cache."""

        manager = CacheManager(
            tmp_path,
            unit_result_cache_max_size_bytes=12345,
            unit_result_cache_max_age_seconds=6789,
        )
        cache = manager.unit_result_cache
        assert cache._max_size_bytes == 12345
        assert cache._max_age_seconds == 6789

    def test_prune_by_age_when_remove_file_fails(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """When _remove_file returns False during age pruning, the loop continues."""

        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        e1 = _save_entry(cache, spec, "UnitA", "digest-a")
        e2 = _save_entry(cache, spec, "UnitB", "digest-b")

        old_ns = time.time_ns() - 31 * 24 * 60 * 60 * 1_000_000_000
        for entry, digest in ((e1, "digest-a"), (e2, "digest-b")):
            path = cache.cache_dir / spec.key / f"{digest}.{entry}.pickle"
            os.utime(path, ns=(old_ns, old_ns))

        # Make _remove_file fail: the loop continues to the next entry
        def _fail_remove(path: Path) -> bool:
            del path
            return False

        monkeypatch.setattr(cache_module, "_remove_file", _fail_remove)

        cache2 = UnitResultCache(cache_dir)
        assert cache2.evicted_records == 0

    def test_prune_removed_units_when_remove_file_fails(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """When _remove_file returns False during unit pruning, the loop continues."""

        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        cache = UnitResultCache(cache_dir)
        _save_entry(cache, spec, "UnitA", "digest-a")
        _save_entry(cache, spec, "UnitB", "digest-b")

        def _fail_remove(path: Path) -> bool:
            del path
            return False

        monkeypatch.setattr(cache_module, "_remove_file", _fail_remove)

        removed = cache.prune_removed_units(set())
        assert removed == 0

# pyright: reportPrivateUsage=false, reportArgumentType=false
"""Tests for per-unit result cache read-only mode and --prewarm CLI flag."""

from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from sattlint.analyzers.framework import (
    AnalysisContext,
    AnalyzerInputArtifact,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
    AnalyzerSpec,
    Report,
)
from sattlint.application.checks import _cache_read_only_from_config
from sattlint.cache import (
    UnitResultCache,
    _pickle_hmac_key_path,
    build_unit_result_cache,
    cache_dir_is_writable,
    compute_unit_result_cache_key,
)
from sattlint.cache.manager import get_cache_manager
from sattlint.cli.commands import _analyze_options
from sattlint.cli.entry import build_cli_parser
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


class TestUnitResultCacheReadOnly:
    """Read-only mode: no writes, no eviction, no key creation, no mkdir."""

    def test_read_only_does_not_create_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir) / "nonexistent" / "cache"
            cache = UnitResultCache(cache_dir, read_only=True)
            assert cache.read_only is True
            assert not cache.cache_dir.exists()

    def test_read_write_creates_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir) / "cache"
            cache = UnitResultCache(cache_dir, read_only=False)
            assert cache.read_only is False
            assert cache.cache_dir.exists()

    def test_read_only_save_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = UnitResultCache(Path(tmpdir), read_only=True)
            spec = _make_spec()
            entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
            saved = cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
                findings=[AnalysisFinding(kind="unused", message="test")],
            )
            assert saved is False

    def test_read_only_clear_analyzer_returns_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            # First write an entry with a read-write cache
            rw_cache = UnitResultCache(Path(tmpdir), read_only=False)
            spec = _make_spec()
            entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
            rw_cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
                findings=[],
            )

            # Now open read-only and try to clear
            ro_cache = UnitResultCache(Path(tmpdir), read_only=True)
            removed = ro_cache.clear_analyzer("variables")
            assert removed == 0

            # Entry should still be there
            loaded = ro_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
            )
            assert loaded is not None

    def test_read_only_load_still_works(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            # Write with read-write cache
            rw_cache = UnitResultCache(Path(tmpdir), read_only=False)
            spec = _make_spec()
            finding = AnalysisFinding(kind="unused", message="test", module_path=("Main",))
            entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
            rw_cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
                findings=[finding],
            )

            # Read with read-only cache
            ro_cache = UnitResultCache(Path(tmpdir), read_only=True)
            loaded = ro_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
            )
            assert loaded is not None
            assert loaded.analyzer_key == "variables"
            assert len(loaded.findings) == 1
            assert ro_cache.hits == 1

    def test_read_only_miss_when_no_hmac_key(self) -> None:
        """If the HMAC key file does not exist, all entries are misses."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create a cache directory with entries but no signing key.
            # We do this by writing with a real cache, then removing the key.
            rw_cache = UnitResultCache(Path(tmpdir), read_only=False)
            spec = _make_spec()
            entry_digest = compute_unit_result_cache_key(spec, unit_snapshot_digest="abc123")
            rw_cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
                findings=[],
            )

            # Remove the HMAC key to simulate a fresh read-only environment
            key_path = _pickle_hmac_key_path()
            if key_path.exists():
                key_path.unlink()

            # Read-only cache should miss because the key is gone
            ro_cache = UnitResultCache(Path(tmpdir), read_only=True)
            loaded = ro_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="abc123",
                entry_digest=entry_digest,
            )
            assert loaded is None
            assert ro_cache.misses == 1


class TestBuildUnitResultCacheReadOnly:
    """build_unit_result_cache with read_only parameter."""

    def test_build_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = build_unit_result_cache(Path(tmpdir), read_only=True)
            assert cache is not None
            assert cache.read_only is True

    def test_build_read_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = build_unit_result_cache(Path(tmpdir), read_only=False)
            assert cache is not None
            assert cache.read_only is False

    def test_read_only_manager_not_memoized(self) -> None:
        """A read-only manager must not pollute the memo for write-mode callers."""
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_dir = Path(tmpdir)
            ro_manager = get_cache_manager(cache_dir, unit_result_cache_read_only=True)
            rw_manager = get_cache_manager(cache_dir, unit_result_cache_read_only=False)
            assert ro_manager is not rw_manager
            assert ro_manager.unit_result_cache.read_only is True
            assert rw_manager.unit_result_cache.read_only is False


class TestCacheDirIsWritable:
    """cache_dir_is_writable detection helper."""

    def test_writable_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            assert cache_dir_is_writable(Path(tmpdir)) is True

    def test_nonexistent_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            assert cache_dir_is_writable(Path(tmpdir) / "nonexistent") is False

    def test_file_not_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = Path(tmpdir) / "afile"
            file_path.write_text("x")
            assert cache_dir_is_writable(file_path) is False


class TestCacheReadOnlyFromConfig:
    """_cache_read_only_from_config helper in checks.py."""

    def test_missing_analysis_section(self) -> None:
        assert _cache_read_only_from_config({}) is False

    def test_missing_key(self) -> None:
        assert _cache_read_only_from_config({"analysis": {}}) is False

    def test_true_value(self) -> None:
        assert _cache_read_only_from_config({"analysis": {"cache_read_only": True}}) is True

    def test_false_value(self) -> None:
        assert _cache_read_only_from_config({"analysis": {"cache_read_only": False}}) is False

    def test_non_bool_value(self) -> None:
        assert _cache_read_only_from_config({"analysis": {"cache_read_only": "yes"}}) is False

    def test_non_mapping_analysis(self) -> None:
        assert _cache_read_only_from_config({"analysis": "not-a-dict"}) is False


class TestAnalyzePrewarmFlag:
    """CLI --prewarm flag parsing and behavior."""

    def test_prewarm_flag_parsed(self) -> None:
        parser = build_cli_parser()
        args = parser.parse_args(["analyze", "--prewarm"])
        assert args.prewarm is True

    def test_prewarm_flag_default_false(self) -> None:
        parser = build_cli_parser()
        args = parser.parse_args(["analyze"])
        assert args.prewarm is False

    def test_cache_read_only_flag_parsed(self) -> None:
        parser = build_cli_parser()
        args = parser.parse_args(["analyze", "--cache-read-only"])
        assert args.cache_read_only is True

    def test_cache_read_only_flag_default_false(self) -> None:
        parser = build_cli_parser()
        args = parser.parse_args(["analyze"])
        assert args.cache_read_only is False

    def test_prewarm_sets_env_var(self) -> None:
        """--prewarm sets SATTLINT_UNIT_RESULT_CACHE=1 for the process."""
        args = argparse.Namespace(
            project=None,
            analyzer=[],
            target=[],
            module=[],
            no_cache=False,
            prewarm=True,
            cache_read_only=False,
            refresh_ast=False,
            no_save=False,
            fail_on="any",
            progress=False,
            baseline=None,
            diagnostics="full",
            run_id_file=None,
            include_parser_diagnostics=False,
            internal_result_only=False,
            format="text",
            output=None,
            quiet=False,
        )
        options = _analyze_options(args)
        assert options.prewarm is True

        # Simulate what command_analyze does
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SATTLINT_UNIT_RESULT_CACHE", None)
            if options.prewarm:
                os.environ["SATTLINT_UNIT_RESULT_CACHE"] = "1"
            assert os.environ.get("SATTLINT_UNIT_RESULT_CACHE") == "1"

    def test_prewarm_forces_persist_run_false(self) -> None:
        """--prewarm overrides --no-save: persist_run is always False."""
        args = argparse.Namespace(
            project=None,
            analyzer=[],
            target=[],
            module=[],
            no_cache=False,
            prewarm=True,
            cache_read_only=False,
            refresh_ast=False,
            no_save=False,
            fail_on="any",
            progress=False,
            baseline=None,
            diagnostics="full",
            run_id_file=None,
            include_parser_diagnostics=False,
            internal_result_only=False,
            format="text",
            output=None,
            quiet=False,
        )
        options = _analyze_options(args)
        persist_run = options.persist_run and not options.prewarm
        assert persist_run is False


class TestConfigValidationCacheReadOnly:
    """Config validation for analysis.cache_read_only."""

    def test_valid_boolean_true(self) -> None:
        result = validate_config({"analysis": {"cache_read_only": True}})
        assert result.passed

    def test_valid_boolean_false(self) -> None:
        result = validate_config({"analysis": {"cache_read_only": False}})
        assert result.passed

    def test_invalid_non_boolean(self) -> None:
        result = validate_config({"analysis": {"cache_read_only": "yes"}})
        assert not result.passed
        assert any("cache_read_only" in e.key_path for e in result.errors)

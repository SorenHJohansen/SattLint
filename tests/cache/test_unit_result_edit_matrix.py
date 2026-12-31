# pyright: reportPrivateUsage=false, reportArgumentType=false
"""Edit matrix tests for the per-unit analyzer result cache (design section 9.1).

Each case simulates a fresh process by constructing a new ``UnitResultCache``
instance against the same on-disk directory. All cache state lives on disk
(signed entries plus the per-user HMAC key), so a new instance against the
same directory is equivalent to a process restart: no in-memory state carries
over. Findings loaded from cache must be byte-identical to the findings
originally saved, which is the same guarantee a ``--no-cache`` run provides.

All thirty cases are implemented. Eviction cases (case 29) construct the
cache with explicit eviction bounds to exercise the size-bound LRU path.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import ClassVar

import pytest

from sattlint import cache as cache_module
from sattlint import parser_api
from sattlint.analyzers.framework import (
    AnalysisContext,
    AnalyzerInputArtifact,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
    AnalyzerSpec,
    Report,
)
from sattlint.application import analyzer_workers
from sattlint.cache import (
    UnitResultCache,
    compute_unit_result_cache_key,
)
from sattlint.findings.analysis import AnalysisFinding


def _noop_run(context: AnalysisContext) -> Report:
    raise NotImplementedError


def _make_spec(
    *,
    key: str = "variables",
    version: str = "2026-12-25-test-1",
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
        version=version,
        input_scope=input_scope,
        output_granularity=output_granularity,
        input_artifacts=input_artifacts,
        result_cache_version=result_cache_version,
    )


def _make_finding(message: str, *, kind: str = "unused", line: int = 10) -> AnalysisFinding:
    return AnalysisFinding(
        kind=kind,
        message=message,
        module_path=("Main",),
        rule_id="var-001",
        severity="warning",
        explanation="Unused variables add noise",
        suggestion="Remove or use the variable",
        file="/project/Main.s",
        line=line,
        column=5,
        end_line=line,
        data={"key": "value"},
    )


def _assert_findings_identical(saved: list[AnalysisFinding], loaded: list[AnalysisFinding]) -> None:
    """Prove byte-identical findings between the producer and the cache."""
    assert len(loaded) == len(saved)
    for expected, actual in zip(saved, loaded, strict=True):
        assert actual.kind == expected.kind
        assert actual.message == expected.message
        assert actual.module_path == expected.module_path
        assert actual.rule_id == expected.rule_id
        assert actual.severity == expected.severity
        assert actual.explanation == expected.explanation
        assert actual.suggestion == expected.suggestion
        assert actual.file == expected.file
        assert actual.line == expected.line
        assert actual.column == expected.column
        assert actual.end_line == expected.end_line
        assert dict(actual.data) == dict(expected.data)


def _entry_path(
    cache: UnitResultCache,
    spec: AnalyzerSpec,
    unit_snapshot_digest: str,
    entry_digest: str,
) -> Path:
    """The on-disk path for one cache entry, for corruption tests."""
    return cache.cache_dir / spec.key / f"{unit_snapshot_digest}.{entry_digest}.pickle"


# ---------------------------------------------------------------------------
# Group A: body edit cases (unit snapshot digest changes)
# ---------------------------------------------------------------------------


class TestCase01NoEditWarmRestart:
    """Case 1: No edit. All units hit. Zero producer runs. Findings identical."""

    def test_all_units_hit_on_warm_restart(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        units: dict[str, tuple[str, list[AnalysisFinding]]] = {
            "Main": ("digest-main-v1", [_make_finding("main issue")]),
            "Module1": ("digest-mod1-v1", [_make_finding("mod1 issue")]),
            "Module2": ("digest-mod2-v1", []),
        }

        # Cold run: save all units
        cold_cache = UnitResultCache(cache_dir)
        for unit_key, (digest, findings) in units.items():
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            assert cold_cache.save(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=findings,
            )

        # Warm restart: fresh cache instance against the same directory
        warm_cache = UnitResultCache(cache_dir)
        for unit_key, (digest, findings) in units.items():
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            loaded = warm_cache.load(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
            )
            assert loaded is not None, f"Expected hit for {unit_key}"
            _assert_findings_identical(findings, [cf.to_finding() for cf in loaded.findings])

        assert warm_cache.hits == 3
        assert warm_cache.misses == 0


class TestCase02EditOneUnitBody:
    """Case 2: Edit one unit's body. Edited unit misses. All other units hit."""

    def test_edited_unit_misses_others_hit(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        units = {
            "Main": ("digest-main-v1", [_make_finding("main issue")]),
            "Module1": ("digest-mod1-v1", [_make_finding("mod1 issue")]),
            "Module2": ("digest-mod2-v1", [_make_finding("mod2 issue")]),
        }

        cold_cache = UnitResultCache(cache_dir)
        for unit_key, (digest, findings) in units.items():
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            cold_cache.save(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=findings,
            )

        # Edit Module1: its source SHA changes, so its snapshot digest changes
        edited_digest = "digest-mod1-v2"
        warm_cache = UnitResultCache(cache_dir)

        # Module1 misses
        edited_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=edited_digest)
        assert (
            warm_cache.load(
                spec,
                unit_key="Module1",
                unit_snapshot_digest=edited_digest,
                entry_digest=edited_entry,
            )
            is None
        )

        # Main and Module2 still hit with byte-identical findings
        for unit_key in ("Main", "Module2"):
            digest, findings = units[unit_key]
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            loaded = warm_cache.load(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
            )
            assert loaded is not None, f"Expected hit for unchanged {unit_key}"
            _assert_findings_identical(findings, [cf.to_finding() for cf in loaded.findings])

        assert warm_cache.misses == 1
        assert warm_cache.hits == 2


class TestCase03CommentOnlyEdit:
    """Case 3: Comment-only edit. Datecode changes, so the edited unit misses."""

    def test_comment_edit_changes_digest_and_misses(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        original_digest = "digest-main-v1"
        # A comment-only edit still bumps the datecode header, which changes
        # the source SHA-256 and therefore the unit snapshot digest.
        edited_digest = "digest-main-v2-comment-only"

        cold_cache = UnitResultCache(cache_dir)
        findings = [_make_finding("main issue")]
        entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=original_digest)
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=original_digest,
            entry_digest=entry,
            findings=findings,
        )

        warm_cache = UnitResultCache(cache_dir)
        edited_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=edited_digest)
        assert (
            warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=edited_digest,
                entry_digest=edited_entry,
            )
            is None
        )
        assert warm_cache.misses == 1


class TestCase04FormattingOnlyEdit:
    """Case 4: Formatting-only edit (whitespace). Edited unit misses."""

    def test_formatting_edit_changes_digest_and_misses(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        original_digest = "digest-main-v1"
        # Whitespace changes alter the source bytes, so the SHA-256 changes.
        edited_digest = "digest-main-v2-whitespace"

        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=original_digest)
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=original_digest,
            entry_digest=entry,
            findings=[_make_finding("main issue")],
        )

        warm_cache = UnitResultCache(cache_dir)
        edited_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=edited_digest)
        assert (
            warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=edited_digest,
                entry_digest=edited_entry,
            )
            is None
        )
        assert warm_cache.misses == 1


class TestCase11AddNewFile:
    """Case 11: Add new file (new unit). New unit computed fresh. Existing units hit."""

    def test_new_unit_misses_existing_units_hit(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cold_cache = UnitResultCache(cache_dir)
        for unit_key, digest in (("Main", "digest-main-v1"), ("Module1", "digest-mod1-v1")):
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            cold_cache.save(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=[_make_finding(f"{unit_key} issue")],
            )

        # A new file appears: NewUnit has no prior cache entry
        warm_cache = UnitResultCache(cache_dir)
        new_digest = "digest-newunit-v1"
        new_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=new_digest)
        assert (
            warm_cache.load(
                spec,
                unit_key="NewUnit",
                unit_snapshot_digest=new_digest,
                entry_digest=new_entry,
            )
            is None
        )

        # Existing units are unaffected and still hit
        for unit_key, digest in (("Main", "digest-main-v1"), ("Module1", "digest-mod1-v1")):
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            assert (
                warm_cache.load(
                    spec,
                    unit_key=unit_key,
                    unit_snapshot_digest=digest,
                    entry_digest=entry,
                )
                is not None
            )

        assert warm_cache.misses == 1
        assert warm_cache.hits == 2


class TestCase12RemoveFile:
    """Case 12: Remove file. Removed unit's entries orphaned. Dependents miss if boundary changed."""

    def test_removed_unit_entries_orphaned_dependents_miss_on_boundary_change(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec(input_scope=AnalyzerInputScope.CLOSURE)

        cold_cache = UnitResultCache(cache_dir)
        # Main depends on Module1; Module2 is independent
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest="digest-main-v1",
                referenced_boundary_digest="boundary-with-mod1",
            ),
            findings=[_make_finding("main issue")],
        )
        cold_cache.save(
            spec,
            unit_key="Module1",
            unit_snapshot_digest="digest-mod1-v1",
            entry_digest=compute_unit_result_cache_key(spec, unit_snapshot_digest="digest-mod1-v1"),
            findings=[_make_finding("mod1 issue")],
        )
        cold_cache.save(
            spec,
            unit_key="Module2",
            unit_snapshot_digest="digest-mod2-v1",
            entry_digest=compute_unit_result_cache_key(spec, unit_snapshot_digest="digest-mod2-v1"),
            findings=[_make_finding("mod2 issue")],
        )

        warm_cache = UnitResultCache(cache_dir)

        # Module1 is deleted. Its entries are orphaned on disk but never
        # looked up because the unit no longer exists in the project.
        # Main's referenced boundary changes (Module1's exports are gone),
        # so Main misses.
        main_new_entry = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="digest-main-v1",
            referenced_boundary_digest="boundary-without-mod1",
        )
        assert (
            warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="digest-main-v1",
                entry_digest=main_new_entry,
            )
            is None
        )

        # Module2 does not depend on Module1; its boundary is unchanged. Hit.
        mod2_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest="digest-mod2-v1")
        assert (
            warm_cache.load(
                spec,
                unit_key="Module2",
                unit_snapshot_digest="digest-mod2-v1",
                entry_digest=mod2_entry,
            )
            is not None
        )


class TestCase13RenameFile:
    """Case 13: Rename file (same content, new path). Unit key unchanged. Hit."""

    def test_same_content_new_path_hits(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        # The unit snapshot digest is derived from content, not path. A rename
        # with identical content produces the same digest.
        digest = "digest-content-identical"
        findings = [_make_finding("main issue")]

        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=digest,
            entry_digest=entry,
            findings=findings,
        )

        # Fresh process after rename: same content digest, same entry key
        warm_cache = UnitResultCache(cache_dir)
        loaded = warm_cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest=digest,
            entry_digest=entry,
        )
        assert loaded is not None
        _assert_findings_identical(findings, [cf.to_finding() for cf in loaded.findings])
        assert warm_cache.hits == 1
        assert warm_cache.misses == 0


class TestCase14SameSizeEditRestoredMtime:
    """Case 14: Same-size edit with restored mtime. SHA-256 changes. Unit misses."""

    def test_digest_based_invalidation_not_stat_based(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        # The cache key derives from the source SHA-256, not from stat metadata.
        # A same-size edit with restored mtime still changes the SHA-256.
        original_digest = "sha256-aaaa1111"
        edited_digest = "sha256-bbbb2222"  # same length, different content hash

        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=original_digest)
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=original_digest,
            entry_digest=entry,
            findings=[_make_finding("main issue")],
        )

        warm_cache = UnitResultCache(cache_dir)
        edited_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=edited_digest)
        assert (
            warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=edited_digest,
                entry_digest=edited_entry,
            )
            is None
        )
        assert warm_cache.misses == 1


# ---------------------------------------------------------------------------
# Group B: artifact digest cases (scope-aware invalidation)
# ---------------------------------------------------------------------------


class TestCase05SidecarContentChange:
    """Case 5: Sidecar (.l) content change. Only SIDECAR-declaring analyzers miss."""

    def test_sidecar_change_only_affects_sidecar_analyzers(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        sidecar_spec = _make_spec(
            key="with-sidecar",
            input_artifacts=(AnalyzerInputArtifact.SIDECAR,),
        )
        plain_spec = _make_spec(key="without-sidecar", input_artifacts=())
        unit_digest = "digest-main-v1"

        cold_cache = UnitResultCache(cache_dir)
        for spec in (sidecar_spec, plain_spec):
            entry = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=unit_digest,
                sidecar_digest="sidecar-v1",
            )
            cold_cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry,
                findings=[_make_finding(f"{spec.key} issue")],
            )

        warm_cache = UnitResultCache(cache_dir)

        # Sidecar content changes: sidecar digest changes
        sidecar_entry_v2 = compute_unit_result_cache_key(
            sidecar_spec,
            unit_snapshot_digest=unit_digest,
            sidecar_digest="sidecar-v2",
        )
        assert (
            warm_cache.load(
                sidecar_spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=sidecar_entry_v2,
            )
            is None
        )

        # The plain analyzer does not declare SIDECAR, so its key is unchanged
        plain_entry = compute_unit_result_cache_key(
            plain_spec,
            unit_snapshot_digest=unit_digest,
            sidecar_digest="sidecar-v2",
        )
        assert (
            warm_cache.load(
                plain_spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=plain_entry,
            )
            is not None
        )


class TestCase06SidecarOrderChange:
    """Case 6: Sidecar order change (swap two entries). Affected units miss."""

    def test_sidecar_order_change_changes_fingerprint(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.SIDECAR,))
        unit_digest = "digest-main-v1"

        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest=unit_digest,
            sidecar_digest="sidecar-order-ab",
        )
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
            findings=[_make_finding("main issue")],
        )

        # Swapping two sidecar entries changes the sidecar fingerprint digest
        warm_cache = UnitResultCache(cache_dir)
        entry_v2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest=unit_digest,
            sidecar_digest="sidecar-order-ba",
        )
        assert (
            warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry_v2,
            )
            is None
        )
        assert warm_cache.misses == 1


class TestCase07GraphicsContentEdit:
    """Case 7: Graphics companion (.g) content edit. Only GRAPHICS-declaring analyzers miss."""

    def test_graphics_change_only_affects_graphics_analyzers(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        graphics_spec = _make_spec(
            key="with-graphics",
            input_artifacts=(AnalyzerInputArtifact.GRAPHICS,),
        )
        plain_spec = _make_spec(key="without-graphics", input_artifacts=())
        unit_digest = "digest-main-v1"

        cold_cache = UnitResultCache(cache_dir)
        for spec in (graphics_spec, plain_spec):
            entry = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=unit_digest,
                graphics_digest="graphics-v1",
            )
            cold_cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry,
                findings=[_make_finding(f"{spec.key} issue")],
            )

        warm_cache = UnitResultCache(cache_dir)

        graphics_entry_v2 = compute_unit_result_cache_key(
            graphics_spec,
            unit_snapshot_digest=unit_digest,
            graphics_digest="graphics-v2",
        )
        assert (
            warm_cache.load(
                graphics_spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=graphics_entry_v2,
            )
            is None
        )

        plain_entry = compute_unit_result_cache_key(
            plain_spec,
            unit_snapshot_digest=unit_digest,
            graphics_digest="graphics-v2",
        )
        assert (
            warm_cache.load(
                plain_spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=plain_entry,
            )
            is not None
        )


class TestCase08GraphicsCompanionAdded:
    """Case 8: Graphics companion added (was absent). Unit misses."""

    def test_graphics_none_to_present_misses(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.GRAPHICS,))
        unit_digest = "digest-main-v1"

        cold_cache = UnitResultCache(cache_dir)
        # Originally no graphics companion: graphics_digest is None
        entry = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest=unit_digest,
            graphics_digest=None,
        )
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
            findings=[_make_finding("main issue")],
        )

        # Graphics companion added: digest changes from None to a SHA-256
        warm_cache = UnitResultCache(cache_dir)
        entry_v2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest=unit_digest,
            graphics_digest="graphics-now-present",
        )
        assert (
            warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry_v2,
            )
            is None
        )
        assert warm_cache.misses == 1


class TestCase09GraphicsCompanionRemoved:
    """Case 9: Graphics companion removed. Unit misses."""

    def test_graphics_present_to_none_misses(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.GRAPHICS,))
        unit_digest = "digest-main-v1"

        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest=unit_digest,
            graphics_digest="graphics-present",
        )
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
            findings=[_make_finding("main issue")],
        )

        # Graphics companion removed: digest changes from a SHA-256 to None
        warm_cache = UnitResultCache(cache_dir)
        entry_v2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest=unit_digest,
            graphics_digest=None,
        )
        assert (
            warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry_v2,
            )
            is None
        )
        assert warm_cache.misses == 1


class TestCase10CompanionOnlyChange:
    """Case 10: Companion-only change (same path, different content). Unit misses via digest."""

    def test_same_path_different_content_misses(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.GRAPHICS,))
        unit_digest = "digest-main-v1"

        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest=unit_digest,
            graphics_digest="graphics-content-a",
        )
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
            findings=[_make_finding("main issue")],
        )

        # Same companion path, different content: the SHA-256 changes
        warm_cache = UnitResultCache(cache_dir)
        entry_v2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest=unit_digest,
            graphics_digest="graphics-content-b",
        )
        assert (
            warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry_v2,
            )
            is None
        )
        assert warm_cache.misses == 1


class TestCase18InvocationPathChange:
    """Case 18: Invocation path change. Only INVOCATION_PATHS-declaring analyzers miss."""

    def test_invocation_path_change_only_affects_declaring_analyzers(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        inv_spec = _make_spec(
            key="with-invocation",
            input_artifacts=(AnalyzerInputArtifact.INVOCATION_PATHS,),
        )
        plain_spec = _make_spec(key="without-invocation", input_artifacts=())
        unit_digest = "digest-caller-v1"

        cold_cache = UnitResultCache(cache_dir)
        for spec in (inv_spec, plain_spec):
            entry = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=unit_digest,
                invocation_path_digest="inv-path-v1",
            )
            cold_cache.save(
                spec,
                unit_key="Caller",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry,
                findings=[_make_finding(f"{spec.key} issue")],
            )

        warm_cache = UnitResultCache(cache_dir)

        # Caller re-maps parameters: invocation path digest changes
        inv_entry_v2 = compute_unit_result_cache_key(
            inv_spec,
            unit_snapshot_digest=unit_digest,
            invocation_path_digest="inv-path-v2",
        )
        assert (
            warm_cache.load(
                inv_spec,
                unit_key="Caller",
                unit_snapshot_digest=unit_digest,
                entry_digest=inv_entry_v2,
            )
            is None
        )

        # The callee unit is unaffected: its own digest and invocation path
        # are unchanged, so its entry still hits.
        callee_digest = "digest-callee-v1"
        callee_entry = compute_unit_result_cache_key(
            inv_spec,
            unit_snapshot_digest=callee_digest,
            invocation_path_digest="inv-path-callee-unchanged",
        )
        cold_cache.save(
            inv_spec,
            unit_key="Callee",
            unit_snapshot_digest=callee_digest,
            entry_digest=callee_entry,
            findings=[_make_finding("callee issue")],
        )
        assert (
            warm_cache.load(
                inv_spec,
                unit_key="Callee",
                unit_snapshot_digest=callee_digest,
                entry_digest=callee_entry,
            )
            is not None
        )

        # Non-declaring analyzer is unaffected by the invocation path change
        plain_entry = compute_unit_result_cache_key(
            plain_spec,
            unit_snapshot_digest=unit_digest,
            invocation_path_digest="inv-path-v2",
        )
        assert (
            warm_cache.load(
                plain_spec,
                unit_key="Caller",
                unit_snapshot_digest=unit_digest,
                entry_digest=plain_entry,
            )
            is not None
        )


class TestCase19CrossUnitInvocationPathChange:
    """Case 19: Cross-unit invocation path change. Affected units miss. Unaffected hit."""

    def test_cross_unit_invocation_change_selective_miss(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec(input_artifacts=(AnalyzerInputArtifact.INVOCATION_PATHS,))

        cold_cache = UnitResultCache(cache_dir)
        units = {
            "CallerA": ("digest-callerA-v1", "inv-A-v1"),
            "CallerB": ("digest-callerB-v1", "inv-B-v1"),
            "Callee": ("digest-callee-v1", "inv-callee-v1"),
        }
        for unit_key, (digest, inv_digest) in units.items():
            entry = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=digest,
                invocation_path_digest=inv_digest,
            )
            cold_cache.save(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=[_make_finding(f"{unit_key} issue")],
            )

        warm_cache = UnitResultCache(cache_dir)

        # CallerA's invocation path changes (re-mapped parameters to Callee)
        entry_a_v2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="digest-callerA-v1",
            invocation_path_digest="inv-A-v2",
        )
        assert (
            warm_cache.load(
                spec,
                unit_key="CallerA",
                unit_snapshot_digest="digest-callerA-v1",
                entry_digest=entry_a_v2,
            )
            is None
        )

        # CallerB and Callee are unaffected
        for unit_key in ("CallerB", "Callee"):
            digest, inv_digest = units[unit_key]
            entry = compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest=digest,
                invocation_path_digest=inv_digest,
            )
            assert (
                warm_cache.load(
                    spec,
                    unit_key=unit_key,
                    unit_snapshot_digest=digest,
                    entry_digest=entry,
                )
                is not None
            )

        assert warm_cache.misses == 1
        assert warm_cache.hits == 2


# ---------------------------------------------------------------------------
# Group C: dependency and boundary cases
# ---------------------------------------------------------------------------


class TestCase15DependencyExportChange:
    """Case 15: Dependency export change. Dependent units miss only if boundary includes the change."""

    def test_export_change_misses_dependents_with_changed_boundary(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec(input_scope=AnalyzerInputScope.CLOSURE)

        cold_cache = UnitResultCache(cache_dir)
        # Main references definitions from Dep; Independent does not
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest="digest-main-v1",
                referenced_boundary_digest="boundary-includes-dep-exports-v1",
            ),
            findings=[_make_finding("main issue")],
        )
        cold_cache.save(
            spec,
            unit_key="Independent",
            unit_snapshot_digest="digest-ind-v1",
            entry_digest=compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest="digest-ind-v1",
                referenced_boundary_digest="boundary-no-dep-exports",
            ),
            findings=[_make_finding("ind issue")],
        )

        warm_cache = UnitResultCache(cache_dir)

        # Dep adds a new exported definition. Main's referenced boundary
        # changes because it references Dep's export set.
        main_entry_v2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="digest-main-v1",
            referenced_boundary_digest="boundary-includes-dep-exports-v2",
        )
        assert (
            warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="digest-main-v1",
                entry_digest=main_entry_v2,
            )
            is None
        )

        # Independent does not reference Dep; its boundary is unchanged. Hit.
        ind_entry = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="digest-ind-v1",
            referenced_boundary_digest="boundary-no-dep-exports",
        )
        assert (
            warm_cache.load(
                spec,
                unit_key="Independent",
                unit_snapshot_digest="digest-ind-v1",
                entry_digest=ind_entry,
            )
            is not None
        )


class TestCase16DependencyInternalEdit:
    """Case 16: Dependency internal edit (no export change). Dependent units hit."""

    def test_internal_edit_no_export_change_hits(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec(input_scope=AnalyzerInputScope.CLOSURE)

        cold_cache = UnitResultCache(cache_dir)
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest="digest-main-v1",
                referenced_boundary_digest="boundary-stable",
            ),
            findings=[_make_finding("main issue")],
        )

        # Dep's internal body changes but its export fingerprint is unchanged,
        # so Main's referenced boundary digest is unchanged. The entry hits.
        warm_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="digest-main-v1",
            referenced_boundary_digest="boundary-stable",
        )
        loaded = warm_cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=entry,
        )
        assert loaded is not None
        assert warm_cache.hits == 1
        assert warm_cache.misses == 0


class TestCase17ModuleTypeBodyEditInDependency:
    """Case 17: Module type body edit in dependency. Invoking units miss. Non-invoking hit."""

    def test_invoking_units_miss_non_invoking_hit(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec(input_scope=AnalyzerInputScope.CLOSURE)

        cold_cache = UnitResultCache(cache_dir)
        # Invoker references the module type; Bystander does not
        cold_cache.save(
            spec,
            unit_key="Invoker",
            unit_snapshot_digest="digest-invoker-v1",
            entry_digest=compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest="digest-invoker-v1",
                referenced_boundary_digest="boundary-with-moduletype-v1",
            ),
            findings=[_make_finding("invoker issue")],
        )
        cold_cache.save(
            spec,
            unit_key="Bystander",
            unit_snapshot_digest="digest-bystander-v1",
            entry_digest=compute_unit_result_cache_key(
                spec,
                unit_snapshot_digest="digest-bystander-v1",
                referenced_boundary_digest="boundary-no-moduletype",
            ),
            findings=[_make_finding("bystander issue")],
        )

        warm_cache = UnitResultCache(cache_dir)

        # The module type body changes, altering the export fingerprint.
        # Invoker's referenced boundary changes.
        invoker_entry_v2 = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="digest-invoker-v1",
            referenced_boundary_digest="boundary-with-moduletype-v2",
        )
        assert (
            warm_cache.load(
                spec,
                unit_key="Invoker",
                unit_snapshot_digest="digest-invoker-v1",
                entry_digest=invoker_entry_v2,
            )
            is None
        )

        # Bystander does not invoke the module type. Hit.
        bystander_entry = compute_unit_result_cache_key(
            spec,
            unit_snapshot_digest="digest-bystander-v1",
            referenced_boundary_digest="boundary-no-moduletype",
        )
        assert (
            warm_cache.load(
                spec,
                unit_key="Bystander",
                unit_snapshot_digest="digest-bystander-v1",
                entry_digest=bystander_entry,
            )
            is not None
        )


class TestCase21ValidationModeChange:
    """Case 21: Validation mode change (NONE/INVOKED/FULL). All units miss."""

    def test_mode_change_invalidates_all_units(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cold_cache = UnitResultCache(cache_dir)
        for unit_key, digest in (("Main", "digest-main-v1"), ("Module1", "digest-mod1-v1")):
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            cold_cache.save(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=[_make_finding(f"{unit_key} issue")],
            )

        # The validation mode is part of the parser's UnitLoadProofKey. A mode
        # change alters the load proof, which changes every unit's snapshot
        # digest. All units miss.
        warm_cache = UnitResultCache(cache_dir)
        for unit_key, old_digest in (("Main", "digest-main-v1"), ("Module1", "digest-mod1-v1")):
            new_digest = f"{old_digest}-mode-full"
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=new_digest)
            assert (
                warm_cache.load(
                    spec,
                    unit_key=unit_key,
                    unit_snapshot_digest=new_digest,
                    entry_digest=entry,
                )
                is None
            )

        assert warm_cache.misses == 2
        assert warm_cache.hits == 0


# ---------------------------------------------------------------------------
# Group D: corruption and version cases
# ---------------------------------------------------------------------------


class TestCase22CorruptCacheEntryTruncate:
    """Case 22: Corrupt cache entry (truncate file). Entry is a miss. No error."""

    def test_truncated_entry_is_miss_not_error(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        unit_digest = "digest-main-v1"

        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=unit_digest)
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
            findings=[_make_finding("main issue")],
        )

        # Truncate the entry file to simulate corruption
        path = _entry_path(cold_cache, spec, unit_digest, entry)
        original_bytes = path.read_bytes()
        path.write_bytes(original_bytes[: len(original_bytes) // 2])

        # Fresh process: the truncated entry is a miss, not an error
        warm_cache = UnitResultCache(cache_dir)
        loaded = warm_cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
        )
        assert loaded is None
        assert warm_cache.misses == 1
        assert warm_cache.hits == 0


class TestCase23CorruptCacheEntryBadSignature:
    """Case 23: Corrupt cache entry (bad signature). Entry is a miss. No error."""

    def test_bad_signature_is_miss_not_error(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        unit_digest = "digest-main-v1"

        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=unit_digest)
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
            findings=[_make_finding("main issue")],
        )

        # Flip a byte inside the hex signature portion of the envelope.
        # Layout: MAGIC + <64 hex chars> + "\n" + pickled payload.
        path = _entry_path(cold_cache, spec, unit_digest, entry)
        original = path.read_bytes()
        magic_len = len(cache_module._PICKLE_CACHE_MAGIC)
        sig_start = magic_len
        corrupted = bytearray(original)
        corrupted[sig_start] = ord("0") if corrupted[sig_start] != ord("0") else ord("1")
        path.write_bytes(bytes(corrupted))

        warm_cache = UnitResultCache(cache_dir)
        loaded = warm_cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
        )
        assert loaded is None
        assert warm_cache.misses == 1
        assert warm_cache.hits == 0


class TestCase24VersionMismatch:
    """Case 24: Version mismatch (bump analyzer version). All entries for that analyzer miss."""

    def test_analyzer_version_bump_invalidates_all_entries(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec_v1 = _make_spec(version="2026-12-25-test-1")
        spec_v2 = _make_spec(version="2026-12-26-test-2")

        cold_cache = UnitResultCache(cache_dir)
        for unit_key, digest in (("Main", "digest-main-v1"), ("Module1", "digest-mod1-v1")):
            entry = compute_unit_result_cache_key(spec_v1, unit_snapshot_digest=digest)
            cold_cache.save(
                spec_v1,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=[_make_finding(f"{unit_key} issue")],
            )

        # Analyzer version bumped between runs: the entry digest changes
        # because spec.version is part of the key payload.
        warm_cache = UnitResultCache(cache_dir)
        for unit_key, digest in (("Main", "digest-main-v1"), ("Module1", "digest-mod1-v1")):
            entry_v2 = compute_unit_result_cache_key(spec_v2, unit_snapshot_digest=digest)
            assert (
                warm_cache.load(
                    spec_v2,
                    unit_key=unit_key,
                    unit_snapshot_digest=digest,
                    entry_digest=entry_v2,
                )
                is None
            )

        assert warm_cache.misses == 2
        assert warm_cache.hits == 0

    def test_result_cache_version_bump_invalidates_all_entries(self, tmp_path: Path) -> None:
        """Bumping result_cache_version also invalidates, independent of version."""
        cache_dir = tmp_path / "cache"
        spec_v1 = _make_spec(result_cache_version="1")
        spec_v2 = _make_spec(result_cache_version="2")
        unit_digest = "digest-main-v1"

        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(spec_v1, unit_snapshot_digest=unit_digest)
        cold_cache.save(
            spec_v1,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
            findings=[_make_finding("main issue")],
        )

        warm_cache = UnitResultCache(cache_dir)
        entry_v2 = compute_unit_result_cache_key(spec_v2, unit_snapshot_digest=unit_digest)
        assert (
            warm_cache.load(
                spec_v2,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry_v2,
            )
            is None
        )


# ---------------------------------------------------------------------------
# Group E: mode cases
# ---------------------------------------------------------------------------


class TestCase25NoCacheRunAfterWarmCache:
    """Case 25: --no-cache run after warm cache. Cache bypassed. Findings identical."""

    def test_no_cache_bypass_produces_identical_findings(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        unit_digest = "digest-main-v1"
        # These are the findings the producer emits on a --no-cache run
        producer_findings = [_make_finding("main issue"), _make_finding("second issue", kind="magic_number", line=20)]

        # Warm the cache (simulates a prior cached run)
        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=unit_digest)
        cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
            findings=producer_findings,
        )

        # A --no-cache run bypasses the cache entirely. The findings come
        # straight from the producer. Verify the cached findings are
        # byte-identical to what the producer emits.
        warm_cache = UnitResultCache(cache_dir)
        loaded = warm_cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
        )
        assert loaded is not None
        cached_findings = [cf.to_finding() for cf in loaded.findings]
        _assert_findings_identical(producer_findings, cached_findings)

    def test_unit_cache_coordinates_returns_none_when_env_var_unset(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without SATTLINT_UNIT_RESULT_CACHE, the per-unit cache is not consulted."""
        monkeypatch.delenv("SATTLINT_UNIT_RESULT_CACHE", raising=False)

        run = _MockRun()
        spec = _make_spec()
        assert analyzer_workers._unit_cache_coordinates(run, spec) is None


class TestCase26ReadOnlyModeWarmCache:
    """Case 26: Read-only mode with warm cache. Entries read, none written. Findings identical."""

    def test_read_only_reads_without_writing(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        unit_digest = "digest-main-v1"
        findings = [_make_finding("main issue")]

        # Warm the cache with a read-write instance
        rw_cache = UnitResultCache(cache_dir, read_only=False)
        entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=unit_digest)
        rw_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
            findings=findings,
        )
        entries_before = set(rw_cache.cache_dir.rglob("*.pickle"))

        # Read-only fresh process: entries are read, none written
        ro_cache = UnitResultCache(cache_dir, read_only=True)
        loaded = ro_cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest=unit_digest,
            entry_digest=entry,
        )
        assert loaded is not None
        _assert_findings_identical(findings, [cf.to_finding() for cf in loaded.findings])
        assert ro_cache.hits == 1

        # No new entries were written
        entries_after = set(ro_cache.cache_dir.rglob("*.pickle"))
        assert entries_after == entries_before

        # Save is refused in read-only mode
        assert (
            ro_cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest=unit_digest,
                entry_digest=entry,
                findings=findings,
            )
            is False
        )


class TestCase27ReadOnlyModeColdCache:
    """Case 27: Read-only mode with cold cache. All misses. No writes attempted."""

    def test_read_only_cold_cache_all_misses_no_writes(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        # Cold cache: directory does not exist yet. Read-only mode must not
        # create it.
        ro_cache = UnitResultCache(cache_dir, read_only=True)
        assert not ro_cache.cache_dir.exists()

        entry = compute_unit_result_cache_key(spec, unit_snapshot_digest="digest-main-v1")
        loaded = ro_cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=entry,
        )
        assert loaded is None
        assert ro_cache.misses == 1
        assert ro_cache.hits == 0

        # Save is refused and creates nothing
        assert (
            ro_cache.save(
                spec,
                unit_key="Main",
                unit_snapshot_digest="digest-main-v1",
                entry_digest=entry,
                findings=[_make_finding("main issue")],
            )
            is False
        )
        assert not ro_cache.cache_dir.exists()


class TestCase28PluginAnalyzerWithoutScopeDeclaration:
    """Case 28: Plugin analyzer without scope declaration. Cached at project scope, not per-unit."""

    def test_project_scope_spec_not_per_unit_cached(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A spec defaulting to PROJECT scope is excluded from per-unit caching."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")

        # A plugin analyzer that does not declare input_scope defaults to
        # PROJECT (conservative). _unit_cache_coordinates returns None for
        # PROJECT scope, so the per-unit cache is never consulted.
        plugin_spec = _make_spec(
            key="plugin-analyzer",
            input_scope=AnalyzerInputScope.PROJECT,
            output_granularity=AnalyzerOutputGranularity.PER_TARGET,
            result_cache_version="",
        )
        run = _MockRun()
        assert analyzer_workers._unit_cache_coordinates(run, plugin_spec) is None

    def test_per_target_granularity_not_per_unit_cached(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A spec with PER_TARGET granularity is excluded from per-unit caching."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")

        spec = _make_spec(output_granularity=AnalyzerOutputGranularity.PER_TARGET)
        run = _MockRun()
        assert analyzer_workers._unit_cache_coordinates(run, spec) is None

    def test_empty_result_cache_version_not_cached(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A spec with empty result_cache_version has not been migrated."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")

        spec = _make_spec(result_cache_version="")
        run = _MockRun()
        assert analyzer_workers._unit_cache_coordinates(run, spec) is None


# ---------------------------------------------------------------------------
# Group F: eviction and partial hit
# ---------------------------------------------------------------------------


class TestCase20TargetSetChange:
    """Case 20: Target set change. Unit-scoped analyzers for unaffected units hit.

    The project-scoped analyzer miss path is handled by the report cache, not
    the per-unit result cache, so only the unit-scoped half is tested here.
    """

    def test_unaffected_units_hit_after_target_set_change(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        cold_cache = UnitResultCache(cache_dir)
        for unit_key, digest in (("Main", "digest-main-v1"), ("Module1", "digest-mod1-v1")):
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            cold_cache.save(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=[_make_finding(f"{unit_key} issue")],
            )

        # A target is added or removed. The project revision changes, but the
        # per-unit snapshot digests for unaffected units do not change.
        warm_cache = UnitResultCache(cache_dir)
        for unit_key, digest in (("Main", "digest-main-v1"), ("Module1", "digest-mod1-v1")):
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            loaded = warm_cache.load(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
            )
            assert loaded is not None, f"Expected hit for unaffected {unit_key}"

        assert warm_cache.hits == 2
        assert warm_cache.misses == 0


class TestCase29EvictionExceedSizeBound:
    """Case 29: Eviction: exceed size bound. LRU entries pruned.

    The cache is constructed with a tiny max_size_bytes. After saving enough
    entries to exceed the bound, the least-recently-written entries are
    pruned. A subsequent fresh process recomputes the pruned units (cache
    miss) while the surviving entries still hit. Findings remain identical.
    """

    def test_lru_eviction_on_size_bound(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        # Compute entry sizes first so we can set a bound that fits some
        # entries but not all. Each entry is a signed pickle envelope.
        probe_cache = UnitResultCache(cache_dir)
        probe_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest="digest-probe")
        probe_cache.save(
            spec,
            unit_key="Probe",
            unit_snapshot_digest="digest-probe",
            entry_digest=probe_entry,
            findings=[_make_finding("probe issue")],
        )
        probe_path = _entry_path(probe_cache, spec, "digest-probe", probe_entry)
        entry_size = probe_path.stat().st_size
        probe_cache.clear_analyzer(spec.key)

        # Bound fits exactly two entries; the third save evicts the oldest.
        max_size = entry_size * 2

        units = {
            "Main": ("digest-main-v1", [_make_finding("main issue")]),
            "Module1": ("digest-mod1-v1", [_make_finding("mod1 issue")]),
            "Module2": ("digest-mod2-v1", [_make_finding("mod2 issue")]),
        }

        # Save all three entries first with a large bound, then set explicit
        # mtimes so the LRU order is deterministic (oldest = Main).
        setup_cache = UnitResultCache(cache_dir)
        saved_entries: dict[str, str] = {}
        for unit_key, (digest, findings) in units.items():
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            assert setup_cache.save(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=findings,
            )
            saved_entries[unit_key] = entry

        # Set strictly increasing mtimes: Main oldest, Module2 newest
        base_ns = time.time_ns()
        for i, unit_key in enumerate(("Main", "Module1", "Module2")):
            digest = units[unit_key][0]
            path = _entry_path(setup_cache, spec, digest, saved_entries[unit_key])
            mtime_ns = base_ns + i * 1_000_000_000  # 1 second apart
            os.utime(path, ns=(mtime_ns, mtime_ns))

        # Now open with the tight bound and save one more entry to trigger
        # eviction. The oldest entry (Main) is pruned.
        evicting_cache = UnitResultCache(cache_dir, max_size_bytes=max_size)
        trigger_digest = "digest-trigger"
        trigger_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=trigger_digest)
        assert evicting_cache.save(
            spec,
            unit_key="Trigger",
            unit_snapshot_digest=trigger_digest,
            entry_digest=trigger_entry,
            findings=[_make_finding("trigger issue")],
        )

        assert evicting_cache.evicted_records >= 1

        # Fresh process: the oldest entry (Main) was evicted and misses;
        # the newer entries still hit with identical findings.
        warm_cache = UnitResultCache(cache_dir, max_size_bytes=max_size)

        main_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest="digest-main-v1")
        assert (
            warm_cache.load(
                spec,
                unit_key="Main",
                unit_snapshot_digest="digest-main-v1",
                entry_digest=main_entry,
            )
            is None
        )

        # Module2 (newest of the original three) survives
        mod2_digest, mod2_findings = units["Module2"]
        mod2_entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=mod2_digest)
        loaded = warm_cache.load(
            spec,
            unit_key="Module2",
            unit_snapshot_digest=mod2_digest,
            entry_digest=mod2_entry,
        )
        assert loaded is not None, "Expected hit for surviving Module2"
        _assert_findings_identical(mod2_findings, [cf.to_finding() for cf in loaded.findings])

        # Recompute the evicted unit: the producer runs and the entry is
        # saved again.
        recomputed = [_make_finding("main issue")]
        warm_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=main_entry,
            findings=recomputed,
        )

        # Final fresh process: Main now hits (it was just re-saved).
        final_cache = UnitResultCache(cache_dir, max_size_bytes=max_size)
        loaded = final_cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest="digest-main-v1",
            entry_digest=main_entry,
        )
        assert loaded is not None
        _assert_findings_identical(recomputed, [cf.to_finding() for cf in loaded.findings])


class TestCase30ProducerGroupPartialHit:
    """Case 30: Producer-group partial hit. Only cold units run producer. Warm units splice from cache."""

    def test_partial_hit_only_cold_units_miss(self, tmp_path: Path) -> None:
        cache_dir = tmp_path / "cache"
        spec = _make_spec()

        # Simulate a prior run that cached Main and Module1 but not Module2
        # (for example, Module2 was added after the last run).
        cold_cache = UnitResultCache(cache_dir)
        warm_units = {
            "Main": ("digest-main-v1", [_make_finding("main issue")]),
            "Module1": ("digest-mod1-v1", [_make_finding("mod1 issue")]),
        }
        for unit_key, (digest, findings) in warm_units.items():
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            cold_cache.save(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
                findings=findings,
            )

        # Fresh process: Main and Module1 hit from cache; Module2 is cold
        warm_cache = UnitResultCache(cache_dir)

        spliced_findings: dict[str, list[AnalysisFinding]] = {}
        producer_runs: list[str] = []

        all_units = {
            "Main": "digest-main-v1",
            "Module1": "digest-mod1-v1",
            "Module2": "digest-mod2-v1",
        }
        for unit_key, digest in all_units.items():
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            loaded = warm_cache.load(
                spec,
                unit_key=unit_key,
                unit_snapshot_digest=digest,
                entry_digest=entry,
            )
            if loaded is not None:
                # Warm: splice from cache
                spliced_findings[unit_key] = [cf.to_finding() for cf in loaded.findings]
            else:
                # Cold: run the producer
                producer_runs.append(unit_key)
                produced = [_make_finding(f"{unit_key} issue")]
                spliced_findings[unit_key] = produced
                warm_cache.save(
                    spec,
                    unit_key=unit_key,
                    unit_snapshot_digest=digest,
                    entry_digest=entry,
                    findings=produced,
                )

        # Only the cold unit ran the producer
        assert producer_runs == ["Module2"]
        assert warm_cache.hits == 2
        assert warm_cache.misses == 1

        # Warm units spliced byte-identical findings from cache
        _assert_findings_identical(warm_units["Main"][1], spliced_findings["Main"])
        _assert_findings_identical(warm_units["Module1"][1], spliced_findings["Module1"])

        # A subsequent fresh process now hits all three units
        final_cache = UnitResultCache(cache_dir)
        for unit_key, digest in all_units.items():
            entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=digest)
            assert (
                final_cache.load(
                    spec,
                    unit_key=unit_key,
                    unit_snapshot_digest=digest,
                    entry_digest=entry,
                )
                is not None
            )
        assert final_cache.hits == 3
        assert final_cache.misses == 0


# ---------------------------------------------------------------------------
# Shared mock for wiring-level tests
# ---------------------------------------------------------------------------


class _MockRun:
    """Minimal stand-in for AnalyzerRun in _unit_cache_coordinates tests.

    Provides just enough surface for the early-return guards (env var, spec
    metadata) that the mode cases exercise. The guards under test return
    before touching run.graph or run.context.
    """

    cfg: ClassVar[dict[str, object]] = {}

    @property
    def graph(self) -> None:
        raise AttributeError("graph should not be reached in guard-clause tests")

    @property
    def context(self) -> None:
        raise AttributeError("context should not be reached in guard-clause tests")


# ---------------------------------------------------------------------------
# Real digest path: exercises the parser's unit_datecode_digest end-to-end
# ---------------------------------------------------------------------------


_REAL_DIGEST_HEADER = (
    '"Syntax version 2.23"\n'
    '"Original file date: ---"\n'
    '"Program date: ---, name: {name}"\n'
    "BasePicture Invocation ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0 ) : MODULEDEFINITION DateCode_ 1\n"
)

_REAL_DIGEST_FOOTER = "ENDDEF (*BasePicture*);\n"


def _real_digest_source(name: str, datecode: int) -> str:
    return (
        _REAL_DIGEST_HEADER.format(name=name)
        + f"TYPEDEFINITIONS\n   Rec = RECORD DateCode_ {datecode}\n      Value: integer;\n   ENDDEF (*Rec*);\n"
        + _REAL_DIGEST_FOOTER
    )


def _load_real_project(root: Path, targets: tuple[str, ...] = ("Main",)) -> parser_api.SattLineProject:
    return parser_api.SattLineProject.load(
        [root],
        mode=parser_api.LoadMode.DRAFT,
        targets=targets,
        validate=parser_api.LoadValidation.NONE,
    )


class TestRealUnitDatecodeDigest:
    """Exercises the real parser unit_datecode_digest path, not a fake digest.

    The edit-matrix cases above use synthetic digest strings. These tests
    prove the production digest path works end-to-end: a real SattLine source
    file is loaded, the parser computes the datecode-based digest, and the
    digest changes when the datecode changes.
    """

    def test_real_digest_is_deterministic(self, tmp_path: Path) -> None:
        root = tmp_path / "libs"
        root.mkdir()
        (root / "Main.s").write_text(_real_digest_source("Main", 2), encoding="utf-8")
        project = _load_real_project(root)
        adapter = parser_api.SnapshotAdapter(project)

        first = adapter.unit_datecode_digest("Main")
        second = adapter.unit_datecode_digest("Main")

        assert first is not None
        assert len(first) == 64  # SHA-256 hex digest
        assert first == second

    def test_real_digest_changes_with_datecode(self, tmp_path: Path) -> None:
        root = tmp_path / "libs"
        root.mkdir()
        (root / "Main.s").write_text(_real_digest_source("Main", 2), encoding="utf-8")
        project = _load_real_project(root)
        adapter = parser_api.SnapshotAdapter(project)
        digest_v2 = adapter.unit_datecode_digest("Main")
        assert digest_v2 is not None

        (root / "Main.s").write_text(_real_digest_source("Main", 3), encoding="utf-8")
        project2 = _load_real_project(root)
        adapter2 = parser_api.SnapshotAdapter(project2)
        digest_v3 = adapter2.unit_datecode_digest("Main")

        assert digest_v3 is not None
        assert digest_v3 != digest_v2

    def test_real_digest_feeds_cache_key(self, tmp_path: Path) -> None:
        """The real digest produces a working cache key for save/load round-trip."""
        root = tmp_path / "libs"
        root.mkdir()
        (root / "Main.s").write_text(_real_digest_source("Main", 2), encoding="utf-8")
        project = _load_real_project(root)
        adapter = parser_api.SnapshotAdapter(project)
        real_digest = adapter.unit_datecode_digest("Main")
        assert real_digest is not None

        cache_dir = tmp_path / "cache"
        spec = _make_spec()
        findings = [_make_finding("main issue")]

        cold_cache = UnitResultCache(cache_dir)
        entry = compute_unit_result_cache_key(spec, unit_snapshot_digest=real_digest)
        assert cold_cache.save(
            spec,
            unit_key="Main",
            unit_snapshot_digest=real_digest,
            entry_digest=entry,
            findings=findings,
        )

        warm_cache = UnitResultCache(cache_dir)
        loaded = warm_cache.load(
            spec,
            unit_key="Main",
            unit_snapshot_digest=real_digest,
            entry_digest=entry,
        )
        assert loaded is not None
        _assert_findings_identical(findings, [cf.to_finding() for cf in loaded.findings])

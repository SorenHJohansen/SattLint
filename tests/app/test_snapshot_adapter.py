# pyright: reportPrivateUsage=false
"""Tests for the memoizing snapshot adapter shared by one target run.

Proves that the datecode digest methods compute once per unit per adapter
instance, that alias spellings of one unit share a memo entry, that fail-closed
``None`` results are memoized like any other value, and that two cache-enabled
analyzers on one run trigger one digest computation between them.
"""

from __future__ import annotations

from typing import cast
from unittest.mock import MagicMock

import pytest

from sattlint.analyzers.framework import (
    AnalysisContext,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
    AnalyzerSpec,
    Report,
)
from sattlint.application import analyzer_workers
from sattlint.application.snapshot_adapter import MemoizedSnapshotAdapter
from sattlint.parser_api import (
    DeclarationRevisionInventory,
    SattLineProgram,
    SnapshotAdapter,
    UnitKind,
)


def _make_spec(*, key: str = "test-analyzer") -> AnalyzerSpec:
    def _noop_run(context: AnalysisContext) -> Report:
        raise NotImplementedError

    return AnalyzerSpec(
        key=key,
        name="Test analyzer",
        description="Test",
        run=_noop_run,
        version="2026-12-25-test-1",
        input_scope=AnalyzerInputScope.CLOSURE,
        output_granularity=AnalyzerOutputGranularity.PER_UNIT,
        result_cache_version="1",
    )


def _adapter_double() -> tuple[MemoizedSnapshotAdapter, MagicMock, MagicMock]:
    """A memoizing adapter over a project double with one stable unit identity."""
    project = MagicMock()
    program = MagicMock()
    program.identity.key = "main"
    project.get.return_value = program
    return MemoizedSnapshotAdapter(project), project, program


def _inventory_double() -> DeclarationRevisionInventory:
    return cast(DeclarationRevisionInventory, MagicMock())


class TestUnitDatecodeDigestMemo:
    def test_computes_once_per_unit_identity(self, monkeypatch: pytest.MonkeyPatch) -> None:
        adapter, _project, _program = _adapter_double()
        calls: list[str | SattLineProgram] = []

        def fake_digest(self: SnapshotAdapter, unit: str | SattLineProgram) -> str:
            del self
            calls.append(unit)
            return "unit-digest"

        monkeypatch.setattr(SnapshotAdapter, "unit_datecode_digest", fake_digest)

        assert adapter.unit_datecode_digest("Main") == "unit-digest"
        # Any spelling that resolves to the same unit shares the memo entry.
        assert adapter.unit_datecode_digest("MAIN") == "unit-digest"
        assert calls == ["Main"]

    def test_memoizes_the_fail_closed_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        adapter, _project, _program = _adapter_double()
        calls: list[str | SattLineProgram] = []

        def fake_digest(self: SnapshotAdapter, unit: str | SattLineProgram) -> None:
            del self
            calls.append(unit)
            return None

        monkeypatch.setattr(SnapshotAdapter, "unit_datecode_digest", fake_digest)

        assert adapter.unit_datecode_digest("Main") is None
        assert adapter.unit_datecode_digest("Main") is None
        assert calls == ["Main"]

    def test_different_units_compute_separately(self, monkeypatch: pytest.MonkeyPatch) -> None:
        project = MagicMock()
        programs: dict[str, MagicMock] = {}

        def get(name: str) -> MagicMock:
            key = name.casefold()
            if key not in programs:
                program = MagicMock()
                program.identity.key = key
                programs[key] = program
            return programs[key]

        project.get.side_effect = get
        adapter = MemoizedSnapshotAdapter(project)
        calls: list[str | SattLineProgram] = []

        def fake_digest(self: SnapshotAdapter, unit: str | SattLineProgram) -> str:
            del self
            calls.append(unit)
            return f"digest-{unit}"

        monkeypatch.setattr(SnapshotAdapter, "unit_datecode_digest", fake_digest)

        assert adapter.unit_datecode_digest("UnitA") == "digest-UnitA"
        assert adapter.unit_datecode_digest("UnitB") == "digest-UnitB"
        assert adapter.unit_datecode_digest("UnitA") == "digest-UnitA"
        assert calls == ["UnitA", "UnitB"]


class TestBoundaryDatecodeDigestMemo:
    def test_computes_once_per_unit_identity(self, monkeypatch: pytest.MonkeyPatch) -> None:
        adapter, _project, _program = _adapter_double()
        calls: list[str | SattLineProgram] = []

        def fake_digest(self: SnapshotAdapter, unit: str | SattLineProgram) -> str:
            del self
            calls.append(unit)
            return "boundary-digest"

        monkeypatch.setattr(SnapshotAdapter, "boundary_datecode_digest", fake_digest)

        assert adapter.boundary_datecode_digest("Main") == "boundary-digest"
        assert adapter.boundary_datecode_digest("main") == "boundary-digest"
        assert calls == ["Main"]


class TestRevisionInventoryMemo:
    def test_computes_once_per_unit_and_kind(self, monkeypatch: pytest.MonkeyPatch) -> None:
        adapter, _project, _program = _adapter_double()
        calls: list[tuple[str | SattLineProgram, UnitKind]] = []
        inventory = _inventory_double()

        def fake_inventory(
            self: SnapshotAdapter,
            unit: str | SattLineProgram,
            *,
            unit_kind: UnitKind = UnitKind.UNKNOWN,
        ) -> DeclarationRevisionInventory:
            del self
            calls.append((unit, unit_kind))
            return inventory

        monkeypatch.setattr(SnapshotAdapter, "revision_inventory", fake_inventory)

        assert adapter.revision_inventory("Main") is inventory
        assert adapter.revision_inventory("main") is inventory
        assert calls == [("Main", UnitKind.UNKNOWN)]

    def test_unit_kind_is_part_of_the_memo_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        adapter, _project, _program = _adapter_double()
        calls: list[tuple[str | SattLineProgram, UnitKind]] = []

        def fake_inventory(
            self: SnapshotAdapter,
            unit: str | SattLineProgram,
            *,
            unit_kind: UnitKind = UnitKind.UNKNOWN,
        ) -> DeclarationRevisionInventory:
            del self
            calls.append((unit, unit_kind))
            return _inventory_double()

        monkeypatch.setattr(SnapshotAdapter, "revision_inventory", fake_inventory)

        adapter.revision_inventory("Main")
        adapter.revision_inventory("Main", unit_kind=UnitKind.PROGRAM)
        assert calls == [("Main", UnitKind.UNKNOWN), ("Main", UnitKind.PROGRAM)]


class TestSharedAdapterAcrossAnalyzers:
    def test_two_analyzers_trigger_one_digest_computation(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """One run's shared adapter serves every cache-enabled analyzer."""
        monkeypatch.setenv("SATTLINT_UNIT_RESULT_CACHE", "1")
        adapter, project, program = _adapter_double()
        program.graphics = None
        program.distribution_path = None
        project.source_snapshots = {}

        unit_calls: list[str | SattLineProgram] = []
        boundary_calls: list[str | SattLineProgram] = []

        def fake_unit_digest(self: SnapshotAdapter, unit: str | SattLineProgram) -> str:
            del self
            unit_calls.append(unit)
            return "unit-digest"

        def fake_boundary_digest(self: SnapshotAdapter, unit: str | SattLineProgram) -> str:
            del self
            boundary_calls.append(unit)
            return "boundary-digest"

        monkeypatch.setattr(SnapshotAdapter, "unit_datecode_digest", fake_unit_digest)
        monkeypatch.setattr(SnapshotAdapter, "boundary_datecode_digest", fake_boundary_digest)

        graph = MagicMock()
        graph.project = project
        graph.program_name_for.return_value = "Main"

        run = MagicMock()
        run.graph = graph
        run.context = MagicMock()
        run.cfg = {}
        run.snapshot_adapter = adapter

        first = analyzer_workers._unit_cache_coordinates(run, _make_spec(key="first"))
        second = analyzer_workers._unit_cache_coordinates(run, _make_spec(key="second"))

        assert first is not None
        assert second is not None
        assert first[1] == second[1] == "unit-digest"
        assert unit_calls == ["Main"]
        assert boundary_calls == ["Main"]

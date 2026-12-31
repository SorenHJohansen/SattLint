"""Memoizing snapshot adapter shared by one target run's analyzers."""

from __future__ import annotations

from ..parser_api import (
    DeclarationRevisionInventory,
    SattLineProgram,
    SattLineProject,
    SnapshotAdapter,
    UnitKind,
)

__all__ = ["MemoizedSnapshotAdapter"]


class MemoizedSnapshotAdapter(SnapshotAdapter):
    """SnapshotAdapter that memoizes per-unit digest computation.

    Every cache-enabled analyzer in a target run asks the adapter for the same
    datecode digests, and the parser adapter derives them from scratch on each
    call. Sharing one memoizing instance across the run's analyzers lets each
    digest compute once per unit per run. The instance lives and dies with the
    loaded project, which analyzers never mutate, so a memoized value stays
    valid for the instance's lifetime. Memos key on the unit's canonical
    language identity, so alias spellings of one unit share one entry.
    """

    def __init__(self, project: SattLineProject) -> None:
        super().__init__(project)
        self._memo_project = project
        self._inventory_memo: dict[tuple[str, UnitKind], DeclarationRevisionInventory] = {}
        self._unit_digest_memo: dict[str, str | None] = {}
        self._boundary_digest_memo: dict[str, str | None] = {}

    def _unit_key(self, unit: str | SattLineProgram) -> str:
        """Canonical language identity key of the unit *unit* designates."""
        program = unit if isinstance(unit, SattLineProgram) else self._memo_project.get(unit)
        return program.identity.key

    def revision_inventory(
        self,
        unit: str | SattLineProgram,
        *,
        unit_kind: UnitKind = UnitKind.UNKNOWN,
    ) -> DeclarationRevisionInventory:
        """Memoized source-proven declaration revision inventory for *unit*."""
        key = (self._unit_key(unit), unit_kind)
        if key not in self._inventory_memo:
            self._inventory_memo[key] = super().revision_inventory(unit, unit_kind=unit_kind)
        return self._inventory_memo[key]

    def unit_datecode_digest(self, unit: str | SattLineProgram) -> str | None:
        """Memoized datecode-based content digest for *unit*."""
        key = self._unit_key(unit)
        if key not in self._unit_digest_memo:
            self._unit_digest_memo[key] = super().unit_datecode_digest(unit)
        return self._unit_digest_memo[key]

    def boundary_datecode_digest(self, unit: str | SattLineProgram) -> str | None:
        """Memoized datecode-based boundary digest for *unit*'s dependencies."""
        key = self._unit_key(unit)
        if key not in self._boundary_digest_memo:
            self._boundary_digest_memo[key] = super().boundary_datecode_digest(unit)
        return self._boundary_digest_memo[key]

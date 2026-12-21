"""Typed measurement values for load, scan, inspect, and review work.

The values stay immutable and serializable so a caller can carry timings and
counters beside a result without reaching into the recorder that collected
them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "CounterSnapshot",
    "MeasurementSnapshot",
    "ParserCounterDelta",
    "PipelineStage",
    "StageDuration",
    "StageTimings",
]


class PipelineStage(StrEnum):
    """Canonical stage names used by pipeline timing records."""

    LOAD = "load"
    PARSER_LOAD = "parser_load"
    AST_CACHE_DECODE = "ast_cache_decode"
    AST_CACHE_FREEZE = "ast_cache_freeze"
    VALIDATE = "validate"
    INDEX = "index"
    CACHE_MANIFEST = "cache_manifest"
    SNAPSHOT_QUERY_BUILD = "snapshot_query_build"
    REFERENCES_OFF_BUILD = "references_off_build"
    REFERENCES_ON_BUILD = "references_on_build"
    QUERY = "query"
    CODE_MODEL = "code_model"
    DIFF = "diff"
    RELEVANCE = "relevance"
    ARTIFACT_WRITE = "artifact_write"


@dataclass(frozen=True, slots=True)
class StageDuration:
    """One measured pipeline stage."""

    stage: PipelineStage
    duration_ms: float

    def to_dict(self) -> dict[str, object]:
        return {"stage": self.stage.value, "duration_ms": self.duration_ms}


@dataclass(frozen=True, slots=True)
class StageTimings:
    """Ordered stage durations in milliseconds."""

    durations: tuple[StageDuration, ...] = ()

    def duration_ms(self, stage: PipelineStage) -> float:
        for entry in self.durations:
            if entry.stage is stage:
                return entry.duration_ms
        return 0.0

    def to_dict(self) -> dict[str, float]:
        return {entry.stage.value: entry.duration_ms for entry in self.durations}

    def __bool__(self) -> bool:
        return bool(self.durations)


@dataclass(frozen=True, slots=True)
class CounterSnapshot:
    """Immutable counter values recorded for one or more operations."""

    files_hashed: int = 0
    bytes_hashed: int = 0
    entries_stated: int = 0
    root_listings: int = 0
    sidecar_reads: int = 0
    report_probes: int = 0
    ast_cache_hits: int = 0
    ast_cache_misses: int = 0
    parser_lookup_hits: int = 0
    parser_lookup_misses: int = 0
    ast_decode_ms: float = 0.0
    ast_freeze_ms: float = 0.0
    parser_cache_enabled: bool | None = None

    def to_dict(self) -> dict[str, int | float | bool | None]:
        return {
            "files_hashed": self.files_hashed,
            "bytes_hashed": self.bytes_hashed,
            "entries_stated": self.entries_stated,
            "root_listings": self.root_listings,
            "sidecar_reads": self.sidecar_reads,
            "report_probes": self.report_probes,
            "ast_cache_hits": self.ast_cache_hits,
            "ast_cache_misses": self.ast_cache_misses,
            "parser_lookup_hits": self.parser_lookup_hits,
            "parser_lookup_misses": self.parser_lookup_misses,
            "ast_decode_ms": self.ast_decode_ms,
            "ast_freeze_ms": self.ast_freeze_ms,
            "parser_cache_enabled": self.parser_cache_enabled,
        }


@dataclass(frozen=True, slots=True)
class MeasurementSnapshot:
    """Stage timings and counters captured for one operation."""

    stage_timings: StageTimings = StageTimings()
    counters: CounterSnapshot = CounterSnapshot()

    def to_payload(self) -> dict[str, object]:
        return {
            "stage_timings_ms": self.stage_timings.to_dict(),
            "counters": self.counters.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class ParserCounterDelta:
    """Parser-owned counters that can be attached to a SattLint load record.

    The parser package owns discovery, hashing, and AST cache work. This value
    is the SattLint-side attach point for a shared load-session stats result:
    fields default to zero so a parser release can publish only what it
    measures without changing the SattLint result shape.
    """

    files_hashed: int = 0
    bytes_hashed: int = 0
    entries_stated: int = 0
    root_listings: int = 0
    sidecar_reads: int = 0
    report_probes: int = 0
    ast_cache_hits: int = 0
    ast_cache_misses: int = 0
    parser_lookup_hits: int = 0
    parser_lookup_misses: int = 0
    ast_decode_ms: float = 0.0
    ast_freeze_ms: float = 0.0
    parser_cache_enabled: bool | None = None

    @classmethod
    def from_counters(cls, snapshot: CounterSnapshot) -> ParserCounterDelta:
        return cls(
            files_hashed=snapshot.files_hashed,
            bytes_hashed=snapshot.bytes_hashed,
            entries_stated=snapshot.entries_stated,
            root_listings=snapshot.root_listings,
            sidecar_reads=snapshot.sidecar_reads,
            report_probes=snapshot.report_probes,
            ast_cache_hits=snapshot.ast_cache_hits,
            ast_cache_misses=snapshot.ast_cache_misses,
            parser_lookup_hits=snapshot.parser_lookup_hits,
            parser_lookup_misses=snapshot.parser_lookup_misses,
            ast_decode_ms=snapshot.ast_decode_ms,
            ast_freeze_ms=snapshot.ast_freeze_ms,
            parser_cache_enabled=snapshot.parser_cache_enabled,
        )

    def as_mapping(self) -> Mapping[str, int | float | bool | None]:
        return CounterSnapshot(
            files_hashed=self.files_hashed,
            bytes_hashed=self.bytes_hashed,
            entries_stated=self.entries_stated,
            root_listings=self.root_listings,
            sidecar_reads=self.sidecar_reads,
            report_probes=self.report_probes,
            ast_cache_hits=self.ast_cache_hits,
            ast_cache_misses=self.ast_cache_misses,
            parser_lookup_hits=self.parser_lookup_hits,
            parser_lookup_misses=self.parser_lookup_misses,
            ast_decode_ms=self.ast_decode_ms,
            ast_freeze_ms=self.ast_freeze_ms,
            parser_cache_enabled=self.parser_cache_enabled,
        ).to_dict()

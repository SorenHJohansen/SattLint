"""SattLint Change Review: semantic diff and block-centric context capability.

The Change Review turns an official (baseline) project version and a draft
(modified) version into a single compact, self-contained review artifact that
is equally useful to humans and external AI reviewers.

The review is organized around equation blocks and sequences as units of
behavioural context: for every semantic change it includes the complete
containing block, the related blocks/sequences that read or write the changed
variables, and the definitions of every variable involved — each with an
explicit reason for inclusion. Module-instance parameter connections are
reviewed as first-class changes alongside code statements and declarations.

This capability is intentionally independent of static analysis: no analyzers
run, no diagnostics are collected, and the review never depends on analyzer
results. It reuses the loaded parser project's resolved index and the
per-module semantic code model as the source of truth.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..config.types import ConfigDict
from ..core import profiling as profiling_module
from ..core.instrumentation import (
    instrumentation_session,
    record_counter_stage_timings,
    track_stage,
)
from ..models.measurements import CounterSnapshot, PipelineStage, StageTimings
from .artifacts import write_review_artifact
from .facts import BlockContext, ChangeSemanticContext, RelevanceResult, SymbolFact
from .impact import compute_relevance
from .loader import VersionSnapshot, load_version_snapshot, review_target_source_problem
from .review import ChangeReview, ReviewContextBlock, build_change_review
from .review_work import ReviewWorkCounts, measure_review_work
from .semantic_diff import ChangeChange, ChangeKind, SourceLocation, compute_semantic_diff
from .serialization.html_serializer import review_to_html
from .serialization.json_serializer import review_to_json
from .serialization.markdown_serializer import review_to_markdown
from .source import SourceTextProvider

__all__ = [
    "BlockContext",
    "ChangeChange",
    "ChangeKind",
    "ChangeReview",
    "ChangeSemanticContext",
    "RelevanceResult",
    "ReviewContextBlock",
    "ReviewWorkCounts",
    "SourceLocation",
    "SymbolFact",
    "VersionSnapshot",
    "build_change_review",
    "compute_relevance",
    "compute_semantic_diff",
    "generate_change_review",
    "load_version_snapshot",
    "review_target_source_problem",
    "review_to_html",
    "review_to_json",
    "review_to_markdown",
    "write_review_artifact",
]


@dataclass(frozen=True)
class ChangeReviewResult:
    review: ChangeReview
    html_path: Path
    stage_timings: StageTimings = field(default_factory=StageTimings)
    counters: CounterSnapshot = field(default_factory=CounterSnapshot)
    work_counts: ReviewWorkCounts = field(default_factory=ReviewWorkCounts)


def _build_snippet_provider(official: VersionSnapshot, draft: VersionSnapshot) -> SourceTextProvider:
    source_files = dict(official.source_files)
    source_files.update(draft.source_files)
    return SourceTextProvider(source_files)


def _snippet_fn(provider: SourceTextProvider) -> Callable[[str | None, str | None, object], str | None]:
    def snippet(source_file: str | None, source_library: str | None, span: object) -> str | None:
        start = getattr(span, "start", None)
        end = getattr(span, "end", None)
        if not isinstance(start, int) or not isinstance(end, int):
            return None
        return provider.snippet(source_file, start, end, library=source_library)

    return snippet


def generate_change_review(
    cfg: ConfigDict,
    program_name: str,
    *,
    output_dir: Path,
) -> ChangeReviewResult:
    """Load both versions, diff them semantically, and write the HTML report.

    Official and draft snapshots are each parsed once and reused for the
    semantic diff, relevance analysis, and context extraction. A target without
    a draft ``.s`` source is rejected before either version is parsed. No static
    analyzers are invoked.
    """
    source_problem = review_target_source_problem(cfg, program_name)
    if source_problem is not None:
        raise ValueError(source_problem)
    with instrumentation_session() as instrumentation, measure_review_work() as work_counts:
        official = load_version_snapshot(cfg, program_name, mode="official")
        draft = load_version_snapshot(cfg, program_name, mode="draft")
        provider = _build_snippet_provider(official, draft)
        snippet_fn = _snippet_fn(provider)

        with track_stage(PipelineStage.DIFF):
            changes = compute_semantic_diff(official, draft, snippet_fn=snippet_fn)
        with track_stage(PipelineStage.RELEVANCE):
            relevance = compute_relevance(official, draft, changes)
        with track_stage(PipelineStage.REVIEW_ASSEMBLY):
            review = build_change_review(
                official,
                draft,
                changes,
                relevance,
                snippet_provider=provider,
            )
        html_path, metadata_size = write_review_artifact(review, output_dir)
        artifact_size = html_path.stat().st_size
        stats = replace(
            review.size_stats,
            artifact_size=artifact_size,
            metadata_size=metadata_size,
        )
        record_counter_stage_timings()
        measurement = instrumentation.snapshot()
        profiler = profiling_module.create_profiler()
        payload = measurement.to_payload()
        payload["work_counts"] = work_counts.to_dict()
        profiler.emit(
            operation="review",
            target_name=program_name,
            duration_ms=instrumentation.elapsed_ms,
            success=True,
            payload=payload,
        )
        return ChangeReviewResult(
            review=replace(review, size_stats=stats),
            html_path=html_path,
            stage_timings=measurement.stage_timings,
            counters=measurement.counters,
            work_counts=work_counts,
        )

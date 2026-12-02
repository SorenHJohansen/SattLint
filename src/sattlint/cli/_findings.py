"""Finding flattening, stable identifiers, filtering, and grouping for the CLI."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from ..application.findings import (
    AnalysisFinding,
    Severity,
    finding_data_key,
    finding_kind_for_label,
    finding_severity,
    known_finding_kinds,
)
from ..runs import RunRecord, SkippedRun, list_runs, load_run, scan_runs
from ..runs.finding_identity import FindingIdentity, finding_context, finding_identity_key, finding_site
from ..utils.casefolding import identifier_key
from ._output import CliError
from ._payloads import FindingGroup, FindingPayload, FindingSummary, GroupBy, RunPayload

_PROJECT_ANALYZER_TARGET = ""

_SEVERITY_ORDER: tuple[Severity, ...] = ("error", "warning", "info")


def analyzer_default_severity(analyzer_key: str) -> Severity:
    """The delivery default for an analyzer, or ``warning`` outside the catalog."""
    from ..analyzers.registry import get_default_analyzer_catalog  # noqa: PLC0415

    for metadata in get_default_analyzer_catalog().analyzers:
        if metadata.spec.key == analyzer_key:
            return metadata.delivery.severity
    return "warning"


def effective_finding_severity(finding: AnalysisFinding, analyzer_key: str) -> Severity:
    """The finding's saved severity, its kind severity, or its analyzer default.

    Runs stored before severity was recorded carry ``None``. Resolving the kind
    first keeps those historical findings consistent with a fresh run instead
    of widening them to the analyzer's broader default.
    """
    return finding.severity or finding_severity(finding.kind) or analyzer_default_severity(analyzer_key)


@dataclass(frozen=True, slots=True)
class FlatFinding:
    """One deduplicated finding with its target/analyzer context."""

    id: str
    target: str
    analyzer_key: str
    analyzer_name: str
    finding: AnalysisFinding
    severity: Severity
    module_path: tuple[str, ...]
    site: str | None
    context: str | None
    occurrence_count: int

    @property
    def module(self) -> str:
        return ".".join(self.module_path)


def _finding_id(
    *,
    target: str,
    analyzer_key: str,
    finding: AnalysisFinding,
    site: str | None,
    context: str | None,
) -> str:
    parts = (
        target,
        analyzer_key,
        finding.kind,
        finding.rule_id or "",
        ".".join(finding.module_path),
        site or "",
        context or "",
        finding.message,
        finding_data_key(finding),
    )
    # A JSON array delimits parts unambiguously, so text that contains a
    # separator character cannot shift the boundary into another field.
    encoded = json.dumps(list(parts), ensure_ascii=True, separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return f"f_{digest[:12]}"


def flat_findings(record: RunRecord) -> list[FlatFinding]:
    """Flatten a run into deterministically ordered findings.

    Repeated identical findings (same target, analyzer, kind, rule, module,
    site, context, and message) collapse into one entry with an occurrence
    count.
    """
    counts: dict[FindingIdentity, int] = {}
    representatives: dict[FindingIdentity, FlatFinding] = {}
    project_analyzers = getattr(record, "project_analyzers", ())
    targets_with_analyzers = [
        *((target.target_name, analyzer) for target in record.targets for analyzer in target.analyzers),
        *((_PROJECT_ANALYZER_TARGET, analyzer) for analyzer in project_analyzers),
    ]
    for target_name, analyzer in targets_with_analyzers:
        for finding in analyzer.findings:
            site = finding_site(finding)
            context = finding_context(finding)
            key = finding_identity_key(target=target_name, analyzer_key=analyzer.key, finding=finding)
            counts[key] = counts.get(key, 0) + 1
            if key not in representatives:
                representatives[key] = FlatFinding(
                    id=_finding_id(
                        target=target_name,
                        analyzer_key=analyzer.key,
                        finding=finding,
                        site=site,
                        context=context,
                    ),
                    target=target_name,
                    analyzer_key=analyzer.key,
                    analyzer_name=analyzer.name,
                    finding=finding,
                    severity=effective_finding_severity(finding, analyzer.key),
                    module_path=finding.module_path,
                    site=site,
                    context=context,
                    occurrence_count=0,
                )
    flattened = [replace(entry, occurrence_count=counts[key]) for key, entry in representatives.items()]
    flattened.sort(
        key=lambda item: (
            item.target.casefold(),
            item.module.casefold(),
            item.analyzer_key.casefold(),
            item.finding.kind.casefold(),
            (item.site or "").casefold(),
            (item.finding.rule_id or "").casefold(),
            item.finding.message.casefold(),
        )
    )
    return flattened


def finding_payload(finding: FlatFinding) -> FindingPayload:
    analysis = finding.finding
    return {
        "id": finding.id,
        "target": finding.target,
        "analyzer": finding.analyzer_key,
        "analyzer_name": finding.analyzer_name,
        "kind": analysis.kind,
        "severity": finding.severity,
        "rule_id": analysis.rule_id,
        "module_path": list(finding.module_path),
        "module": finding.module,
        "site": finding.site,
        "context": finding.context,
        "message": analysis.message,
        "explanation": analysis.explanation,
        "suggestion": analysis.suggestion,
        "file": analysis.file,
        "line": analysis.line,
        "column": analysis.column,
        "end_line": analysis.end_line,
        "occurrence_count": finding.occurrence_count,
        "data": dict(analysis.data),
    }


@dataclass(frozen=True, slots=True)
class FindingFilters:
    targets: tuple[str, ...] = ()
    analyzers: tuple[str, ...] = ()
    modules: tuple[str, ...] = ()
    exact_module: bool = False
    kinds: tuple[str, ...] = ()


def _normalized_filter_values(
    values: Iterable[str],
    *,
    accepted: Mapping[str, str],
    label: str,
) -> tuple[str, ...]:
    normalized: list[str] = []
    for raw in values:
        text = raw.strip()
        if not text:
            continue
        key = accepted.get(text.casefold())
        if key is None:
            kind = finding_kind_for_label(text)
            if kind is None:
                raise CliError(
                    f"Unknown {label} {text!r}. Use a documented finding label or a kind key.",
                    code="invalid_filter",
                    exit_code=2,
                    details={"filter": label, "value": text},
                )
            key = kind
        normalized.append(key.casefold())
    return tuple(normalized)


def normalize_finding_filters(
    kinds: Iterable[str],
    *,
    record_kinds: Iterable[str] = (),
) -> tuple[str, ...]:
    """Resolve documented labels and reject an unknown filter value.

    ``--kind`` accepts a kind key or its human label. A typo raises a usage
    error instead of matching nothing and exiting zero.
    """
    kind_index = {kind.casefold(): kind for kind in (*known_finding_kinds(), *record_kinds)}
    return _normalized_filter_values(kinds, accepted=kind_index, label="finding kind")


def _module_path_key(value: str) -> str:
    """The language identity key for a dotted module path.

    Every segment is a SattLine identifier. The dot separator survives the fold,
    so prefix matching still compares whole segments.
    """
    return ".".join(identifier_key(segment) for segment in value.split("."))


def _module_filter_segments(value: str) -> tuple[str, ...]:
    """Split a module filter into its identifier segments, keeping spelling."""
    normalized = value.strip().replace("/", ".").removesuffix(".*").strip(".")
    return tuple(segment for segment in normalized.split(".") if segment)


def _normalized_module_pattern(value: str) -> str:
    return ".".join(identifier_key(segment) for segment in _module_filter_segments(value))


def _matches_target_scoped_module(target: str, module: str, raw: str, *, exact: bool) -> bool:
    """Match a filter whose first segment names the finding's target.

    Analyzer module paths start at the picture root, for example
    ``BasePicture.Pump``, while a user filters by the target they configured.
    ``--module Demo`` selects every finding the target reported, and
    ``--module Demo.Pump`` selects the findings at or below ``Pump`` in that
    target. The remainder is matched against the module path with and without
    its root segment, so both the target-scoped and the raw spelling work.
    """
    segments = _module_filter_segments(raw)
    if not segments or identifier_key(segments[0]) != identifier_key(target):
        return False
    remainder = segments[1:]
    if not remainder:
        return True
    remainder_key = ".".join(identifier_key(segment) for segment in remainder)
    module_segments = module.split(".") if module else []
    candidates = (module_segments, module_segments[1:]) if len(module_segments) > 1 else (module_segments,)
    for candidate in candidates:
        path = ".".join(identifier_key(segment) for segment in candidate)
        if not path:
            continue
        if path == remainder_key:
            return True
        if not exact and path.startswith(f"{remainder_key}."):
            return True
    return False


def _matches_module(target: str, module: str, patterns: tuple[str, ...], *, exact: bool) -> bool:
    if not patterns:
        return True
    normalized = _module_path_key(module)
    for raw in patterns:
        pattern = _normalized_module_pattern(raw)
        if not pattern:
            continue
        if normalized == pattern:
            return True
        if not exact and normalized.startswith(f"{pattern}."):
            return True
        if _matches_target_scoped_module(target, module, raw, exact=exact):
            return True
    return False


def validate_module_filters(modules: Iterable[str], findings: Iterable[FlatFinding]) -> None:
    """Reject a ``--module`` prefix that matches none of the run's findings.

    ``--target`` and ``--kind`` reject a value that selects nothing, because a
    typo would otherwise print an empty report and exit zero. A module filter
    is validated against the target names and module paths the analyzed
    targets actually reported, so a misspelled target or prefix fails the same
    way.
    """
    requested = [value.strip() for value in modules if value.strip()]
    if not requested:
        return
    candidates = list(findings)
    analyzed = sorted({finding.module for finding in candidates if finding.module})
    unknown = [
        value
        for value in requested
        if not any(_matches_module(finding.target, finding.module, (value,), exact=False) for finding in candidates)
    ]
    if not unknown:
        return
    raise CliError(
        f"Unknown module prefix(es): {', '.join(unknown)}. Use a prefix of a module path the run reported.",
        code="unknown_module",
        exit_code=2,
        details={
            "requested": unknown,
            "analyzed_modules": analyzed[:20],
            "analyzed_module_count": len(analyzed),
        },
    )


def filter_findings(findings: Iterable[FlatFinding], filters: FindingFilters) -> list[FlatFinding]:
    from ..analyzers.registry import canonicalize_analyzer_keys  # noqa: PLC0415

    targets = {identifier_key(value) for value in filters.targets}
    analyzers = set(canonicalize_analyzer_keys(list(filters.analyzers)))
    kinds = {value.casefold() for value in filters.kinds}
    selected: list[FlatFinding] = []
    for finding in findings:
        if targets and identifier_key(finding.target) not in targets:
            continue
        if analyzers and finding.analyzer_key not in analyzers:
            continue
        if kinds and finding.finding.kind.casefold() not in kinds:
            continue
        if not _matches_module(finding.target, finding.module, filters.modules, exact=filters.exact_module):
            continue
        selected.append(finding)
    return selected


def group_findings(findings: Iterable[FlatFinding], group_by: GroupBy) -> list[FindingGroup]:
    if group_by == "none":
        return []

    def _group_key(item: FlatFinding) -> str:
        if group_by == "module":
            return item.module or "(unknown)"
        if group_by == "analyzer":
            return item.analyzer_key
        if group_by == "target":
            return item.target or "(project)"
        return item.finding.kind

    buckets: dict[str, list[str]] = {}
    for finding in findings:
        buckets.setdefault(_group_key(finding), []).append(finding.id)
    return [
        {"key": key, "group_by": group_by, "count": len(ids), "finding_ids": ids}
        for key, ids in sorted(buckets.items(), key=lambda item: item[0].casefold())
    ]


def _same_project_path(left: str, right: str) -> bool:
    return os.path.normcase(left) == os.path.normcase(right)


def _matching_skipped(
    skipped: tuple[SkippedRun, ...],
    selector: str,
    *,
    project_path: str | None,
    latest: bool,
) -> SkippedRun | None:
    """The newest skipped record that explains a missing selector."""
    candidates = [entry for entry in skipped if entry.run_id.startswith(selector)]
    if latest:
        if project_path:
            candidates = [
                entry
                for entry in skipped
                if entry.project_path and _same_project_path(entry.project_path, project_path)
            ]
        else:
            candidates = list(skipped)
    if not candidates:
        return None
    return max(candidates, key=lambda entry: entry.run_id)


def _skipped_run_error(skipped: SkippedRun) -> CliError:
    reason = (
        "its schema version is not supported by this build"
        if skipped.reason == "unknown_schema"
        else "the record could not be read"
    )
    detail = skipped.detail.strip() if skipped.detail else ""
    detail_text = f" {detail[:1].upper()}{detail[1:]}." if detail else ""
    return CliError(
        f"Run {skipped.run_id} cannot be read: {reason}.{detail_text} "
        "Run 'sattlint runs list' to see skipped records, 'sattlint runs prune' to remove unreadable ones, "
        "or 'sattlint runs prune --force' to delete a record from another schema version.",
        code="run_unreadable",
        exit_code=2,
        details={"run_id": skipped.run_id, "reason": skipped.reason, "detail": skipped.detail},
    )


def resolve_run(
    run_id: str | None,
    *,
    project_path: str | None = None,
    require_project_scope: bool = False,
) -> RunRecord:
    """Resolve a stored run, scoping ``latest`` to a project when one is given.

    ``require_project_scope`` refuses ``latest`` when no project scope is
    known. A machine-wide ``latest`` silently returns whichever project ran
    last, so the CLI sets this. An explicit run id is already scoped and is
    still resolved without a project.
    """
    selector = "latest" if run_id is None else run_id.strip()
    if not selector:
        raise CliError(
            "Run selector is empty. Use 'latest', a run id, or a unique run-id prefix.",
            code="run_invalid",
            exit_code=2,
        )
    latest = selector.casefold() == "latest"
    summaries = list_runs()
    if not summaries:
        skipped = _matching_skipped(scan_runs().skipped, selector, project_path=project_path, latest=latest)
        if skipped is not None:
            raise _skipped_run_error(skipped)
        raise CliError(
            "No analysis runs are available. Run 'sattlint analyze' first.",
            code="no_runs",
            exit_code=2,
        )
    if latest:
        # `latest` means the newest run for the project being inspected, not
        # the newest run on the machine.
        if project_path:
            matching = [
                summary
                for summary in summaries
                if summary.project_path and _same_project_path(summary.project_path, project_path)
            ]
            if not matching:
                skipped = _matching_skipped(scan_runs().skipped, selector, project_path=project_path, latest=True)
                if skipped is not None:
                    raise _skipped_run_error(skipped)
                raise CliError(
                    "No analysis runs are recorded for this project.",
                    code="no_runs_for_project",
                    exit_code=2,
                    details={"project": project_path},
                )
            summaries = matching
        elif require_project_scope:
            raise CliError(
                "No project file was found from the current directory upward, so 'latest' has no "
                "project scope. Pass --project PATH to choose the project, or --run ID to read a "
                "specific stored run.",
                code="run_scope_unknown",
                exit_code=2,
            )
        # The newest record can be unreadable (truncated by a crash, written by
        # an older schema). Fall back to the newest record that loads.
        for summary in summaries:
            record = load_run(summary.run_id)
            if record is not None:
                return record
        raise CliError(
            "No stored analysis run could be loaded.",
            code="run_not_found",
            exit_code=2,
            details={"available": [summary.run_id for summary in summaries[:5]]},
        )
    if any(summary.run_id == selector for summary in summaries):
        selected = selector
    else:
        matches = [summary.run_id for summary in summaries if summary.run_id.startswith(selector)]
        if len(matches) > 1:
            raise CliError(
                f"Run prefix {selector!r} is ambiguous.",
                code="run_ambiguous",
                exit_code=2,
                details={"matches": matches[:5]},
            )
        if not matches:
            skipped = _matching_skipped(scan_runs().skipped, selector, project_path=project_path, latest=False)
            if skipped is not None:
                raise _skipped_run_error(skipped)
            raise CliError(
                f"Run {selector!r} was not found.",
                code="run_not_found",
                exit_code=2,
                details={"available": [summary.run_id for summary in summaries[:5]]},
            )
        selected = matches[0]
    record = load_run(selected)
    if record is None:
        raise CliError(
            f"Run {selected!r} could not be loaded.",
            code="run_not_found",
            exit_code=2,
        )
    return record


def run_payload(record: RunRecord, *, project_path: str | None = None) -> RunPayload:
    """Serialize a run, naming the scope the query resolved when the run has none.

    Runs stored before project scoping carry no project path. Naming the scope
    the query actually used keeps the payload truthful for those runs while
    leaving the shape unchanged. A run that names its own project keeps it, so
    an explicitly selected run is never attributed to another project.
    """
    return {
        "run_id": record.run_id,
        "started_at": record.started_at,
        "finished_at": record.finished_at,
        "project_tag": record.project_tag,
        "project_path": record.project_path or project_path or "",
        "selected_analyzers": list(record.selected_analyzers),
        "cancelled": record.cancelled,
        "truncated": record.truncated,
        "truncation_note": record.truncation_note or "",
    }


def finding_summary(findings: Iterable[FlatFinding]) -> FindingSummary:
    items = list(findings)
    by_analyzer: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    by_module: dict[str, int] = {}
    by_severity: dict[str, int] = dict.fromkeys(_SEVERITY_ORDER, 0)
    for finding in items:
        by_analyzer[finding.analyzer_key] = by_analyzer.get(finding.analyzer_key, 0) + 1
        by_kind[finding.finding.kind] = by_kind.get(finding.finding.kind, 0) + 1
        module = finding.module or "(unknown)"
        by_module[module] = by_module.get(module, 0) + 1
        by_severity[finding.severity] = by_severity.get(finding.severity, 0) + 1
    return {
        "findings": len(items),
        "occurrences": sum(finding.occurrence_count for finding in items),
        "by_analyzer": dict(sorted(by_analyzer.items())),
        "by_kind": dict(sorted(by_kind.items())),
        "by_module": dict(sorted(by_module.items())),
        "by_severity": by_severity,
    }


__all__ = [
    "FindingFilters",
    "FlatFinding",
    "analyzer_default_severity",
    "effective_finding_severity",
    "filter_findings",
    "finding_payload",
    "finding_summary",
    "flat_findings",
    "group_findings",
    "resolve_run",
    "run_payload",
    "validate_module_filters",
]

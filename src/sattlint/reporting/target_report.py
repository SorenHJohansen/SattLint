"""Analysis report metadata enrichment.

Helpers that decorate an analyzer report with source-derived metadata —
target name normalization, source path selection, draft/official version
labelling, and last-changed date.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class _TargetNamedReport(Protocol):
    """A report that carries the analyzed target name as its primary label."""

    basepicture_name: str


@runtime_checkable
class _NameOnlyReport(Protocol):
    """A report that exposes only a ``name`` label."""

    name: str


def _origin_file_name(value: object) -> str | None:
    if isinstance(value, Path):
        return value.name
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None
    return None


def normalize_report_target_name[ReportT](report: ReportT, target_name: str) -> ReportT:
    """Label a report with the analyzed target name.

    Reports expose the target name either as ``basepicture_name`` or as
    ``name``. Only those labels are renamed; a report without a writable label
    is returned unchanged.
    """
    if not target_name:
        return report
    if isinstance(report, _TargetNamedReport):
        report.basepicture_name = target_name
    elif isinstance(report, _NameOnlyReport):
        report.name = target_name
    return report


def select_report_source_path[ProjectBp, Graph](
    project_bp: ProjectBp,
    graph: Graph,
    *,
    source_paths_for_current_target_fn: Callable[[ProjectBp, Graph], set[Path]],
    unit_equal_fn: Callable[[str, str], bool],
    preferred_suffixes: frozenset[str] | None = None,
) -> Path | None:
    try:
        source_paths = source_paths_for_current_target_fn(project_bp, graph)
    except AttributeError:
        return None

    if not source_paths:
        return None

    root_source_path_for_basepicture = getattr(graph, "root_source_path_for_basepicture", None)
    if callable(root_source_path_for_basepicture):
        root_source_path = root_source_path_for_basepicture(project_bp)
        if isinstance(root_source_path, Path) and root_source_path in source_paths:
            return root_source_path

    origin_file_name = _origin_file_name(getattr(project_bp, "origin_file", None))
    candidates = [path for path in source_paths if origin_file_name and unit_equal_fn(path.name, origin_file_name)]
    if not candidates:
        candidates = list(source_paths)

    def _candidate_key(path: Path) -> tuple[int, float, str]:
        suffix = path.suffix.casefold()
        matches_mode = 1 if preferred_suffixes and suffix in preferred_suffixes else 0
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = float("-inf")
        return (matches_mode, mtime, str(path))

    return max(candidates, key=_candidate_key)


def source_version_label(
    project_bp: object,
    graph: object,
    source_path: Path | None,
    *,
    draft_source_suffixes: frozenset[str],
    official_source_suffixes: frozenset[str],
) -> str | None:
    if source_path is not None:
        suffix = source_path.suffix.casefold()
    else:
        root_origin_file_for_basepicture = getattr(graph, "root_origin_file_for_basepicture", None)
        origin_file = (
            root_origin_file_for_basepicture(project_bp)
            if callable(root_origin_file_for_basepicture)
            else getattr(project_bp, "origin_file", None)
        )
        origin_file_name = _origin_file_name(origin_file)
        suffix = Path(origin_file_name).suffix.casefold() if origin_file_name else ""

    if suffix in draft_source_suffixes:
        return "draft"
    if suffix in official_source_suffixes:
        return "official"
    return None

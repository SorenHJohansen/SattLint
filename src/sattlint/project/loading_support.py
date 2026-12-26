# pyright: reportUnusedFunction=false
from __future__ import annotations

import logging
import os
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path

from lark.exceptions import VisitError

from sattlint.parser_api import (
    BasePicture,
    FileMetadata,
    ProjectLoadError,
    ProjectLoadSession,
    SourceSnapshot,
    source_snapshot,
)

from ..cache import ManifestSnapshot
from ..config.types import ConfigDict
from ..core.debug import debug_enabled
from ..core.instrumentation import record_sidecar_read
from ..core.syntax import CodeMode, deps_ext_candidates, normalize_code_mode
from ..models.project_graph import ProjectFailure, ProjectGraph
from ..models.project_graph_warnings import record_project_warning as record_project_warning
from ..utils.casefolding import identifier_key, unit_key
from .inventory import collect_inventory_files
from .support import LOAD_FAILURE_MARKER, PARSE_FAILURE_MARKER

_STAGE_ORDER = ("load_or_parse", "validate", "attach_graphics", "index")
log = logging.getLogger("SattLint")


def _format_named_timings(label: str, timings: Mapping[str, float]) -> str:
    parts = [f"{name}={duration:.4f}s" for name, duration in sorted(timings.items())]
    return f"{label}: " + ", ".join(parts)


def _format_refresh_stage_timings(stage_timings: dict[str, float]) -> str:
    labels = {
        "load_or_parse": "load_or_parse",
        "validate": "validate",
        "attach_graphics": "graphics",
        "index": "index",
    }
    parts: list[str] = []
    for stage_name in _STAGE_ORDER:
        duration = stage_timings.get(stage_name)
        if duration is None:
            continue
        parts.append(f"{labels[stage_name]}={duration:.4f}s")
    return "AST refresh stage totals: " + ", ".join(parts)


def _emit_debug_load_summary(
    cfg: ConfigDict,
    *,
    target_name: str,
    graph: ProjectGraph,
    emit_output_fn: Callable[..., None],
) -> None:
    if not debug_enabled(cfg):
        return

    emit_output_fn(
        f"DEBUG load summary for {target_name}: source_files={len(graph.view.source_files())}, "
        f"warnings={len(graph.diagnostics.warnings)}, "
        f"missing={len(graph.diagnostics.missing)}, "
        f"unavailable_libraries={len(graph.diagnostics.unavailable_libraries)}"
    )

    if graph.timings.load_stage_timings:
        emit_output_fn(_format_refresh_stage_timings(dict(graph.timings.load_stage_timings)))

    if graph.timings.graphics_load_timings:
        emit_output_fn(_format_named_timings("Graphics load phase totals", dict(graph.timings.graphics_load_timings)))


def _attach_analysis_cache_metadata(
    graph: ProjectGraph,
    *,
    cache_key: str,
    manifest_files: Iterable[Path],
    manifest_snapshot: ManifestSnapshot,
) -> None:
    graph.cache_provenance.analysis_cache_key = cache_key
    graph.cache_provenance.analysis_manifest_files = frozenset(manifest_files)
    graph.cache_provenance.analysis_manifest_snapshot = manifest_snapshot


def _workspace_dependency_suffixes(mode: CodeMode | str | None) -> tuple[str, ...]:
    """Dependency-sidecar extensions in preference order.

    Draft prefers ``.l`` and falls back to ``.z``; official uses ``.z``. The
    fallback matters because a program can exist only in one body family (an
    official ``.x``/``.z`` program inside a draft project), and skipping its
    dependency list would hide the uses it contributes.
    """
    resolved_mode = normalize_code_mode(mode) or CodeMode.OFFICIAL
    return deps_ext_candidates(resolved_mode)


def _collect_analysis_timings(cfg: ConfigDict) -> bool:
    """Always collect load timings for a saved run.

    The sinks only add a couple of ``perf_counter`` calls per loaded program,
    and a run that cannot attribute its time is hard to act on. Cache hits
    clear the report anyway, so a warm load simply records no stage timings.
    """
    return True


def _with_status_line(
    *,
    live_status_line_factory: Callable[[], AbstractContextManager[Callable[[str], None]]],
    run_fn: Callable[[Callable[[str], None]], tuple[BasePicture, ProjectGraph]],
) -> tuple[BasePicture, ProjectGraph]:
    with live_status_line_factory() as status_update_fn:
        return run_fn(status_update_fn)


def _workspace_dependency_files(
    cfg: ConfigDict,
    *,
    session: ProjectLoadSession | None,
) -> tuple[tuple[str, Path], ...]:
    """Choose one dependency sidecar per program from the parser root inventory.

    SattLint owns the policy: roots keep the loader's configured order with
    shadowed roots absent, one sidecar per program is chosen by mode suffix
    preference and then root order, and file order within one root uses the
    language name fold. The parser session inventory and source index supply
    the listing, so no SattLint ``iterdir`` pass runs.
    """
    suffixes = _workspace_dependency_suffixes(cfg.get("mode", "official"))
    files, roots = collect_inventory_files(cfg, session=session)

    def resolved_root(root: Path) -> Path:
        try:
            return root.resolve()
        except (OSError, RuntimeError):
            return root

    rank_by_root = {resolved_root(root): index for index, root in enumerate(roots)}
    chosen: dict[str, tuple[tuple[int, int], str, Path]] = {}
    files_by_root: dict[Path, list[Path]] = defaultdict(list)
    for file in files:
        files_by_root[file.root].append(file.path)
    for root in roots:
        root_rank = rank_by_root.get(resolved_root(root), 0)
        paths = sorted(files_by_root.get(root, ()), key=lambda path: identifier_key(path.name))
        for deps_path in paths:
            suffix = deps_path.suffix.casefold()
            if suffix not in suffixes:
                continue
            rank = (suffixes.index(suffix), root_rank)
            target_key = unit_key(deps_path.stem)
            current = chosen.get(target_key)
            if current is None or rank < current[0]:
                chosen[target_key] = (rank, deps_path.stem, deps_path)
    return tuple((stem, deps_path) for _rank, stem, deps_path in chosen.values())


@dataclass(frozen=True, slots=True)
class ReverseConsumerDiscovery:
    """Reverse-library consumer scan shared by loading and the cache manifest.

    ``targets`` stays in breadth-first discovery order because it is the visit
    order callers and tests observe. ``load_targets`` orders consumers with an
    earlier consumer's dependency consumer first, so converting each consumer's
    project keeps a dependency root's full validation rather than indexing it
    as a lesser dependency of another consumer. ``workspace_dependency_files``
    records every sidecar the scan read, so manifest construction does not
    scan the roots again, and ``workspace_sidecar_snapshots`` carries the
    parser sidecar cache's exact source proof for those files.
    """

    targets: tuple[tuple[str, Path | None], ...]
    load_targets: tuple[tuple[str, Path | None], ...]
    workspace_dependency_files: tuple[Path, ...]
    warnings: tuple[tuple[str, str], ...]
    workspace_sidecar_snapshots: tuple[SourceSnapshot, ...] = ()


@dataclass(frozen=True, slots=True)
class _SidecarEvidence:
    """Metadata and exact proof for one sidecar read during discovery."""

    path: Path
    metadata: FileMetadata
    snapshot: SourceSnapshot


@dataclass(frozen=True, slots=True)
class _CachedReverseDiscovery:
    discovery: ReverseConsumerDiscovery
    evidence: tuple[_SidecarEvidence, ...]
    workspace_paths: tuple[Path, ...]


type ReverseDiscoveryCacheKey = tuple[str, tuple[str, ...], str, tuple[Path, ...]]
type ReverseDiscoveryCache = dict[ReverseDiscoveryCacheKey, _CachedReverseDiscovery]

_METADATA_PROOF_IS_SOUND = os.name == "posix"


def _evidence_is_current(evidence: _SidecarEvidence) -> bool:
    try:
        status = evidence.path.stat()
    except OSError:
        return False
    if FileMetadata.from_stat(status) != evidence.metadata:
        return False
    if _METADATA_PROOF_IS_SOUND:
        return True
    current = source_snapshot(evidence.path)
    return current is not None and current.sha256 == evidence.snapshot.sha256


def _find_dependency_path(session: ProjectLoadSession, name: str) -> Path | None:
    lookup = session.lookup
    code_path = lookup.find_code(name)
    if code_path is None:
        return None
    return lookup.find_deps_beside(code_path, name)


def _read_sidecar(
    session: ProjectLoadSession,
    deps_path: Path,
) -> tuple[tuple[str, ...], _SidecarEvidence]:
    misses_before = session.sidecar_cache.misses
    declarations, snapshot = session.sidecar_cache.read_with_snapshot(deps_path)
    if session.sidecar_cache.misses > misses_before:
        record_sidecar_read()
    metadata = FileMetadata.from_stat(deps_path.stat())
    if (
        metadata.size != snapshot.size
        or metadata.mtime_ns != snapshot.mtime_ns
        or metadata.ctime_ns != snapshot.ctime_ns
    ):
        raise OSError(f"dependency sidecar changed while it was read: {deps_path}")
    evidence = _SidecarEvidence(path=deps_path, metadata=metadata, snapshot=snapshot)
    return declarations.spellings, evidence


def _reverse_discovery_cache_key(
    cfg: ConfigDict,
    *,
    selected_target: str,
    analyzed_targets: Sequence[str],
    workspace_paths: Sequence[Path],
) -> ReverseDiscoveryCacheKey:
    return (
        unit_key(selected_target),
        tuple(analyzed_targets),
        str(cfg.get("mode", "official")).strip().casefold(),
        tuple(workspace_paths),
    )


def _cached_reverse_discovery(
    cache: ReverseDiscoveryCache | None,
    key: ReverseDiscoveryCacheKey,
) -> ReverseConsumerDiscovery | None:
    if cache is None:
        return None
    cached = cache.get(key)
    if not isinstance(cached, _CachedReverseDiscovery):
        return None
    if not all(_evidence_is_current(item) for item in cached.evidence):
        return None
    return cached.discovery


def discover_reverse_library_consumers(  # noqa: PLR0915 - one discovery transaction
    cfg: ConfigDict,
    *,
    selected_target: str,
    session: ProjectLoadSession,
    require_analyzed_targets_fn: Callable[[ConfigDict], list[str]],
    cache: ReverseDiscoveryCache | None = None,
) -> ReverseConsumerDiscovery:
    """Scan the workspace once for the transitive reverse consumers of a target.

    Sidecar resolution and dependency-name reads go through the shared parser
    session's lookup and metadata-validated sidecar declaration cache. A
    session cache reuses one discovery while every sidecar it read still
    matches its recorded metadata; a changed, added, or removed sidecar is a
    miss and is read again.
    """
    selected_key = unit_key(selected_target)
    analyzed_targets = require_analyzed_targets_fn(cfg)
    workspace_entries = _workspace_dependency_files(cfg, session=session)
    workspace_paths = tuple(path for _name, path in workspace_entries)
    cache_key = _reverse_discovery_cache_key(
        cfg,
        selected_target=selected_target,
        analyzed_targets=analyzed_targets,
        workspace_paths=workspace_paths,
    )
    cached = _cached_reverse_discovery(cache, cache_key)
    if cached is not None:
        return cached
    # unit key -> (directory that holds its sidecar, configured spelling, dependencies)
    candidates: dict[str, tuple[Path, str, set[str]]] = {}
    warnings: list[tuple[str, str]] = []
    evidence_by_path: dict[Path, _SidecarEvidence] = {}
    failed_sidecars: set[Path] = set()
    cacheable = True

    def _remember(target_name: str, deps_path: Path, dependencies: Sequence[str]) -> None:
        key = unit_key(target_name)
        if key == selected_key:
            return
        entry: tuple[Path, str, set[str]] | None = candidates.get(key)
        if entry is None:
            entry = (deps_path.parent, target_name, set())
            candidates[key] = entry
        entry[2].update(unit_key(dependency) for dependency in dependencies if dependency)

    def _read_candidate_dependencies(candidate: str, deps_path: Path) -> tuple[str, ...] | None:
        """The dependency names a consumer's sidecar lists, or ``None`` when unreadable.

        A sidecar that cannot be decoded belongs to one candidate. Its
        dependency list is unknown, so that candidate is skipped instead of
        failing the target, and the warning names the file so the cause is
        visible in the run.
        """
        nonlocal cacheable
        if deps_path in failed_sidecars:
            return None
        try:
            names, evidence = _read_sidecar(session, deps_path)
        except (OSError, UnicodeError) as exc:
            cacheable = False
            failed_sidecars.add(deps_path)
            warnings.append((candidate, f"dependency sidecar {deps_path} could not be read: {exc}"))
            return None
        evidence_by_path[deps_path] = evidence
        return names

    for candidate in analyzed_targets:
        deps_path = _find_dependency_path(session, candidate)
        if deps_path is None:
            continue
        dependencies = _read_candidate_dependencies(candidate, deps_path)
        if dependencies is None:
            continue
        _remember(candidate, deps_path, dependencies)

    workspace_dependency_files: list[Path] = []
    for candidate, deps_path in workspace_entries:
        workspace_dependency_files.append(deps_path)
        dependencies = _read_candidate_dependencies(candidate, deps_path)
        if dependencies is None:
            continue
        _remember(candidate, deps_path, dependencies)

    consumers_of: dict[str, set[str]] = defaultdict(set)
    for entry_key, (_directory, _name, dependencies) in candidates.items():
        for dependency in dependencies:
            if dependency != entry_key:
                consumers_of[dependency].add(entry_key)

    # A consumer is anything that imports the selected target, directly or
    # through another unit. Transitivity matters because a module type used
    # inside a module type that a consumer imports is still a use, and that
    # imported unit only enters the graph through the consumer's own consumers.
    ordered_consumers: list[str] = []
    seen = {selected_key}
    pending_keys = [selected_key]
    while pending_keys:
        current = pending_keys.pop(0)
        for consumer in sorted(consumers_of.get(current, ())):
            if consumer in seen:
                continue
            seen.add(consumer)
            ordered_consumers.append(consumer)
            pending_keys.append(consumer)

    targets = tuple((candidates[key][1], candidates[key][0]) for key in ordered_consumers)
    dependencies_by_key = {key: candidates[key][2] for key in ordered_consumers}
    snapshots_by_path = {path: evidence.snapshot for path, evidence in evidence_by_path.items()}
    workspace_snapshots = tuple(
        snapshots_by_path[path] for path in workspace_dependency_files if path in snapshots_by_path
    )
    discovery = ReverseConsumerDiscovery(
        targets=targets,
        load_targets=tuple(_consumer_load_order(list(targets), dependencies_by_key)),
        workspace_dependency_files=tuple(workspace_dependency_files),
        warnings=tuple(warnings),
        workspace_sidecar_snapshots=workspace_snapshots,
    )
    if cache is not None and cacheable:
        cache[cache_key] = _CachedReverseDiscovery(
            discovery=discovery,
            evidence=tuple(evidence_by_path.values()),
            workspace_paths=workspace_paths,
        )
    return discovery


def _consumer_load_order(
    ordered_targets: list[tuple[str, Path | None]],
    dependencies: dict[str, set[str]],
) -> list[tuple[str, Path | None]]:
    """Put a consumer's dependency consumers first while keeping scan order as the tie-break."""
    by_key: dict[str, tuple[str, Path | None]] = {
        unit_key(name): (name, directory) for name, directory in ordered_targets
    }
    keys = [unit_key(name) for name, _directory in ordered_targets]
    remaining = set(keys)
    ordered: list[tuple[str, Path | None]] = []
    while remaining:
        progressed: set[str] = set()
        for key in keys:
            if key not in remaining:
                continue
            if dependencies.get(key, set()) & (remaining - {key}):
                continue
            ordered.append(by_key[key])
            progressed.add(key)
        if not progressed:
            ordered.extend(by_key[key] for key in keys if key in remaining)
            break
        remaining.difference_update(progressed)
    return ordered


def _include_reverse_library_consumers(
    cfg: ConfigDict,
    *,
    selected_target: str,
    root_bp: BasePicture,
    graph: ProjectGraph,
    session: ProjectLoadSession | None,
    visit_targets_fn: Callable[[list[tuple[str, Path | None]]], None],
    require_analyzed_targets_fn: Callable[[ConfigDict], list[str]],
    discovery: ReverseConsumerDiscovery | None = None,
    cache: ReverseDiscoveryCache | None = None,
) -> None:
    # A dependant that references the selected target is a real use whether the
    # target is called a program or a library. The old program/library gate
    # depended on where the file lived (``program_dir``), so a library stored
    # beside its programs had no consumers loaded and its types looked unused.
    del root_bp
    resolved = discovery
    if resolved is None:
        if session is None:
            raise RuntimeError("reverse-consumer discovery requires a parser load session")
        resolved = discover_reverse_library_consumers(
            cfg,
            selected_target=selected_target,
            session=session,
            require_analyzed_targets_fn=require_analyzed_targets_fn,
            cache=cache,
        )
    for candidate, message in resolved.warnings:
        record_project_warning(graph, candidate, message)
    # Load and convert every reverse consumer in one batched parser load so
    # their shared dependency closure is parsed once instead of once per
    # consumer; each consumer is still validated as its own root target.
    pending_targets = list(resolved.targets)
    if pending_targets:
        visit_targets_fn(pending_targets)


def project_failure(name: str, exception: Exception) -> ProjectFailure:
    """Build the typed record for a program that failed to parse or index."""
    message = f"{name}{PARSE_FAILURE_MARKER}{exception}"
    line = getattr(exception, "line", None)
    column = getattr(exception, "column", None)
    length = getattr(exception, "length", None)
    if isinstance(exception, VisitError):
        line = line if line is not None else getattr(exception.orig_exc, "line", None)
        column = column if column is not None else getattr(exception.orig_exc, "column", None)
        length = length if length is not None else getattr(exception.orig_exc, "length", None)
    return ProjectFailure(
        name=name,
        message=message,
        detail=str(exception),
        line=line,
        column=column,
        length=length,
    )


def record_project_failure(graph: ProjectGraph, name: str, exception: Exception) -> None:
    graph.diagnostics.record_failure(project_failure(name, exception))


def record_project_load_failure(graph: ProjectGraph, name: str, error: ProjectLoadError) -> None:
    """Record a target the parser could not load at all.

    The error already names the failing program, its message, and the
    dependency edge it was reached through, so the entry keeps that detail
    instead of relabelling it as a parse or transform failure. There is no
    source position to attach: the failure happened before a program AST
    existed.
    """
    message = f"{name}{LOAD_FAILURE_MARKER}{error}"
    graph.diagnostics.record_failure(ProjectFailure(name=name, message=message, detail=str(error)))

# pyright: reportPrivateUsage=false
from __future__ import annotations

import contextlib
import os
import time
from collections import defaultdict
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from stat import S_ISREG
from threading import get_ident
from typing import Any, cast

from sattlint.parser_api import (
    BasePicture,
    LoadMode,
    LoadValidation,
    ProjectLoadError,
    ProjectLookup,
    code_ext_candidates,
)

from .. import cache as cache_module
from ..config.analysis import (
    project_byte_limit,
    project_byte_limit_ceiling,
    project_byte_limit_requested,
    source_byte_limit,
    source_byte_limit_ceiling,
    source_byte_limit_requested,
)
from ..config.types import ConfigDict
from ..core.debug import debug_enabled, log_load_failure
from ..core.memory import MemoryReleaseSampler
from ..core.progress import AnalysisProgressEvent, ProgressCallback, ProgressPhase
from ..core.syntax import CodeMode, normalize_code_mode
from ..graphics.graphics_context_helpers import (
    CompanionLookup,
    resolve_distribution_companion_path,
    resolve_graphics_companion_path,
)
from ..graphics.validation import picture_display_asset_probe_paths
from ..models.project_graph import ProjectGraph, merge_project_basepicture
from ..utils.casefolding import unit_key
from ..utils.root_order import ordered_roots
from .loader_config import build_parser_binding, validate_loader_config
from .loading_support import (
    ReverseConsumerDiscovery,
    _attach_analysis_cache_metadata,
    _collect_analysis_timings,
    _emit_debug_load_summary,
    _include_reverse_library_consumers,
    _iter_workspace_reverse_library_consumer_dependency_files,
    _with_status_line,
    discover_reverse_library_consumers,
    log,
    record_project_load_failure,
)
from .parser_adapter import (
    CircularDependencyError,
    ParserProjectBinding,
    convert_project_into_graph,
    find_dependency_path,
    load_parser_project,
    load_parser_project_batch,
    load_parser_projects,
    read_dependency_names,
)
from .support import LoadFailureDetail, configured_icf_files, describe_load_failure, get_analyzed_targets

LoadedProject = tuple[str, BasePicture, ProjectGraph]


def _source_suffixes(cfg: ConfigDict) -> tuple[str, ...]:
    """The code extensions the parser will try for the configured mode.

    The preflight must count exactly the files the parser can read. A hardcoded
    set drifts when the parser adds an extension or narrows one by mode.
    """
    mode = str(cfg.get("mode", "official")).strip().casefold()
    load_mode = LoadMode.DRAFT if mode == "draft" else LoadMode.OFFICIAL
    return tuple(extension.lower() for extension in code_ext_candidates(load_mode))


@dataclass(frozen=True, slots=True)
class _OversizedSourceFile:
    """One source file above the per-file limit."""

    path: Path
    size: int
    unit_key: str


@dataclass(frozen=True, slots=True)
class _SourceSizeSnapshot:
    """Sizes of the source files under one root set."""

    file_count: int
    total_bytes: int
    oversized_files: tuple[_OversizedSourceFile, ...]


def _configured_source_roots(cfg: ConfigDict) -> tuple[Path, ...]:
    """Configured source roots in the loader's search order, without shadowed roots."""
    other_dirs = cfg.get("other_lib_dirs") or ()
    raw_roots: list[object] = [cfg.get("program_dir"), *other_dirs, cfg.get("ABB_lib_dir")]
    roots = [Path(text).expanduser() for raw_root in raw_roots if (text := str(raw_root or "").strip())]
    return ordered_roots(roots)


def _iter_source_files(root: Path, suffixes: tuple[str, ...]) -> Iterator[tuple[Path, int]]:
    """Stat every regular source file directly under ``root`` without reading it.

    The parser indexes one directory level per root, so a nested file can never
    be a target. Scanning one level keeps the preflight and the parser in
    agreement.
    """
    wanted = frozenset(suffixes)
    try:
        entries = sorted(root.iterdir(), key=lambda entry: entry.name)
    except OSError:
        # The parser reports an unreadable root with its own load failure; the
        # size preflight only needs the files it can see.
        return
    for path in entries:
        if path.suffix.lower() not in wanted:
            continue
        try:
            file_stat = path.stat()
        except OSError:
            # The parser reports an unreadable file with its own read error.
            continue
        if not S_ISREG(file_stat.st_mode):
            continue
        yield path, file_stat.st_size


@lru_cache(maxsize=16)
def _source_size_snapshot(
    roots: tuple[Path, ...],
    suffixes: tuple[str, ...],
    source_limit: int,
    project_limit: int,
) -> _SourceSizeSnapshot:
    """One stat pass over the configured roots, cached for the load session.

    The root tuple, the accepted suffixes, and both limits form the cache key,
    so a configuration change rescans. The snapshot never opens a file: it only
    records sizes.
    """
    del project_limit  # Part of the cache key, not of the scan itself.
    file_count = 0
    total_bytes = 0
    oversized_files: list[_OversizedSourceFile] = []
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for path, size in _iter_source_files(root, suffixes):
            marker = os.path.normcase(os.path.realpath(path))
            if marker in seen:
                continue
            seen.add(marker)
            file_count += 1
            total_bytes += size
            if size > source_limit:
                oversized_files.append(_OversizedSourceFile(path=path, size=size, unit_key=unit_key(path.stem)))
    return _SourceSizeSnapshot(
        file_count=file_count,
        total_bytes=total_bytes,
        oversized_files=tuple(oversized_files),
    )


def _limit_clause(key: str, *, requested: int, effective: int, ceiling: int) -> str:
    """Name the limit the run uses, and both values when a ceiling lowered it."""
    if requested > effective:
        return (
            f"[analysis].{key} of {effective} bytes (the configuration asks for {requested} bytes, "
            f"above the user-config [analysis].{key}_ceiling of {ceiling} bytes)"
        )
    return f"[analysis].{key} of {effective} bytes"


def _enforce_input_limits(
    cfg: ConfigDict,
    *,
    target_name: str,
    target_names: Sequence[str],
) -> None:
    """Refuse a load before the parser reads any source byte.

    The stat pass covers every configured root, not only the selected target.
    An oversized file that belongs to another configured target fails only
    that target, so one bad program does not erase the rest of the run. An
    oversized file that belongs to no configured target could be a dependency,
    so it fails every target. ``load_project`` calls this before the cache
    lookup and before the parser binding is built.
    """
    roots = _configured_source_roots(cfg)
    if not roots:
        return
    source_limit = source_byte_limit(cfg)
    project_limit = project_byte_limit(cfg)
    snapshot = _source_size_snapshot(roots, _source_suffixes(cfg), source_limit, project_limit)
    target_keys = {unit_key(name) for name in target_names}
    selected_key = unit_key(target_name)
    for oversized in snapshot.oversized_files:
        if oversized.unit_key != selected_key and oversized.unit_key in target_keys:
            continue
        clause = _limit_clause(
            "source_byte_limit",
            requested=source_byte_limit_requested(cfg),
            effective=source_limit,
            ceiling=source_byte_limit_ceiling(cfg),
        )
        raise ValueError(
            f"Source file {oversized.path} is {oversized.size} bytes, above {clause}. "
            "Raise the limit or exclude the file."
        )
    if snapshot.total_bytes > project_limit:
        clause = _limit_clause(
            "project_byte_limit",
            requested=project_byte_limit_requested(cfg),
            effective=project_limit,
            ceiling=project_byte_limit_ceiling(cfg),
        )
        raise ValueError(
            f"Project source total is {snapshot.total_bytes} bytes across {snapshot.file_count} files, above "
            f"{clause}. Raise the limit or exclude source files."
        )


def _reset_source_size_snapshot() -> None:
    """Start a load session with fresh file sizes.

    The snapshot is shared by every target of one run, but an interactive
    session can run several times, and a file added between runs must be seen.
    """
    _source_size_snapshot.cache_clear()


@dataclass(frozen=True, slots=True)
class _LoadSession:
    """Parser state one project-load session shares across its targets.

    ``lookup`` owns the parser's lazily built per-root ``SourceIndex``. Every
    target of a run resolves the same configured roots, so rebuilding the index
    per target repeats directory scans the first target already paid for.
    Exactly one index is created per (roots, mode, debug) session, and the
    context manager removes the session when the run ends, so an interactive
    session that edits the workspace never reads a stale index.

    ``targets`` and ``skip_keys`` carry the targets whose analysis reports the
    caller proved current. The skip set only applies to a load whose target
    list matches ``targets`` exactly, so an unrelated project with the same
    roots cannot inherit it.
    """

    thread_id: int
    roots: tuple[Path, ...]
    mode: str
    debug: bool
    lookup: ProjectLookup
    targets: tuple[str, ...] | None = None
    skip_keys: frozenset[str] = frozenset()

    @property
    def discovery_key(self) -> tuple[tuple[Path, ...], str, bool]:
        return (self.roots, self.mode, self.debug)


_LOAD_SESSIONS: list[_LoadSession] = []


def _session_binding_for(cfg: ConfigDict) -> ParserProjectBinding | None:
    """The discovery-only binding for ``cfg``, or ``None`` when it is not loadable.

    A configuration that cannot build a binding fails its target loads on its
    own; starting a session for it would move that error out of the per-target
    failure report.
    """
    try:
        return build_parser_binding(cfg)
    except (TypeError, ValueError):
        return None


def _session_discovery_key(binding: ParserProjectBinding) -> tuple[tuple[Path, ...], str, bool]:
    return (binding.roots, binding.parser_mode().value, binding.debug_fn is not None)


def _active_session_lookup(binding: object) -> ProjectLookup | None:
    """The index of an active session that resolves exactly these roots, if any."""
    if not isinstance(binding, ParserProjectBinding):
        # A test double may stand in for the binding; it has no discovery state
        # to share, and must keep loading exactly as it did before.
        return None
    key = _session_discovery_key(binding)
    for session in reversed(tuple(_LOAD_SESSIONS)):
        if session.thread_id != get_ident():
            continue
        if session.discovery_key == key:
            return session.lookup
    return None


def _skip_keys_for(cfg: ConfigDict, targets: Sequence[str]) -> frozenset[str]:
    """Targets an enclosing session already produced for this configuration."""
    binding = _session_binding_for(cfg)
    if binding is None:
        return frozenset()
    discovery_key = _session_discovery_key(binding)
    target_names = tuple(targets)
    for session in reversed(tuple(_LOAD_SESSIONS)):
        if session.thread_id != get_ident():
            continue
        if session.discovery_key == discovery_key and session.targets == target_names:
            return session.skip_keys
    return frozenset()


@contextmanager
def parser_discovery_session(
    cfg: ConfigDict,
    *,
    targets: Sequence[str] | None = None,
    skip_targets: Sequence[str] = (),
) -> Generator[None]:
    """Share one parser discovery index across every target loaded in this block.

    Nested sessions that resolve the same roots reuse the enclosing index
    instead of scanning the workspace again. ``skip_targets`` names targets
    whose analyzer reports the caller already proved current: the loader leaves
    them to the caller rather than loading and converting their graphs.
    """
    session = _new_load_session(cfg, targets=targets, skip_targets=skip_targets)
    if session is None:
        yield
        return
    _LOAD_SESSIONS.append(session)
    try:
        yield
    finally:
        _discard_load_session(session)


def _discard_load_session(session: _LoadSession) -> None:
    """Remove this exact frame, never a structurally equal one from an outer block."""
    for index in range(len(_LOAD_SESSIONS) - 1, -1, -1):
        if _LOAD_SESSIONS[index] is session:
            del _LOAD_SESSIONS[index]
            return


def _new_load_session(
    cfg: ConfigDict,
    *,
    targets: Sequence[str] | None,
    skip_targets: Sequence[str],
) -> _LoadSession | None:
    binding = _session_binding_for(cfg)
    if binding is None:
        return None
    lookup = _active_session_lookup(binding)
    if lookup is None:
        lookup = binding.new_lookup()
    return _LoadSession(
        thread_id=get_ident(),
        roots=binding.roots,
        mode=binding.parser_mode().value,
        debug=binding.debug_fn is not None,
        lookup=lookup,
        targets=None if targets is None else tuple(targets),
        skip_keys=frozenset(unit_key(name) for name in skip_targets),
    )


def validate_target_inputs(
    cfg: ConfigDict,
    *,
    target_name: str,
    target_names: Sequence[str],
) -> None:
    """Refuse a load that would breach the configured input limits.

    A caller that wants to skip a load must run the same preflight, so it never
    hides a target the loader would have refused.
    """
    _enforce_input_limits(cfg, target_name=target_name, target_names=target_names)


def target_is_library_by_name(cfg: ConfigDict, target_name: str) -> bool | None:
    """Classify a target as a library without loading its project graph.

    The parser resolves the target's body through the same ordered roots the
    loader uses, and the loader classifies a target by where that body lives.
    ``None`` means discovery could not answer, which sends the caller back to
    the full load instead of guessing.
    """
    binding = _session_binding_for(cfg)
    if binding is None:
        return None
    lookup = _active_session_lookup(binding)
    if lookup is None:
        return None
    try:
        code_path = lookup.find_code(target_name)
    except (OSError, ProjectLoadError, RuntimeError, ValueError):
        return None
    if code_path is None:
        return None
    return target_is_library_for_code_path(cfg, code_path)


def iter_loaded_projects(
    cfg: ConfigDict,
    *,
    refresh_ast: bool,
    require_analyzed_targets_fn: Callable[[ConfigDict], list[str]],
    load_project_fn: Callable[..., tuple[BasePicture, ProjectGraph]],
    emit_output_fn: Callable[..., None],
    failure_sink: Callable[[str, LoadFailureDetail], None] | None = None,
    progress_fn: ProgressCallback | None = None,
) -> Iterator[LoadedProject]:
    _reset_source_size_snapshot()
    target_names = require_analyzed_targets_fn(cfg)
    # A caller that already proved some targets current published them in its
    # enclosing session; those targets must not be loaded or converted here.
    skip_keys = _skip_keys_for(cfg, target_names)
    target_total = len(target_names)
    # One sampler per run: the footprint a release should return to belongs to
    # this run, not to whatever an earlier run in the same process left behind.
    memory_sampler = MemoryReleaseSampler()
    with parser_discovery_session(cfg, targets=target_names):
        for target_index, target_name in enumerate(target_names, start=1):
            if unit_key(target_name) in skip_keys:
                continue
            if progress_fn is not None:
                progress_fn(
                    AnalysisProgressEvent(
                        phase=ProgressPhase.LOADING,
                        target_total=target_total,
                        target_index=target_index,
                        target_name=target_name,
                    )
                )
            try:
                project_bp, graph = load_project_fn(
                    cfg,
                    target_name=target_name,
                    refresh_ast=refresh_ast,
                    collect_stage_timings=_collect_analysis_timings(cfg),
                )
            except (OSError, RuntimeError, ValueError, ProjectLoadError) as exc:
                detail = describe_load_failure(target_name, exc)
                log_load_failure(
                    f"Failed to load analysis target {target_name!r}",
                    exc=exc,
                    logger=log,
                    debug=debug_enabled(cfg),
                )
                if failure_sink is not None:
                    failure_sink(target_name, detail)
                emit_output_fn(f"\n=== Target: {target_name} ===")
                emit_output_fn("? Failed to load target:")
                emit_output_fn(detail.message)
                if progress_fn is not None:
                    # A failed target still finishes: the status bar must move past
                    # it instead of counting it as outstanding work forever.
                    progress_fn(
                        AnalysisProgressEvent(
                            phase=ProgressPhase.TARGET_COMPLETE,
                            target_total=target_total,
                            target_index=target_index,
                            target_name=target_name,
                        )
                    )
                continue
            _emit_debug_load_summary(cfg, target_name=target_name, graph=graph, emit_output_fn=emit_output_fn)
            yield target_name, project_bp, graph
            # The consumer drops its references before asking for the next target.
            # Clear this frame too, so loading the next target does not keep the
            # previous graph alive alongside it. The sampler decides whether the
            # allocator also needs a release; doing that per target cost more
            # time than the memory it returned.
            del project_bp, graph
            memory_sampler.release_if_grown()


def source_paths_for_current_target(
    project_bp: BasePicture,
    graph: ProjectGraph,
    *,
    unit_equal_fn: Callable[[str, str], bool],
    unit_key_fn: Callable[[str], str],
) -> set[Path]:
    source_files: set[Path] = graph.source_files
    root_source_path = graph.root_source_path_for_basepicture(project_bp)
    if isinstance(root_source_path, Path):
        return {root_source_path}

    origin_file = getattr(project_bp, "origin_file", None)
    if origin_file:
        matches = {path for path in source_files if unit_equal_fn(path.name, origin_file)}
        # Several libraries can hold a file with that name; a single match
        # identifies the target, a crowd does not, so fall through instead.
        if len(matches) == 1:
            return matches

    target_name = unit_key_fn(graph.program_name_for(project_bp))
    return {path for path in source_files if unit_key_fn(path.stem) == target_name}


def target_is_library(
    cfg: ConfigDict,
    project_bp: BasePicture,
    graph: ProjectGraph,
    *,
    source_paths_for_current_target_fn: Callable[[BasePicture, ProjectGraph], set[Path]],
    is_within_directory_fn: Callable[[Path, Path], bool],
) -> bool:
    program_dir = cfg.get("program_dir")
    if not program_dir:
        return False

    source_paths = source_paths_for_current_target_fn(project_bp, graph)
    if not source_paths:
        return False

    program_path = Path(program_dir)
    return all(not is_within_directory_fn(path, program_path) for path in source_paths)


def target_is_library_for_code_path(cfg: ConfigDict, code_path: Path) -> bool:
    """The same classification as :func:`target_is_library` for a resolved body.

    A loaded target has exactly one source path, and its classification is
    whether that body sits outside the configured program directory. A caller
    that resolved the body through the parser's discovery can classify the
    target without building the graph that would record the path.
    """
    program_dir = cfg.get("program_dir")
    if not program_dir:
        return False
    return not is_within_directory(code_path, Path(program_dir))


def _configured_search_roots(cfg: ConfigDict) -> set[Path]:
    """Directories whose entry list decides which sources the loader can find."""
    roots: set[Path] = set()
    for key in ("program_dir", "ABB_lib_dir"):
        raw = str(cfg.get(key, "") or "").strip()
        if raw:
            roots.add(Path(raw).expanduser())
    other_dirs = cfg.get("other_lib_dirs")
    for raw_dir in other_dirs or ():
        text = str(raw_dir).strip()
        if text:
            roots.add(Path(text).expanduser())
    return roots


def _nearest_existing_directory(path: Path) -> Path | None:
    """The closest directory at or above *path* that currently exists.

    A missing path cannot be snapshotted, because a manifest entry needs a
    stat result and a digest. Recording the closest existing directory keeps
    the manifest valid and still notices the path appearing: creating the
    first missing folder changes that directory's entry names.
    """
    for candidate in (path, *path.parents):
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return None


def _graphics_asset_manifest_paths(graph: ProjectGraph) -> set[Path]:
    """The workspace locations a PictureDisplay asset check probed.

    A missing asset leaves a warning on the graph, so the manifest must notice
    that file appearing or disappearing. An existing probe is recorded as a
    file; a missing one is recorded through its closest existing directory,
    whose digest covers the names it holds. The validator probes the directory
    that holds the program's companion, which is the program body's own
    directory.
    """
    probed: set[Path] = set()
    for name, attachments in graph.graphics_attachments.items():
        if not attachments.picture_display_records:
            continue
        origin = graph.root_origins.get(unit_key(name))
        source_path = origin.source_path if origin is not None else None
        if source_path is None:
            continue
        for record in attachments.picture_display_records:
            for row in record.path_rows:
                if row.kind != "literal":
                    continue
                for candidate in picture_display_asset_probe_paths(source_path, row.raw_text):
                    if candidate.exists():
                        probed.add(candidate)
                        continue
                    existing = _nearest_existing_directory(candidate.parent)
                    if existing is not None:
                        probed.add(existing)
    return probed


def cache_manifest_files(
    cfg: ConfigDict,
    graph: ProjectGraph,
    *,
    find_dependency_path_fn: Callable[[str], Path | None],
    resolve_graphics_companion_path_fn: Callable[..., Path | None] | None = None,
    resolve_distribution_companion_path_fn: Callable[..., Path | None] | None = None,
    include_icf_inputs: bool = True,
    workspace_dependency_files: Sequence[Path] | None = None,
) -> set[Path]:
    manifest_files: set[Path] = set(graph.source_files)
    # One resolved mode for both companion families: an absent mode takes the
    # configured default instead of a different default per resolver.
    mode = normalize_code_mode(cfg.get("mode")) or CodeMode.OFFICIAL
    parser_mode = LoadMode(mode.value)
    companion_lookup = CompanionLookup()

    for source_path in tuple(manifest_files):
        companion_path = (
            resolve_graphics_companion_path(source_path, mode=mode, lookup=companion_lookup)
            if resolve_graphics_companion_path_fn is None
            else resolve_graphics_companion_path_fn(source_path, mode=mode)
        )
        if companion_path is not None and companion_path != source_path:
            manifest_files.add(companion_path)

        # A distribution companion is a second artifact beside the same body.
        # Editing it changes what the parser sees, so it belongs in the
        # manifest even though SattLint never analyzes its contents.
        distribution_path = (
            resolve_distribution_companion_path(source_path, mode=parser_mode, lookup=companion_lookup)
            if resolve_distribution_companion_path_fn is None
            else resolve_distribution_companion_path_fn(source_path, mode=parser_mode)
        )
        if distribution_path is not None:
            manifest_files.add(distribution_path)

    for target_name in graph.ast_by_name:
        # The parser resolves a sidecar beside the selected body, so the lookup
        # needs no requester directory.
        deps_path = find_dependency_path_fn(target_name)
        if deps_path is not None:
            manifest_files.add(deps_path)

    # Reverse-library discovery reads every sidecar under the configured roots,
    # not only the ones the loaded programs own. A unit that imports the target
    # can appear that way without changing the loaded source list or the
    # target's own sidecar, so the sidecars the scan reads also key the entry.
    if workspace_dependency_files is None:
        manifest_files.update(
            deps_path for _candidate, deps_path in _iter_workspace_reverse_library_consumer_dependency_files(cfg)
        )
    else:
        manifest_files.update(workspace_dependency_files)

    # A PictureDisplay asset warning depends on files the scan probes beside the
    # program. Recording what was probed makes that warning go stale when an
    # asset is added or removed.
    manifest_files.update(_graphics_asset_manifest_paths(graph))

    # The search roots are a snapshot too: a newly added consumer file changes
    # neither the loaded source list nor a dependency sidecar, but it does
    # change the directory entry. Record the roots so a library report goes
    # stale when a new program starts using it.
    # A configured root that does not exist has no entry to snapshot. Its
    # existence is part of the cache key, so creating it later still
    # invalidates the entry instead of leaving the cache unusable.
    manifest_files.update(root for root in _configured_search_roots(cfg) if root.is_dir())

    # ICF inputs participate in analysis-input tracking so ICF analysis
    # results go stale when configured ICF files change. The directory itself
    # is part of the manifest too: the file list is a snapshot, so a newly
    # added ICF file would otherwise change neither the key nor the manifest.
    if not include_icf_inputs:
        return manifest_files
    icf_dir, icf_files = configured_icf_files(cfg)
    manifest_files.update(icf_files)
    if icf_dir is not None and icf_dir.is_dir():
        # The directory entry is part of the manifest, so a newly added ICF
        # file invalidates the entry. A missing directory is tracked by the
        # cache key's root-state fingerprint instead.
        manifest_files.add(icf_dir)

    return manifest_files


def _load_parser_graph(
    binding: ParserProjectBinding,
    target_name: str,
    *,
    lib_names: dict[str, str],
    validate: LoadValidation = LoadValidation.INVOKED,
    index_program_view: bool = True,
    extra_roots: Sequence[str] = (),
    reverse_consumers: Sequence[str] = (),
) -> ProjectGraph:
    graph = ProjectGraph()
    if reverse_consumers:
        batch = load_parser_project_batch(binding, target_name, reverse_consumers, validate=validate)
        if batch.target_project is None:
            raise batch.target_error or ProjectLoadError(target_name, "target was not loaded")
        convert_project_into_graph(
            batch.target_project,
            graph,
            binding=binding,
            root_name=target_name,
            lib_names=lib_names,
            index_program_view=index_program_view,
        )
        # A target that failed its root validation leaves no root in the graph;
        # the caller reports that target failure and no consumer may be added.
        if graph.program_for(target_name) is None:
            return graph
        for consumer_name, result in batch.consumer_results:
            if result.project is None:
                record_project_load_failure(
                    graph,
                    consumer_name,
                    result.error or ProjectLoadError(consumer_name, "target was not loaded"),
                )
                continue
            convert_project_into_graph(
                result.project,
                graph,
                binding=binding,
                root_name=consumer_name,
                lib_names=lib_names,
                index_program_view=index_program_view,
            )
        return graph
    project = load_parser_project(binding, [target_name, *extra_roots], validate=validate)
    convert_project_into_graph(
        project,
        graph,
        binding=binding,
        root_name=target_name,
        lib_names=lib_names,
        extra_roots=extra_roots,
        index_program_view=index_program_view,
    )
    return graph


def _visit_targets_into_graph(
    binding: ParserProjectBinding,
    graph: ProjectGraph,
    targets: list[tuple[str, Path | None]],
    *,
    lib_names: dict[str, str],
) -> None:
    if not targets:
        return
    failures = getattr(graph.diagnostics, "failures", {})
    pending = [
        (name, requester_dir)
        for name, requester_dir in targets
        if graph.program_for(name) is None and unit_key(name) not in failures
    ]
    if not pending:
        return
    targets = pending
    names = [name for name, _ in targets]
    # One batched parser load for every reverse-library consumer: the union
    # closure is parsed once instead of once per consumer, so shared dependency
    # programs (typically the selected library's own closure) are not re-parsed.
    try:
        project = load_parser_project(binding, names)
    except (ProjectLoadError, CircularDependencyError):
        # The parser returns a complete closure or raises, so one broken
        # consumer fails the batch. Its shared pass keeps every consumer that
        # succeeds without re-parsing the union once per healthy consumer, and
        # each failure is recorded against its own consumer.
        results = load_parser_projects(binding, names)
        for name in names:
            result = results.get(name)
            if result is None:
                record_project_load_failure(graph, name, ProjectLoadError(name, "target was not loaded"))
                continue
            if result.project is None:
                # A cycle is a load failure of the consumer; the adapter already
                # keeps SattLint's wording for it.
                record_project_load_failure(
                    graph,
                    name,
                    result.error or ProjectLoadError(name, "target was not loaded"),
                )
                continue
            convert_project_into_graph(
                result.project,
                graph,
                binding=binding,
                root_name=name,
                lib_names=lib_names,
            )
        return
    convert_project_into_graph(
        project,
        graph,
        binding=binding,
        root_name=names[0],
        lib_names=lib_names,
        extra_roots=tuple(names[1:]),
    )


def load_project(  # noqa: PLR0915
    cfg: ConfigDict,
    target_name: str | None = None,
    *,
    refresh_ast: bool = False,
    refresh_mode: str = "full",
    collect_stage_timings: bool = False,
    require_analyzed_targets_fn: Callable[[ConfigDict], list[str]],
    cache_key_for_target_fn: Callable[[ConfigDict, str], str],
    target_load_error_factory: Callable[..., Exception] | None,
    get_cache_dir_fn: Callable[[], Path | None],
    ast_cache_cls: type[Any],
    status_update_fn: Callable[[str], None] | None = None,
) -> tuple[BasePicture, ProjectGraph]:
    validate_loader_config(cfg)
    targets = require_analyzed_targets_fn(cfg)
    selected_target = target_name or targets[0]
    _enforce_input_limits(cfg, target_name=selected_target, target_names=targets)
    ast_only = str(refresh_mode).strip().lower() == "ast-only"
    cache_dir = get_cache_dir_fn()
    cache = None if cache_dir is None else cache_module.build_ast_cache(cache_dir, ast_cache_cls)

    def build_project_view(root_bp: BasePicture, graph: ProjectGraph) -> BasePicture:
        if ast_only:
            return root_bp
        project_bp = merge_project_basepicture(root_bp, graph)
        root_origin = graph.root_origin_for_basepicture(project_bp)
        if root_origin is not None:
            origin_file = root_origin.origin_file
            origin_lib = root_origin.library_name
            if origin_file and origin_file != getattr(project_bp, "origin_file", None):
                project_bp = replace(project_bp, origin_file=origin_file, origin_lib=origin_lib)
        return project_bp

    key = cache_key_for_target_fn(cfg, selected_target)
    # ``refresh_ast`` rebuilds this target's parsed project graph instead of
    # trusting the cached one. Only this layer is bypassed: the parser's
    # per-file caches are verified against the source bytes, so re-parsing them
    # would be pure waste. The analysis report cache has its own switch.
    if not refresh_ast and cache is not None:
        cached = cache.load_validated(key)
        payload_map = cast(Mapping[str, object], cached) if isinstance(cached, Mapping) else None
        cached_project = payload_map.get("project") if payload_map is not None else None
        cached_project_tuple = cast(tuple[object, ...], cached_project) if isinstance(cached_project, tuple) else None
        if cached_project_tuple is not None and len(cached_project_tuple) == 2:
            root_bp, graph = cast(tuple[BasePicture, ProjectGraph], cached_project_tuple)
            # The cached entry carries the timings of the load that produced it;
            # reporting them as this run's stages would be a fabricated number.
            # Test doubles may use slotted stubs without some of these diagnostic
            # fields, so each one is guarded on its own.
            with contextlib.suppress(AttributeError):
                graph.cache_provenance.loaded_from_cache = True
            with contextlib.suppress(AttributeError):
                graph.timings.load_stage_timings = {}
            with contextlib.suppress(AttributeError):
                graph.timings.load_stage_timings_by_program = {}
            with contextlib.suppress(AttributeError):
                graph.timings.graphics_load_timings = {}
            with contextlib.suppress(AttributeError):
                graph.timings.graphics_load_timings_by_program = {}
            _attach_analysis_cache_metadata(
                graph,
                cache_key=key,
                manifest_files=cache.manifest_paths(key),
            )
            return build_project_view(root_bp, graph), graph

    stage_timings: dict[str, float] = {}
    stage_timings_by_program: dict[str, dict[str, float]] = defaultdict(dict)
    graphics_timings: dict[str, float] = {}
    graphics_timings_by_program: dict[str, dict[str, float]] = defaultdict(dict)

    def record_stage_timing(owner_name: str, stage_name: str, duration: float) -> None:
        stage_timings[stage_name] = stage_timings.get(stage_name, 0.0) + duration
        owner_timings = stage_timings_by_program.setdefault(owner_name, {})
        owner_timings[stage_name] = owner_timings.get(stage_name, 0.0) + duration

    def record_graphics_timing(owner_name: str, phase_name: str, duration: float) -> None:
        graphics_timings[phase_name] = graphics_timings.get(phase_name, 0.0) + duration
        owner_timings = graphics_timings_by_program.setdefault(owner_name, {})
        owner_timings[phase_name] = owner_timings.get(phase_name, 0.0) + duration

    binding = build_parser_binding(
        cfg,
        status_update_fn=status_update_fn,
        stage_timing_sink=record_stage_timing if collect_stage_timings else None,
        graphics_timing_sink=record_graphics_timing if collect_stage_timings else None,
        # Always on. The parser verifies every entry against the source bytes it
        # was parsed from, so a hit is never stale and skipping it can only cost
        # a re-parse. A graph rebuild below still reuses these per-file parses.
        parser_cache_dir=cache_dir,
    )
    # Every target of a run resolves the same roots, so reuse the discovery
    # index the session built for the first one instead of rescanning them.
    # Only the index is shared: the per-load program memo and indexed-name set
    # stay local, because they describe this target's graph alone.
    session_lookup = _active_session_lookup(binding)
    if session_lookup is not None:
        binding = replace(binding, _lookup=session_lookup)
    lib_names: dict[str, str] = {}
    # Captured before the discovery scan and parser read any source file. The
    # AST save refuses to bless this graph when a manifest file was touched
    # since then, because that parse may have read the older bytes.
    parse_started_ns = time.time_ns()
    reverse_discovery: ReverseConsumerDiscovery | None = None
    reverse_consumers: tuple[str, ...] = ()
    if not ast_only:
        reverse_discovery = discover_reverse_library_consumers(
            cfg,
            selected_target=selected_target,
            find_dependency_path_fn=lambda name: find_dependency_path(binding, name),
            read_dependency_names_fn=lambda deps_path: (
                list(read_dependency_names(deps_path)) if deps_path is not None else []
            ),
            require_analyzed_targets_fn=require_analyzed_targets_fn,
        )
        reverse_consumers = tuple(name for name, _directory in reverse_discovery.load_targets)
    if reverse_consumers:
        graph = _load_parser_graph(
            binding,
            selected_target,
            lib_names=lib_names,
            validate=LoadValidation.NONE if ast_only else LoadValidation.INVOKED,
            index_program_view=not ast_only,
            reverse_consumers=reverse_consumers,
        )
    else:
        graph = _load_parser_graph(
            binding,
            selected_target,
            lib_names=lib_names,
            validate=LoadValidation.NONE if ast_only else LoadValidation.INVOKED,
            index_program_view=not ast_only,
        )
    root_bp = graph.program_for(selected_target)
    deps_path = find_dependency_path(binding, selected_target)
    direct_dependencies = list(read_dependency_names(deps_path)) if deps_path is not None else []

    if not root_bp:
        if target_load_error_factory is None:
            raise RuntimeError(f"Target {selected_target!r} was not parsed.")
        error_kwargs: dict[str, object] = {
            "resolved": list(graph.ast_by_name.keys()),
            "missing": graph.diagnostics.missing,
            "warnings": graph.diagnostics.warnings,
            "direct_dependencies": direct_dependencies,
            "failures": graph.diagnostics.failures,
        }
        raise target_load_error_factory(selected_target, **error_kwargs)

    if collect_stage_timings:
        graph.timings.record(
            stages=stage_timings,
            stages_by_program=stage_timings_by_program,
            graphics=graphics_timings,
            graphics_by_program=graphics_timings_by_program,
        )

    if ast_only:
        return root_bp, graph

    _include_reverse_library_consumers(
        cfg,
        selected_target=selected_target,
        root_bp=root_bp,
        graph=graph,
        find_dependency_path_fn=lambda name: find_dependency_path(binding, name),
        read_dependency_names_fn=lambda deps_path: (
            list(read_dependency_names(deps_path)) if deps_path is not None else []
        ),
        visit_targets_fn=lambda targets: _visit_targets_into_graph(binding, graph, targets, lib_names=lib_names),
        require_analyzed_targets_fn=require_analyzed_targets_fn,
        discovery=reverse_discovery,
    )

    project_bp = build_project_view(root_bp, graph)
    manifest_files = cache_manifest_files(
        cfg,
        graph,
        find_dependency_path_fn=lambda name: find_dependency_path(binding, name),
        workspace_dependency_files=(
            reverse_discovery.workspace_dependency_files if reverse_discovery is not None else None
        ),
    )
    if graph.diagnostics.unavailable_libraries or getattr(graph.diagnostics, "failures", None):
        # A dependency that is absent now can appear as a file later, and the
        # manifest cannot see a file that does not exist yet. Persisting this
        # graph would replay the unresolved or failed result after the cause is
        # fixed, so load again next run instead. The graph carries no
        # report-cache metadata either, so a caller cannot key a report cache
        # against it.
        return project_bp, graph
    _attach_analysis_cache_metadata(
        graph,
        cache_key=key,
        manifest_files=manifest_files,
    )
    if cache is not None:
        try:
            cache.save(
                key,
                project=(root_bp, graph),
                files=manifest_files,
                reject_if_modified_since=parse_started_ns,
            )
        except OSError as exc:
            log.debug("AST cache write failed for %s: %s", selected_target, exc)
    return project_bp, graph


def load_project_with_live_status(
    cfg: ConfigDict,
    target_name: str | None = None,
    *,
    refresh_ast: bool = False,
    refresh_mode: str,
    collect_stage_timings: bool,
    require_analyzed_targets_fn: Callable[[ConfigDict], list[str]],
    cache_key_for_target_fn: Callable[[ConfigDict, str], str],
    target_load_error_factory: Callable[..., Exception] | None,
    get_cache_dir_fn: Callable[[], Path | None],
    ast_cache_cls: type[Any],
    live_status_line_factory: Callable[[], AbstractContextManager[Callable[[str], None]]],
) -> tuple[BasePicture, ProjectGraph]:
    return _with_status_line(
        live_status_line_factory=live_status_line_factory,
        run_fn=lambda status_update_fn: load_project(
            cfg,
            target_name=target_name,
            refresh_ast=refresh_ast,
            refresh_mode=refresh_mode,
            collect_stage_timings=collect_stage_timings,
            require_analyzed_targets_fn=require_analyzed_targets_fn,
            cache_key_for_target_fn=cache_key_for_target_fn,
            target_load_error_factory=target_load_error_factory,
            get_cache_dir_fn=get_cache_dir_fn,
            ast_cache_cls=ast_cache_cls,
            status_update_fn=status_update_fn,
        ),
    )


def load_program_ast(
    cfg: ConfigDict,
    program_name: str,
    *,
    status_update_fn: Callable[[str], None] | None = None,
) -> tuple[BasePicture, ProjectGraph]:
    # Change Review and ICF use this seam, not iter_loaded_projects. Enforce the
    # same source and project limits here so a reviewed or referenced file
    # cannot bypass the preflight.
    _reset_source_size_snapshot()
    # The configured targets decide which oversized files belong to another
    # target and therefore only fail that target, matching the loader rule.
    _enforce_input_limits(cfg, target_name=program_name, target_names=get_analyzed_targets(cfg))
    # The parser's per-file cache verifies every entry against the source bytes,
    # so a program the ICF per-run pass loads again is parsed at most once.
    binding = build_parser_binding(
        cfg,
        status_update_fn=status_update_fn,
        parser_cache_dir=cache_module.get_cache_dir_or_none(),
    )

    lib_names: dict[str, str] = {}
    graph = _load_parser_graph(
        binding,
        program_name,
        lib_names=lib_names,
        validate=LoadValidation.NONE,
    )
    root_bp = graph.program_for(program_name)
    if not root_bp:
        raise RuntimeError(f"Program '{program_name}' not parsed. Resolved: {list(graph.ast_by_name.keys())}")

    return root_bp, graph


def load_program_ast_with_live_status(
    cfg: ConfigDict,
    program_name: str,
    *,
    live_status_line_factory: Callable[[], AbstractContextManager[Callable[[str], None]]],
) -> tuple[BasePicture, ProjectGraph]:
    return _with_status_line(
        live_status_line_factory=live_status_line_factory,
        run_fn=lambda status_update_fn: load_program_ast(
            cfg,
            program_name,
            status_update_fn=status_update_fn,
        ),
    )


def _program_batch_cache_target(program_names: Sequence[str]) -> str:
    """A stable synthetic cache identity for a set of referenced programs.

    Real program names are identifiers, so the separator makes a collision with
    a project target impossible while still hashing the exact set that was
    parsed.
    """
    normalized = sorted(unit_key(name) for name in program_names)
    return "icf-program-batch::" + "|".join(normalized)


def load_program_asts(
    cfg: ConfigDict,
    program_names: Sequence[str],
    *,
    status_update_fn: Callable[[str], None] | None = None,
) -> tuple[dict[str, BasePicture], ProjectGraph]:
    """Load several referenced programs in one parser pass, reusing the AST cache.

    ICF files reference programs that are often not analysis targets. Loading
    them one at a time parsed their shared dependency closure once per program.
    A single parser call parses that closure once, and the batch result is
    cached against the exact program set so later runs skip the parse entirely.
    """
    names = list(dict.fromkeys(name for name in program_names if name))
    if not names:
        return {}, ProjectGraph()

    _reset_source_size_snapshot()
    # Check each name so an oversized file that belongs to any program in the
    # batch is fatal, not only the first program's files.
    for name in names:
        _enforce_input_limits(cfg, target_name=name, target_names=tuple(names))

    cache_dir = cache_module.get_cache_dir_or_none()
    cache = None if cache_dir is None else cache_module.build_ast_cache(cache_dir, cache_module.ASTCache)
    key = cache_module.compute_cache_key(cfg, analysis_target=_program_batch_cache_target(names))
    if cache is not None:
        cached = cache.load_validated(key)
        payload_map = cast(Mapping[str, object], cached) if isinstance(cached, Mapping) else None
        cached_project = payload_map.get("project") if payload_map is not None else None
        cached_project_tuple = cast(tuple[object, ...], cached_project) if isinstance(cached_project, tuple) else None
        if cached_project_tuple is not None and len(cached_project_tuple) == 2:
            cached_asts, cached_graph = cast(tuple[dict[str, BasePicture], ProjectGraph], cached_project_tuple)
            with contextlib.suppress(AttributeError):
                cached_graph.cache_provenance.loaded_from_cache = True
            with contextlib.suppress(AttributeError):
                cached_graph.timings.load_stage_timings = {}
            with contextlib.suppress(AttributeError):
                cached_graph.timings.load_stage_timings_by_program = {}
            with contextlib.suppress(AttributeError):
                cached_graph.timings.graphics_load_timings = {}
            with contextlib.suppress(AttributeError):
                cached_graph.timings.graphics_load_timings_by_program = {}
            _attach_analysis_cache_metadata(
                cached_graph,
                cache_key=key,
                manifest_files=cache.manifest_paths(key),
            )
            return dict(cached_asts), cached_graph

    binding = build_parser_binding(
        cfg,
        status_update_fn=status_update_fn,
        parser_cache_dir=cache_dir,
    )
    lib_names: dict[str, str] = {}
    # Same pre-parse guard as a target load: the batch result is only saved
    # when no manifest file was touched while the parser was reading.
    parse_started_ns = time.time_ns()
    graph = _load_parser_graph(
        binding,
        names[0],
        lib_names=lib_names,
        validate=LoadValidation.NONE,
        extra_roots=tuple(names[1:]),
    )

    asts: dict[str, BasePicture] = {}
    missing: list[str] = []
    for name in names:
        program_bp = graph.program_for(name)
        if program_bp is None:
            missing.append(name)
            continue
        asts[name] = program_bp
    if missing:
        raise RuntimeError(f"Program(s) {', '.join(repr(name) for name in missing)} were not parsed.")

    manifest_files = cache_manifest_files(
        cfg,
        graph,
        find_dependency_path_fn=lambda name: find_dependency_path(binding, name),
        include_icf_inputs=False,
    )
    if graph.diagnostics.unavailable_libraries or getattr(graph.diagnostics, "failures", None):
        # An incomplete batch must not be replayed after the missing dependency
        # appears; the caller still gets this load.

        return asts, graph
    _attach_analysis_cache_metadata(graph, cache_key=key, manifest_files=manifest_files)
    if cache is not None:
        try:
            cache.save(
                key,
                project=(asts, graph),
                files=manifest_files,
                reject_if_modified_since=parse_started_ns,
            )
        except OSError as exc:
            log.debug("AST cache write failed for the program batch: %s", exc)
    return asts, graph


def ensure_ast_cache(
    cfg: ConfigDict,
    *,
    get_analyzed_targets_fn: Callable[[ConfigDict], list[str]],
    cache_key_for_target_fn: Callable[[ConfigDict, str], str],
    load_project_fn: Callable[..., tuple[BasePicture, ProjectGraph]],
    ast_cache_cls: type[Any],
    get_cache_dir_fn: Callable[[], Path | None],
    emit_output_fn: Callable[..., None],
) -> bool:
    _reset_source_size_snapshot()
    targets = get_analyzed_targets_fn(cfg)
    if not targets:
        return True

    cache_dir = get_cache_dir_fn()
    cache = None if cache_dir is None else cache_module.build_ast_cache(cache_dir, ast_cache_cls)
    if cache is None:
        emit_output_fn("AST cache is unavailable; skipping the cache refresh.")
        return True
    ok = True
    total_targets = len(targets)
    emit_output_fn(f"Refreshing AST caches for {total_targets} target(s)...")
    # One discovery index for the whole refresh, exactly like an analysis run.
    with parser_discovery_session(cfg, targets=targets):
        for index, target_name in enumerate(targets, start=1):
            emit_output_fn(f"\nChecking AST cache for {target_name}... ({index}/{total_targets})")
            key = cache_key_for_target_fn(cfg, target_name)
            has_payload = cache.has_payload(key)
            has_manifest = cache.has_manifest(key)
            if has_payload:
                # Presence is not currentness: a warm-up reports the entry only
                # after the manifest still matches the bytes on disk.
                is_valid = cache.has_current_entry(key)
                if is_valid:
                    emit_output_fn("✔ AST cache OK")
                    continue

                if has_manifest:
                    emit_output_fn("AST cache stale; rebuilding (this may take a while)...")
                else:
                    emit_output_fn("AST cache missing file manifest; rebuilding (this may take a while)...")
            else:
                emit_output_fn("AST cache missing; building (this may take a while)...")

            try:
                load_project_fn(
                    cfg,
                    target_name=target_name,
                    refresh_ast=True,
                    status_update_fn=emit_output_fn,
                )
                emit_output_fn("✔ AST cache updated")
            except (OSError, RuntimeError, ValueError, ProjectLoadError) as exc:
                log_load_failure(
                    f"Failed to rebuild AST cache for {target_name!r}",
                    exc=exc,
                    logger=log,
                    debug=debug_enabled(cfg),
                )
                emit_output_fn(f"❌ Failed to build AST cache for {target_name}: {exc}")
                ok = False

    return ok


def is_within_directory(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except ValueError:
        return False

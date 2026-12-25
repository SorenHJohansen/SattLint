"""Load one project version (official or draft) as resolved review facts.

Both versions of the configured project are loaded through
``project.loading.load_program_ast``. Each version is parsed once through the
parser project; the resolved definitions, calls, and per-module ``CodeModel``
are derived from that parser index and reused by the semantic diff, impact
analysis, and context extraction. No analyzers run and no diagnostics are
collected.

A bounded process-local cache reuses a version's facts only while its recorded
source manifest stats still match. The cache is partitioned by mode, validation
policy, target, parser version, and source manifest, so review facts never cross
modes or validation policies. A draft whose resolved artifact tree is identical
to the official tree reuses that tree's projection without loading it twice.
"""

from __future__ import annotations

import gc
import threading
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from sattlint.parser_api import (
    PARSER_VERSION,
    LoadValidation,
    ProjectLoadError,
    ProjectLoadSession,
    ResolvedCall,
)

from .. import cache as cache_module
from ..config.types import ConfigDict
from ..core.instrumentation import track_stage
from ..core.syntax import CodeMode, code_ext, normalize_code_mode
from ..models.measurements import PipelineStage
from ..models.project_graph import ProjectGraph
from ..project import loading as project_loading
from ..project.inventory import configured_source_roots
from ..project.loader_config import build_parser_binding
from ..utils.casefolding import identifier_key, unit_key
from . import review_work
from ._code_model import CodeModel, build_code_model
from ._project_view import ProjectVersionView, ReviewDefinition
from .source import SourceKey, source_key

type _DefinitionKey = tuple[str, ...]

#: Review facts are small next to the parser AST, but a long-lived process can
#: still review several targets and versions. The cache keeps only a bounded
#: number of entries and validates manifest stats before every reuse.
_REVIEW_CACHE_LIMIT = 8
_REVIEW_CACHE: OrderedDict[ReviewCacheKey, _ReviewCacheEntry] = OrderedDict()
_REVIEW_CACHE_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class ReviewCacheKey:
    """Identity of one cached review version snapshot."""

    mode: str
    validation: str
    target: str
    parser_version: str
    project: str
    manifest_digest: str


@dataclass(frozen=True, slots=True)
class _ReviewCacheEntry:
    key: ReviewCacheKey
    snapshot: VersionSnapshot
    manifest: cache_module.ManifestSnapshot


def _module_fingerprints_factory() -> dict[tuple[str, ...], bytes]:
    return {}


def _definitions_by_key_factory() -> dict[_DefinitionKey, ReviewDefinition]:
    return {}


@dataclass(frozen=True)
class VersionSnapshot:
    """One parsed project version with its resolved review facts and code model."""

    label: str
    definitions: tuple[ReviewDefinition, ...]
    code_model: CodeModel
    entry_file: Path
    workspace_root: Path
    source_files: dict[SourceKey, Path]
    total_source_size: int
    calls: tuple[ResolvedCall, ...] = ()
    program_name: str = ""
    module_fingerprints: dict[tuple[str, ...], bytes] = field(default_factory=_module_fingerprints_factory)
    definitions_by_key: dict[_DefinitionKey, ReviewDefinition] = field(
        default_factory=_definitions_by_key_factory, compare=False, repr=False
    )
    manifest_snapshot: cache_module.ManifestSnapshot | None = field(default=None, compare=False, repr=False)


def version_definitions_by_key(version: VersionSnapshot) -> Mapping[_DefinitionKey, ReviewDefinition]:
    """The folded definition index for *version*, built once when not attached."""
    if version.definitions_by_key:
        return version.definitions_by_key
    return {
        tuple(identifier_key(segment) for segment in definition.canonical_path.split(".")): definition
        for definition in version.definitions
    }


def clear_review_cache() -> None:
    """Drop every cached review snapshot (used by tests and cache controls)."""
    with _REVIEW_CACHE_LOCK:
        _REVIEW_CACHE.clear()


def _project_roots_key(cfg: ConfigDict) -> str:
    entries: list[str] = []
    for path in configured_source_roots(cfg):
        exists = path.exists()
        is_directory = path.is_dir()
        entries.append(f"{path}\0{int(exists)}\0{int(is_directory)}")
    return "\0\0".join(entries)


def _cache_base_key(
    cfg: ConfigDict,
    mode: str,
    validation: str,
    program_name: str,
) -> tuple[str, str, str, str, str]:
    return (mode, validation, unit_key(program_name), PARSER_VERSION, _project_roots_key(cfg))


def _review_cache_key(
    cfg: ConfigDict,
    mode: str,
    validation: str,
    program_name: str,
    manifest_digest: str,
) -> ReviewCacheKey:
    base = _cache_base_key(cfg, mode, validation, program_name)
    return ReviewCacheKey(
        mode=base[0],
        validation=base[1],
        target=base[2],
        parser_version=base[3],
        project=base[4],
        manifest_digest=manifest_digest,
    )


def _lookup_cached_snapshot(
    cfg: ConfigDict,
    *,
    mode: str,
    validation: str,
    program_name: str,
) -> VersionSnapshot | None:
    base = _cache_base_key(cfg, mode, validation, program_name)
    stale: list[ReviewCacheKey] = []
    found: VersionSnapshot | None = None
    with _REVIEW_CACHE_LOCK:
        for key, entry in list(_REVIEW_CACHE.items()):
            if (key.mode, key.validation, key.target, key.parser_version, key.project) != base:
                continue
            if not cache_module.manifest_snapshot_matches_sources(entry.manifest):
                stale.append(key)
                continue
            _REVIEW_CACHE.move_to_end(key)
            found = entry.snapshot
            break
        for key in stale:
            _REVIEW_CACHE.pop(key, None)
    return found


def _store_cached_snapshot(
    cfg: ConfigDict,
    *,
    mode: str,
    validation: str,
    program_name: str,
    snapshot: VersionSnapshot,
    manifest: cache_module.ManifestSnapshot,
) -> None:
    digest = cache_module.manifest_digest(manifest.manifest)
    key = _review_cache_key(cfg, mode, validation, program_name, digest)
    entry = _ReviewCacheEntry(key=key, snapshot=snapshot, manifest=manifest)
    with _REVIEW_CACHE_LOCK:
        _REVIEW_CACHE[key] = entry
        _REVIEW_CACHE.move_to_end(key)
        while len(_REVIEW_CACHE) > _REVIEW_CACHE_LIMIT:
            _REVIEW_CACHE.popitem(last=False)


def _existing_roots(cfg: ConfigDict) -> tuple[Path, ...]:
    return tuple(root for root in configured_source_roots(cfg) if root.is_dir())


def _manifest_for_graph(
    cfg: ConfigDict,
    graph: ProjectGraph,
) -> cache_module.ManifestSnapshot | None:
    files: set[Path] = set(graph.view.source_files())
    source_snapshots = graph.project.source_snapshots
    files.update(source_snapshots)
    files.update(_existing_roots(cfg))
    return cache_module.capture_manifest_snapshot(files, source_proofs=source_snapshots)


def _planned_manifest_files(
    cfg: ConfigDict,
    program_name: str,
) -> set[Path] | None:
    """Discover the draft artifact files without parsing any body."""
    try:
        binding = build_parser_binding(cfg)
    except (TypeError, ValueError):
        return None
    cache_dir = cache_module.get_cache_dir_or_none()
    try:
        session = ProjectLoadSession(
            binding.roots,
            binding.parser_mode(),
            strict=True,
            cache_dir=cache_dir,
        )
    except (OSError, ProjectLoadError, ValueError):
        return None
    try:
        plan = session.plan_project((program_name,))
    except (OSError, ProjectLoadError, ValueError):
        return None
    finally:
        session.close()
    files: set[Path] = set(_existing_roots(cfg))
    for artifact in plan.artifacts:
        files.add(artifact.code_path)
        if artifact.deps_path is not None:
            files.add(artifact.deps_path)
    return files


def _identical_tree_snapshot(
    cfg: ConfigDict,
    program_name: str,
    *,
    mode: str,
    official: VersionSnapshot,
) -> VersionSnapshot | None:
    """Reuse an official projection when draft resolves the same source tree."""
    manifest = official.manifest_snapshot
    if manifest is None or not cache_module.manifest_snapshot_matches_sources(manifest):
        return None
    candidate_files = _planned_manifest_files(cfg, program_name)
    if candidate_files is None or {str(path) for path in candidate_files} != set(manifest.manifest):
        return None
    return replace(official, label=mode, manifest_snapshot=manifest)


def _resolve_entry_path(
    cfg: ConfigDict,
    graph: ProjectGraph,
    program_name: str,
    mode: CodeMode,
) -> Path:
    source_path = graph.view.source_path_for_name(program_name)
    if source_path is not None:
        return source_path
    program_dir = Path(str(cfg["program_dir"]))
    return program_dir / f"{program_name}{code_ext(mode)}"


def _build_version_snapshot(
    cfg: ConfigDict,
    program_name: str,
    *,
    normalized_mode: CodeMode,
    official: VersionSnapshot | None,
) -> VersionSnapshot:
    version_cfg = cfg.copy()
    version_cfg["mode"] = normalized_mode.value
    validation = LoadValidation.NONE.value
    review_work.record_review_cache_miss()
    if official is not None:
        reused = _identical_tree_snapshot(
            version_cfg,
            program_name,
            mode=normalized_mode.value,
            official=official,
        )
        if reused is not None and reused.manifest_snapshot is not None:
            review_work.record_identical_version_reuse()
            _store_cached_snapshot(
                cfg,
                mode=normalized_mode.value,
                validation=validation,
                program_name=program_name,
                snapshot=reused,
                manifest=reused.manifest_snapshot,
            )
            return reused

    with track_stage(PipelineStage.LOAD):
        _root_bp, graph = project_loading.load_program_ast(version_cfg, program_name)
    review_work.record_review_load()
    project = graph.project
    if not project.programs():
        raise RuntimeError(f"Change Review load did not retain a parser project for {program_name!r}.")
    entry_path = _resolve_entry_path(version_cfg, graph, program_name, normalized_mode)
    workspace_root = Path(str(version_cfg["program_dir"]))

    with track_stage(PipelineStage.SNAPSHOT_QUERY_BUILD):
        view = ProjectVersionView.from_project(
            project,
            root_name=program_name,
            entry_file=entry_path,
            workspace_root=workspace_root,
            include_dependency_modules=False,
        )
    with track_stage(PipelineStage.CODE_MODEL):
        code_model = build_code_model(view, include_dependency_modules=False)
    definitions = view.definitions
    definitions_by_key = view.definitions_by_key
    calls = view.calls
    program_name_value = view.root_name

    source_files: dict[SourceKey, Path] = {}
    total_size = 0
    with track_stage(PipelineStage.SNAPSHOT_QUERY_BUILD):
        source_file_libraries = graph.view.source_file_libraries()
        for path in graph.view.source_files():
            library = source_file_libraries.get(path)
            source_files[source_key(path.name, library)] = path
            try:
                total_size += path.stat().st_size
            except OSError:
                continue
    manifest = _manifest_for_graph(cfg, graph)
    del project, view, graph

    snapshot = VersionSnapshot(
        label=normalized_mode.value,
        definitions=definitions,
        code_model=code_model,
        entry_file=entry_path,
        workspace_root=workspace_root,
        source_files=source_files,
        total_source_size=total_size,
        calls=calls,
        program_name=program_name_value,
        definitions_by_key=definitions_by_key,
        manifest_snapshot=manifest,
    )
    gc.collect()
    if manifest is not None:
        _store_cached_snapshot(
            cfg,
            mode=normalized_mode.value,
            validation=validation,
            program_name=program_name,
            snapshot=snapshot,
            manifest=manifest,
        )
    return snapshot


def load_version_snapshot(
    cfg: ConfigDict,
    program_name: str,
    *,
    mode: str,
    reuse_official: VersionSnapshot | None = None,
) -> VersionSnapshot:
    """Load one project version and derive its resolved review facts."""
    normalized_mode = normalize_code_mode(mode)
    if normalized_mode is None:
        raise ValueError(f"Unsupported change-review mode: {mode!r}")
    validation = LoadValidation.NONE.value
    cached = _lookup_cached_snapshot(
        cfg,
        mode=normalized_mode.value,
        validation=validation,
        program_name=program_name,
    )
    if cached is not None:
        review_work.record_review_cache_hit()
        return cached
    version_cfg = cfg.copy()
    version_cfg["mode"] = normalized_mode.value
    return _build_version_snapshot(
        version_cfg,
        program_name,
        normalized_mode=normalized_mode,
        official=reuse_official,
    )


__all__ = [
    "ReviewCacheKey",
    "VersionSnapshot",
    "clear_review_cache",
    "load_version_snapshot",
    "version_definitions_by_key",
]

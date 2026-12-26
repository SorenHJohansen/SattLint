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
modes or validation policies. Every reviewed target must resolve to a draft
``.s`` source; Change Review rejects a target that would compare two ``.x``
versions.
"""

from __future__ import annotations

import gc
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from sattlint.parser_api import (
    PARSER_VERSION,
    LoadValidation,
    ProjectLoadError,
    ProjectLoadSession,
    ProjectPlan,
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
from ._declaration_revisions import DeclarationRevisionIndex
from ._project_view import ProjectVersionView, ReviewDefinition
from .source import SourceKey, source_key

type _DefinitionKey = tuple[str, ...]

#: Review facts are small next to the parser AST, but a long-lived process can
#: still review several targets and versions. The cache keeps only a bounded
#: number of entries and validates manifest stats before every reuse.
_REVIEW_CACHE_LIMIT = 8
_REVIEW_CACHE: OrderedDict[ReviewCacheKey, _ReviewCacheEntry] = OrderedDict()
_REVIEW_CACHE_LOCK = threading.Lock()
_PREFLIGHT_CACHE_LIMIT = 16
_PREFLIGHT_CACHE: OrderedDict[tuple[str, str, str], _PreflightCacheEntry] = OrderedDict()
_PREFLIGHT_CACHE_LOCK = threading.Lock()

type _PreflightCacheKey = tuple[str, str, str]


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


@dataclass(frozen=True, slots=True)
class _PreflightCacheEntry:
    key: _PreflightCacheKey
    source_detail: str | None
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
    declaration_revisions: DeclarationRevisionIndex = field(
        default_factory=DeclarationRevisionIndex, compare=False, repr=False
    )


def version_definitions_by_key(version: VersionSnapshot) -> Mapping[_DefinitionKey, ReviewDefinition]:
    """The folded definition index for *version*, built once when not attached."""
    if version.definitions_by_key:
        return version.definitions_by_key
    return {
        tuple(identifier_key(segment) for segment in definition.canonical_path.split(".")): definition
        for definition in version.definitions
    }


def clear_review_cache() -> None:
    """Drop every cached review snapshot and source preflight (used by tests and cache controls)."""
    with _REVIEW_CACHE_LOCK:
        _REVIEW_CACHE.clear()
    with _PREFLIGHT_CACHE_LOCK:
        _PREFLIGHT_CACHE.clear()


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


def _review_source_problem(program_name: str, detail: str) -> str:
    return f"Change Review requires a draft .s source for target {program_name!r}; {detail}."


def _preflight_cache_key(cfg: ConfigDict, program_name: str) -> _PreflightCacheKey:
    return (unit_key(program_name), PARSER_VERSION, _project_roots_key(cfg))


def _lookup_preflight_cache(cfg: ConfigDict, program_name: str) -> _PreflightCacheEntry | None:
    key = _preflight_cache_key(cfg, program_name)
    with _PREFLIGHT_CACHE_LOCK:
        entry = _PREFLIGHT_CACHE.get(key)
        if entry is None:
            return None
        if not cache_module.manifest_snapshot_matches_sources(entry.manifest):
            _PREFLIGHT_CACHE.pop(key, None)
            return None
        _PREFLIGHT_CACHE.move_to_end(key)
        return entry


def _store_preflight_cache(
    cfg: ConfigDict,
    program_name: str,
    *,
    source_detail: str | None,
    manifest: cache_module.ManifestSnapshot,
) -> None:
    key = _preflight_cache_key(cfg, program_name)
    entry = _PreflightCacheEntry(key=key, source_detail=source_detail, manifest=manifest)
    with _PREFLIGHT_CACHE_LOCK:
        _PREFLIGHT_CACHE[key] = entry
        _PREFLIGHT_CACHE.move_to_end(key)
        while len(_PREFLIGHT_CACHE) > _PREFLIGHT_CACHE_LIMIT:
            _PREFLIGHT_CACHE.popitem(last=False)


def _capture_preflight_root_snapshot(roots: Sequence[Path]) -> cache_module.ManifestSnapshot | None:
    return cache_module.capture_manifest_snapshot(root for root in roots if root.is_dir())


def _preflight_manifest_files(plan: ProjectPlan) -> tuple[Path, ...]:
    files: set[Path] = {root for root in plan.roots if root.is_dir()}
    for artifact in plan.artifacts:
        files.add(artifact.code_path)
        for companion in (artifact.deps_path, artifact.graphics_path, artifact.distribution_path):
            if companion is not None:
                files.add(companion)
    return tuple(sorted(files))


def review_target_source_problem(cfg: ConfigDict, program_name: str) -> str | None:
    """Return why *program_name* cannot be reviewed, or ``None`` when it has a draft ``.s`` source."""
    draft_cfg = cfg.copy()
    draft_cfg["mode"] = CodeMode.DRAFT.value
    try:
        binding = build_parser_binding(draft_cfg)
    except (OSError, ProjectLoadError, TypeError, ValueError) as exc:
        return _review_source_problem(program_name, f"could not resolve draft source ({exc})")
    key = _preflight_cache_key(draft_cfg, program_name)
    cached = _lookup_preflight_cache(draft_cfg, program_name)
    if cached is not None:
        return None if cached.source_detail is None else _review_source_problem(program_name, cached.source_detail)
    pre_plan_roots = _capture_preflight_root_snapshot(binding.roots)
    try:
        cache_dir = cache_module.get_cache_dir_or_none()
        session = ProjectLoadSession(
            binding.roots,
            binding.parser_mode(),
            strict=True,
            cache_dir=cache_dir,
        )
        try:
            plan = session.plan_project((program_name,))
        finally:
            session.close()
    except (OSError, ProjectLoadError, TypeError, ValueError) as exc:
        return _review_source_problem(program_name, f"could not resolve draft source ({exc})")
    artifact = plan.artifact(next(iter(plan.targets.values())))
    if artifact.code_path.suffix.lower() == code_ext(CodeMode.DRAFT):
        source_detail = None
    else:
        source_detail = f"resolved {artifact.code_path.name}"
    manifest = cache_module.capture_manifest_snapshot(_preflight_manifest_files(plan))
    if (
        manifest is not None
        and pre_plan_roots is not None
        and _preflight_cache_key(draft_cfg, program_name) == key
        and cache_module.manifest_snapshot_matches_sources(pre_plan_roots)
    ):
        _store_preflight_cache(draft_cfg, program_name, source_detail=source_detail, manifest=manifest)
    if source_detail is None:
        return None
    return _review_source_problem(program_name, source_detail)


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
) -> VersionSnapshot:
    version_cfg = cfg.copy()
    version_cfg["mode"] = normalized_mode.value
    validation = LoadValidation.NONE.value
    review_work.record_review_cache_miss()
    with track_stage(PipelineStage.LOAD):
        _root_bp, graph = project_loading.load_program_ast(version_cfg, program_name)
    review_work.record_review_load()
    project = graph.project
    if not project.programs():
        raise RuntimeError(f"Change Review load did not retain a parser project for {program_name!r}.")
    entry_path = _resolve_entry_path(version_cfg, graph, program_name, normalized_mode)
    if normalized_mode is CodeMode.DRAFT and entry_path.suffix.lower() != code_ext(CodeMode.DRAFT):
        raise ValueError(_review_source_problem(program_name, f"resolved {entry_path.name}"))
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
    declaration_revisions = view.declaration_revisions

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
        declaration_revisions=declaration_revisions,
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
    )


__all__ = [
    "ReviewCacheKey",
    "VersionSnapshot",
    "clear_review_cache",
    "load_version_snapshot",
    "review_target_source_problem",
    "version_definitions_by_key",
]

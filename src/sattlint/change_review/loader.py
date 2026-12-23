"""Load one project version (official or draft) as resolved review facts.

Both versions of the configured project are loaded through
``project.loading.load_program_ast``. Each version is parsed once through the
parser project; the resolved definitions, calls, module snapshots, and
per-module ``CodeModel`` are derived from that parser index and reused by the
semantic diff, impact analysis, and context extraction. No analyzers run and
no diagnostics are collected.
"""

from __future__ import annotations

import gc
from dataclasses import dataclass, field
from pathlib import Path

from sattlint.parser_api import ResolvedCall, module_snapshots

from ..config.types import ConfigDict
from ..core.instrumentation import track_stage
from ..core.syntax import CodeMode, code_ext, normalize_code_mode
from ..models.measurements import PipelineStage
from ..models.project_graph import ProjectGraph
from ..project import loading as project_loading
from ..utils.casefolding import identifier_key
from ._code_model import CodeModel, build_code_model
from ._project_view import ProjectVersionView, ReviewDefinition
from .source import SourceKey, source_key


def _module_fingerprints_factory() -> dict[tuple[str, ...], bytes]:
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

    version_cfg = cfg.copy()
    version_cfg["mode"] = normalized_mode.value
    with track_stage(PipelineStage.LOAD):
        _root_bp, graph = project_loading.load_program_ast(version_cfg, program_name)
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
        fingerprints = {
            tuple(identifier_key(segment) for segment in snapshot.path): snapshot.fingerprint
            for snapshot in module_snapshots(view.root_picture)
        }
    with track_stage(PipelineStage.CODE_MODEL):
        code_model = build_code_model(view, include_dependency_modules=False)
    definitions = view.definitions
    calls = view.calls
    program_name_value = view.root_name
    del project, view
    gc.collect()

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

    return VersionSnapshot(
        label=normalized_mode.value,
        definitions=definitions,
        code_model=code_model,
        entry_file=entry_path,
        workspace_root=workspace_root,
        source_files=source_files,
        total_source_size=total_size,
        calls=calls,
        program_name=program_name_value,
        module_fingerprints=fingerprints,
    )

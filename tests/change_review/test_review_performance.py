# pyright: reportPrivateUsage=false
"""Work-count, cache-isolation, parity, and memory-bound tests for Change Review."""

from __future__ import annotations

import gc
import json
import os
import weakref
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.change_review import ChangeReviewResult, compute_semantic_diff, generate_change_review, review_work
from sattlint.change_review import loader as loader_module
from sattlint.change_review import review as review_module
from sattlint.change_review import structure as structure_module
from sattlint.change_review._code_model import BlockModel, CodeModel, ModuleModel, StatementModel
from sattlint.change_review.loader import (
    VersionSnapshot,
    clear_review_cache,
    load_version_snapshot,
)
from sattlint.change_review.source import SourceTextProvider, source_key
from sattlint.config.types import ConfigDict
from sattlint.core.instrumentation import StageTimer, instrumentation_session
from sattlint.models.measurements import PipelineStage
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    BasePicture,
    LoadMode,
    LoadValidation,
    ProjectPlan,
    SattLineProject,
    SourceSpan,
)
from sattlint.utils.casefolding import identifier_key, unit_key
from tests.helpers.change_review_support import (
    DRAFT_PROGRAM,
    FUNCTION_BLOCK_DRAFT,
    FUNCTION_BLOCK_OFFICIAL,
    OFFICIAL_PROGRAM,
    build_cfg,
    write_project,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clear_review_cache() -> Iterator[None]:
    clear_review_cache()
    yield
    clear_review_cache()


def _stable_review_document(result: ChangeReviewResult) -> str:
    from sattlint.change_review.serialization.json_serializer import review_to_dict  # noqa: PLC0415

    document = review_to_dict(result.review)
    metadata = document["metadata"]
    document["metadata"] = {
        "project": metadata["project"],
        "official_revision": metadata["official_revision"],
        "draft_revision": metadata["draft_revision"],
        "generated_at": "",
    }
    return json.dumps(document, sort_keys=True)


def test_work_counters_ignore_calls_outside_a_scope_and_record_inside() -> None:
    review_work.record_definition_scans(3)
    review_work.record_declaration_index_candidates(2)
    review_work.record_declaration_index_lookup(2)
    review_work.record_declaration_entries_projected(2)
    review_work.record_tree_nodes_indexed(2)
    review_work.record_descendant_nodes_visited(2)
    review_work.record_moduletype_nodes_scanned(2)
    review_work.record_declarations_skipped_by_matching_datecode(2)
    review_work.record_definition_source_keys(2)
    review_work.record_definition_source_slice(2)
    review_work.record_impact_blocks_scanned(2)
    review_work.record_review_load()
    review_work.record_review_cache_hit()
    review_work.record_review_cache_miss()

    with review_work.measure_review_work() as counts:
        review_work.record_definition_scans(3)
        review_work.record_declaration_index_candidates(2)
        review_work.record_declaration_index_lookup(2)
        review_work.record_declaration_entries_projected(2)
        review_work.record_tree_nodes_indexed(2)
        review_work.record_descendant_nodes_visited(2)
        review_work.record_moduletype_nodes_scanned(2)
        review_work.record_declarations_skipped_by_matching_datecode(2)
        review_work.record_definition_source_keys(2)
        review_work.record_definition_source_slice(2)
        review_work.record_impact_blocks_scanned(2)
        review_work.record_review_load()
        review_work.record_review_cache_hit()
        review_work.record_review_cache_miss()

    assert counts.definition_scans == 3
    assert counts.declaration_index_candidates == 2
    assert counts.declaration_index_lookups == 2
    assert counts.declaration_entries_projected == 2
    assert counts.tree_nodes_indexed == 2
    assert counts.descendant_nodes_visited == 2
    assert counts.moduletype_nodes_scanned == 2
    assert counts.declarations_skipped_by_matching_datecode == 2
    assert counts.definition_source_keys == 2
    assert counts.definition_source_slices == 2
    assert counts.impact_blocks_scanned == 2
    assert counts.review_loads == 1
    assert counts.review_cache_hits == 1
    assert counts.review_cache_misses == 1
    assert counts.to_dict()["review_loads"] == 1


def test_review_cache_reuses_current_facts_and_invalidates_an_edited_version(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    first = generate_change_review(cfg, "Demo", output_dir=tmp_path / "first")
    assert first.work_counts.review_loads == 2
    assert first.work_counts.review_cache_misses == 2
    assert first.work_counts.review_cache_hits == 0

    second = generate_change_review(cfg, "Demo", output_dir=tmp_path / "second")
    assert second.work_counts.review_loads == 0
    assert second.work_counts.review_cache_hits == 2
    assert second.work_counts.review_cache_misses == 0
    assert _stable_review_document(second) == _stable_review_document(first)

    project_dir = Path(str(cfg["program_dir"]))
    (project_dir / "Demo.s").write_text(
        DRAFT_PROGRAM.replace("Flow > 5", "Flow > 9"),
        encoding="utf-8",
    )
    third = generate_change_review(cfg, "Demo", output_dir=tmp_path / "third")
    assert third.work_counts.review_loads == 1
    assert third.work_counts.review_cache_hits == 1
    assert third.work_counts.review_cache_misses == 1
    assert _stable_review_document(third) != _stable_review_document(second)
    assert "Flow > 9" in str(third.review.changes[0].draft)


def test_review_cache_is_isolated_by_mode_and_validation_policy(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    write_project(
        Path(str(cfg["program_dir"])),
        name="Demo",
        official_text=OFFICIAL_PROGRAM,
        draft_text=DRAFT_PROGRAM.replace("Flow > 5", "Flow > 7"),
    )
    official_cfg = cfg.copy()
    official_cfg["mode"] = "official"
    draft_cfg = cfg.copy()
    draft_cfg["mode"] = "draft"
    with review_work.measure_review_work() as counts:
        official = load_version_snapshot(official_cfg, "Demo", mode="official")
        draft = load_version_snapshot(draft_cfg, "Demo", mode="draft")
        assert official is load_version_snapshot(official_cfg, "Demo", mode="official")
        assert draft is load_version_snapshot(draft_cfg, "Demo", mode="draft")
    assert official.label == "official"
    assert draft.label == "draft"
    assert official.entry_file.suffix == ".x"
    assert draft.entry_file.suffix == ".s"
    assert counts.review_loads == 2
    assert counts.review_cache_hits == 2

    assert (
        loader_module._lookup_cached_snapshot(
            official_cfg,
            mode="official",
            validation=LoadValidation.INVOKED.value,
            program_name="Demo",
        )
        is None
    )
    key = loader_module._review_cache_key(
        official_cfg,
        "official",
        LoadValidation.NONE.value,
        "Demo",
        "digest",
    )
    assert key.mode == "official"
    assert key.validation == LoadValidation.NONE.value
    assert key.target == unit_key("Demo")
    assert key.parser_version
    assert key.manifest_digest == "digest"
    assert official.manifest_snapshot is not None
    assert draft.manifest_snapshot is not None


def test_review_rejects_a_target_with_only_an_official_source(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    program_dir = Path(str(cfg["program_dir"]))
    (program_dir / "Demo.s").unlink()
    output_dir = tmp_path / "out"
    with pytest.raises(ValueError, match="requires a draft \\.s source for target 'Demo'"):
        generate_change_review(cfg, "Demo", output_dir=output_dir)
    assert not output_dir.exists()


def test_review_rejects_an_official_target_even_when_another_s_file_exists(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    program_dir = Path(str(cfg["program_dir"]))
    (program_dir / "Demo.s").unlink()
    (program_dir / "Other.s").write_text(DRAFT_PROGRAM, encoding="utf-8")
    with pytest.raises(ValueError, match=r"resolved Demo\.x"):
        generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")


def test_load_version_snapshot_draft_rejects_fallback_to_an_official_source(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    (Path(str(cfg["program_dir"])) / "Demo.s").unlink()
    with pytest.raises(ValueError, match="requires a draft \\.s source for target 'Demo'"):
        load_version_snapshot(cfg, "Demo", mode="draft")


def test_review_rejects_a_removed_draft_source_after_a_warm_review(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    generate_change_review(cfg, "Demo", output_dir=tmp_path / "first")
    (Path(str(cfg["program_dir"])) / "Demo.s").unlink()
    output_dir = tmp_path / "second"
    with pytest.raises(ValueError, match="requires a draft \\.s source for target 'Demo'"):
        generate_change_review(cfg, "Demo", output_dir=output_dir)
    assert not output_dir.exists()


def _count_preflight_plans(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    plan_calls: list[tuple[str, ...]] = []
    real_session = loader_module.ProjectLoadSession

    class _CountingSession:
        def __init__(
            self,
            roots: Sequence[Path],
            mode: LoadMode,
            *,
            strict: bool = True,
            cache_dir: Path | None = None,
        ) -> None:
            self._session = real_session(roots, mode, strict=strict, cache_dir=cache_dir)

        def plan_project(self, targets: Sequence[str] | None = None) -> ProjectPlan:
            plan_calls.append(() if targets is None else tuple(targets))
            return self._session.plan_project(targets)

        def close(self) -> None:
            self._session.close()

    monkeypatch.setattr(loader_module, "ProjectLoadSession", _CountingSession)
    return plan_calls


def test_review_source_preflight_reuses_plans_and_invalidates_on_source_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = build_cfg(tmp_path)
    plan_calls = _count_preflight_plans(monkeypatch)
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    assert plan_calls == [("Demo",)]
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    assert plan_calls == [("Demo",)]

    draft_path = Path(str(cfg["program_dir"])) / "Demo.s"
    draft_path.write_text(DRAFT_PROGRAM.replace("Flow > 5", "Flow > 6"), encoding="utf-8")
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    assert plan_calls == [("Demo",), ("Demo",)]

    draft_path.unlink()
    problem = loader_module.review_target_source_problem(cfg, "Demo")
    assert problem is not None
    assert "resolved Demo.x" in problem
    assert plan_calls == [("Demo",), ("Demo",), ("Demo",)]
    assert loader_module.review_target_source_problem(cfg, "Demo") == problem
    assert plan_calls == [("Demo",), ("Demo",), ("Demo",)]

    draft_path.write_text(DRAFT_PROGRAM, encoding="utf-8")
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    assert plan_calls == [("Demo",), ("Demo",), ("Demo",), ("Demo",)]
    loader_module.clear_review_cache()
    assert loader_module._lookup_preflight_cache(cfg, "Demo") is None


def test_review_application_and_engine_share_one_source_preflight_plan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sattlint.application.change_review import run_change_review  # noqa: PLC0415

    cfg = build_cfg(tmp_path)
    plan_calls = _count_preflight_plans(monkeypatch)
    outcome = run_change_review(cfg, ["Demo"], output_dir=tmp_path / "out")
    assert outcome.generated_targets == 1
    assert plan_calls == [("Demo",)]


def test_review_source_preflight_does_not_cache_without_a_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = build_cfg(tmp_path)
    plan_calls = _count_preflight_plans(monkeypatch)

    def no_manifest(_files: Iterable[Path]) -> None:
        return None

    monkeypatch.setattr(loader_module.cache_module, "capture_manifest_snapshot", no_manifest)
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    assert plan_calls == [("Demo",), ("Demo",)]


def test_review_source_preflight_does_not_cache_a_plan_that_raced_with_a_new_draft(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = build_cfg(tmp_path)
    program_dir = Path(str(cfg["program_dir"]))
    draft_path = program_dir / "Demo.s"
    draft_text = draft_path.read_text(encoding="utf-8")
    draft_path.unlink()
    plan_calls: list[tuple[str, ...]] = []
    real_session = loader_module.ProjectLoadSession

    class _RacingSession:
        def __init__(
            self,
            roots: Sequence[Path],
            mode: LoadMode,
            *,
            strict: bool = True,
            cache_dir: Path | None = None,
        ) -> None:
            self._session = real_session(roots, mode, strict=strict, cache_dir=cache_dir)

        def plan_project(self, targets: Sequence[str] | None = None) -> ProjectPlan:
            plan_calls.append(() if targets is None else tuple(targets))
            plan = self._session.plan_project(targets)
            if len(plan_calls) == 1:
                draft_path.write_text(draft_text, encoding="utf-8")
            return plan

        def close(self) -> None:
            self._session.close()

    monkeypatch.setattr(loader_module, "ProjectLoadSession", _RacingSession)
    first = loader_module.review_target_source_problem(cfg, "Demo")
    assert first is not None
    assert "resolved Demo.x" in first
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    assert len(plan_calls) == 2


def test_review_source_preflight_cached_rejection_uses_the_current_target_spelling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = build_cfg(tmp_path)
    (Path(str(cfg["program_dir"])) / "Demo.s").unlink()
    plan_calls = _count_preflight_plans(monkeypatch)
    lower = loader_module.review_target_source_problem(cfg, "demo")
    mixed = loader_module.review_target_source_problem(cfg, "Demo")
    assert lower is not None
    assert mixed is not None
    assert "target 'demo'" in lower
    assert "target 'Demo'" in mixed
    assert "resolved Demo.x" in lower
    assert "resolved Demo.x" in mixed
    assert plan_calls == [("demo",)]


def test_review_source_preflight_evicts_the_oldest_cached_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(loader_module, "_PREFLIGHT_CACHE_LIMIT", 1)
    cfg = build_cfg(tmp_path)
    program_dir = Path(str(cfg["program_dir"]))
    write_project(
        program_dir,
        name="Other",
        official_text=OFFICIAL_PROGRAM.replace("Demo", "Other"),
        draft_text=DRAFT_PROGRAM.replace("Demo", "Other"),
    )
    plan_calls = _count_preflight_plans(monkeypatch)
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    assert loader_module.review_target_source_problem(cfg, "Other") is None
    assert len(loader_module._PREFLIGHT_CACHE) == 1
    assert loader_module._lookup_preflight_cache(cfg, "Demo") is None
    assert loader_module._lookup_preflight_cache(cfg, "Other") is not None
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    assert plan_calls == [("Demo",), ("Other",), ("Demo",)]


def test_review_source_preflight_tracks_companions_and_invalidates_on_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = build_cfg(tmp_path)
    program_dir = Path(str(cfg["program_dir"]))
    companions = {
        "deps": program_dir / "Demo.l",
        "graphics": program_dir / "Demo.g",
        "distribution": program_dir / "Demo.p",
    }
    for path in companions.values():
        path.write_text("", encoding="utf-8")
    plan_calls = _count_preflight_plans(monkeypatch)
    assert loader_module.review_target_source_problem(cfg, "Demo") is None
    entry = next(iter(loader_module._PREFLIGHT_CACHE.values()))
    manifest_names = {Path(path).name for path in entry.manifest.manifest}
    assert {"Demo.l", "Demo.g", "Demo.p"} <= manifest_names
    for expected_count, path in enumerate(companions.values(), start=2):
        path.write_text(" \n", encoding="utf-8")
        assert loader_module.review_target_source_problem(cfg, "Demo") is None
        assert len(plan_calls) == expected_count


def test_version_snapshot_releases_parser_project_before_returning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = build_cfg(tmp_path)
    original = loader_module.project_loading.load_program_ast
    projects: list[weakref.ReferenceType[SattLineProject]] = []

    def capturing(
        load_cfg: ConfigDict,
        program_name: str,
        *,
        status_update_fn: Callable[[str], None] | None = None,
    ) -> tuple[BasePicture, ProjectGraph]:
        picture, graph = original(load_cfg, program_name, status_update_fn=status_update_fn)
        projects.append(weakref.ref(graph.project))
        return picture, graph

    monkeypatch.setattr(loader_module.project_loading, "load_program_ast", capturing)
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        load_version_snapshot(cfg, "Demo", mode="official")
        assert len(projects) == 1
        assert projects[0]() is None
        load_version_snapshot(cfg, "Demo", mode="draft")
        assert len(projects) == 2
        assert projects[1]() is None
    finally:
        if was_enabled:
            gc.enable()


def test_review_cache_evicts_old_entries_and_rejects_a_stale_source_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(loader_module, "_REVIEW_CACHE_LIMIT", 1)
    cfg = build_cfg(tmp_path)
    first = generate_change_review(cfg, "Demo", output_dir=tmp_path / "first")
    assert first.work_counts.review_loads == 2
    assert len(loader_module._REVIEW_CACHE) == 1
    generate_change_review(cfg, "Demo", output_dir=tmp_path / "second")
    assert len(loader_module._REVIEW_CACHE) == 1

    snapshot = next(iter(loader_module._REVIEW_CACHE.values())).snapshot
    assert isinstance(snapshot, VersionSnapshot)
    assert (
        loader_module._lookup_cached_snapshot(
            cfg,
            mode=snapshot.label,
            validation=LoadValidation.NONE.value,
            program_name="Demo",
        )
        is snapshot
    )

    draft_path = Path(str(cfg["program_dir"])) / "Demo.s"
    draft_path.write_text(DRAFT_PROGRAM.replace("Flow > 5", "Flow > 8"), encoding="utf-8")
    assert (
        loader_module._lookup_cached_snapshot(
            cfg,
            mode=snapshot.label,
            validation=LoadValidation.NONE.value,
            program_name="Demo",
        )
        is None
    )
    assert loader_module._REVIEW_CACHE == {}


def test_review_cache_rejects_same_size_preserved_mtime_edit_when_status_instant_is_unsound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = build_cfg(tmp_path)
    first = generate_change_review(cfg, "Demo", output_dir=tmp_path / "first")
    assert first.work_counts.review_loads == 2
    draft_path = Path(str(cfg["program_dir"])) / "Demo.s"
    before_stat = draft_path.stat()
    draft_path.write_text(DRAFT_PROGRAM.replace("Flow > 5", "Flow > 7"), encoding="utf-8")
    os.utime(draft_path, ns=(before_stat.st_atime_ns, before_stat.st_mtime_ns))
    after_stat = draft_path.stat()
    assert after_stat.st_size == before_stat.st_size
    assert after_stat.st_mtime_ns == before_stat.st_mtime_ns

    monkeypatch.setattr(cache_module, "_MANIFEST_SNAPSHOT_STATS_ARE_SOUND", False)
    monkeypatch.setattr(cache_module, "_SOURCE_DIGEST_MEMO_IS_SOUND", False)
    entry = next(item for item in loader_module._REVIEW_CACHE.values() if item.key.mode == "draft")
    assert cache_module.manifest_snapshot_still_current(entry.manifest) is True
    assert cache_module.manifest_snapshot_matches_sources(entry.manifest) is False
    assert (
        loader_module._lookup_cached_snapshot(
            cfg,
            mode="draft",
            validation=LoadValidation.NONE.value,
            program_name="Demo",
        )
        is None
    )
    second = generate_change_review(cfg, "Demo", output_dir=tmp_path / "second")
    assert second.work_counts.review_loads == 1
    assert second.work_counts.review_cache_hits == 1
    assert "Flow > 7" in str(second.review.changes[0].draft)


def test_review_cache_key_changes_when_a_missing_root_appears(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    missing_root = tmp_path / "late_library"
    cfg["other_lib_dirs"] = [str(missing_root)]
    source = Path(str(cfg["program_dir"])) / "Demo.x"
    manifest = cache_module.capture_manifest_snapshot([source])
    assert manifest is not None
    snapshot = VersionSnapshot(
        label="official",
        definitions=(),
        code_model=CodeModel(
            modules=(),
            modules_by_path={},
            producers_by_key={},
            blocks_by_key={},
            blocks_touching_key={},
        ),
        entry_file=source,
        workspace_root=Path(str(cfg["program_dir"])),
        source_files={},
        total_source_size=source.stat().st_size,
        manifest_snapshot=manifest,
    )
    loader_module._store_cached_snapshot(
        cfg,
        mode="official",
        validation=LoadValidation.NONE.value,
        program_name="Demo",
        snapshot=snapshot,
        manifest=manifest,
    )
    assert (
        loader_module._lookup_cached_snapshot(
            cfg,
            mode="official",
            validation=LoadValidation.NONE.value,
            program_name="Demo",
        )
        is snapshot
    )

    missing_root.mkdir()
    assert (
        loader_module._lookup_cached_snapshot(
            cfg,
            mode="official",
            validation=LoadValidation.NONE.value,
            program_name="Demo",
        )
        is None
    )


def test_review_stays_read_only_for_sources_and_analyzer_caches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_root = tmp_path / "xdg-cache"
    cache_root.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_root))
    cfg = build_cfg(tmp_path)
    program_dir = Path(str(cfg["program_dir"]))
    before = {
        path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in program_dir.iterdir() if path.is_file()
    }
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")
    after = {
        path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in program_dir.iterdir() if path.is_file()
    }
    assert after == before
    assert result.html_path.is_file()
    cache_dir = cache_root / "sattlint"
    assert not (cache_dir / "analysis_reports").exists()
    assert not (cache_dir / "runs").exists()


def test_review_boundary_counts_are_index_driven(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    write_project(
        Path(str(cfg["program_dir"])),
        name="Demo",
        official_text=FUNCTION_BLOCK_OFFICIAL,
        draft_text=FUNCTION_BLOCK_DRAFT,
    )
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")
    counts = result.work_counts
    assert counts.definition_scans > 0
    assert counts.declaration_index_candidates > 0
    assert counts.declaration_index_lookups > 0
    assert counts.tree_nodes_indexed > 0
    assert counts.review_loads == 2
    assert counts.definition_source_slices <= counts.definition_source_keys


def test_review_target_source_preflight_handles_discovery_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = build_cfg(tmp_path)

    def fail_binding(*_args: object, **_kwargs: object) -> object:
        raise ValueError("bad binding")

    monkeypatch.setattr(loader_module, "build_parser_binding", fail_binding)
    problem = loader_module.review_target_source_problem(cfg, "Demo")
    assert problem is not None
    assert "could not resolve draft source (bad binding)" in problem

    monkeypatch.undo()
    cfg = build_cfg(tmp_path)

    class _FailingSession:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            raise ValueError("cannot open")

    monkeypatch.setattr(loader_module, "ProjectLoadSession", _FailingSession)
    problem = loader_module.review_target_source_problem(cfg, "Demo")
    assert problem is not None
    assert "could not resolve draft source (cannot open)" in problem

    closed_flags: list[bool] = []

    class _PlanFailingSession:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def plan_project(self, _targets: tuple[str, ...]) -> object:
            raise OSError("plan failed")

        def close(self) -> None:
            closed_flags.append(True)

    monkeypatch.setattr(loader_module, "ProjectLoadSession", _PlanFailingSession)
    problem = loader_module.review_target_source_problem(cfg, "Demo")
    assert problem is not None
    assert "could not resolve draft source (plan failed)" in problem
    assert closed_flags == [True]


def _statement(
    produced: tuple[tuple[str, ...], ...],
    *,
    source_file: str | None = "Demo.s",
) -> StatementModel:
    return StatementModel(
        key=("equation", "Main", 0),
        node_type="statement",
        fingerprint=b"",
        span=SourceSpan(start=0, end=8, line=1, column=1),
        source_file=source_file,
        produced_keys=produced,
    )


def _snapshot(code_model: CodeModel) -> VersionSnapshot:
    return VersionSnapshot(
        label="draft",
        definitions=(),
        code_model=code_model,
        entry_file=Path("Demo.s"),
        workspace_root=Path("."),
        source_files={},
        total_source_size=0,
        program_name="Demo",
    )


def test_definition_source_map_filters_wanted_keys_and_missing_snippets(tmp_path: Path) -> None:
    source = tmp_path / "Demo.s"
    source.write_text("line one\nline two\n", encoding="utf-8")
    provider = SourceTextProvider({source_key("Demo.s", None): source})
    statements = (
        _statement((("demo", "skipped"),)),
        _statement((("demo", "kept"),)),
        _statement((("demo", "kept"),)),
    )
    block = BlockModel(
        module_path=("Demo",),
        kind="equation",
        name="Main",
        statements=statements,
        reads_keys=frozenset(),
        writes_keys=frozenset(),
        line_start=1,
        last_span=statements[0].span,
        source_file="Demo.s",
    )
    fallback = CodeModel(
        modules=(),
        modules_by_path={},
        producers_by_key={},
        blocks_by_key={block.identity: block},
        blocks_touching_key={},
    )
    assert review_module._definition_source_map(
        provider,
        _snapshot(fallback),
        keys={("demo", "kept"), ("demo", "other")},
    ) == {("demo", "kept"): "line one"}

    indexed = CodeModel(
        modules=(),
        modules_by_path={},
        producers_by_key={},
        blocks_by_key={},
        blocks_touching_key={},
        producer_statements_by_key={("demo", "missing"): _statement((), source_file="Missing.s")},
    )
    assert (
        review_module._definition_source_map(
            provider,
            _snapshot(indexed),
            keys={("demo", "missing")},
        )
        == {}
    )


def test_semantic_diff_accepts_equal_fingerprints_and_structure_indexes_once() -> None:
    module = ModuleModel(
        module_path=("Demo",),
        kind="BP",
        name="Demo",
        origin_file="Demo.s",
        origin_library=None,
        statements=(),
        blocks=(),
        dependency_keys=frozenset(),
        declaration_span=None,
        sequence_structure={},
        code_source_id=1,
    )
    code_model = CodeModel(
        modules=(module,),
        modules_by_path={("Demo",): module},
        producers_by_key={},
        blocks_by_key={},
        blocks_touching_key={},
    )
    official = VersionSnapshot(
        label="official",
        definitions=(),
        code_model=code_model,
        entry_file=Path("Demo.s"),
        workspace_root=Path("."),
        source_files={},
        total_source_size=0,
        module_fingerprints={(identifier_key("Demo"),): b"same"},
    )
    draft = VersionSnapshot(
        label="draft",
        definitions=(),
        code_model=code_model,
        entry_file=Path("Demo.s"),
        workspace_root=Path("."),
        source_files={},
        total_source_size=0,
        module_fingerprints={(identifier_key("Demo"),): b"same"},
    )
    assert compute_semantic_diff(official, draft) == []
    version_structure = structure_module._VersionStructure(draft)
    assert version_structure.submodules == set()
    assert version_structure.submodules == set()


class _CountingStageTimer(StageTimer):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[PipelineStage] = []

    def record(self, stage: PipelineStage, duration_ms: float) -> None:
        self.records.append(stage)
        super().record(stage, duration_ms)


def test_review_records_artifact_and_serialization_stages_once(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    timer = _CountingStageTimer()
    with instrumentation_session(stages=timer):
        result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    assert timer.records.count(PipelineStage.ARTIFACT_WRITE) == 1
    assert timer.records.count(PipelineStage.SERIALIZATION) == 1
    assert result.stage_timings.duration_ms(PipelineStage.ARTIFACT_WRITE) >= 0.0
    assert result.stage_timings.duration_ms(PipelineStage.SERIALIZATION) >= 0.0
    assert result.work_counts.to_dict() == {
        "definition_scans": 6,
        "declaration_index_candidates": 4,
        "declaration_index_lookups": 0,
        "declaration_entries_projected": 0,
        "tree_nodes_indexed": 6,
        "descendant_nodes_visited": 0,
        "moduletype_nodes_scanned": 0,
        "declarations_skipped_by_matching_datecode": 0,
        "definition_source_keys": 4,
        "definition_source_slices": 4,
        "impact_blocks_scanned": 4,
        "review_loads": 2,
        "review_cache_hits": 0,
        "review_cache_misses": 2,
    }
    assert set(result.stage_timings.to_dict()) == {
        "artifact_write",
        "ast_cache_decode",
        "ast_cache_freeze",
        "cache_manifest",
        "code_model",
        "diff",
        "index",
        "load",
        "parser_load",
        "references_off_build",
        "references_on_build",
        "relevance",
        "review_assembly",
        "serialization",
        "snapshot_query_build",
        "validate",
    }


def test_review_does_not_build_parser_module_snapshots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sattlint.parser_api as parser_api  # noqa: PLC0415

    calls: list[str] = []

    def fail_module_snapshots(*_args: object, **_kwargs: object) -> object:
        calls.append("module_snapshots")
        raise AssertionError("review must not build parser module snapshots")

    monkeypatch.setattr(parser_api, "module_snapshots", fail_module_snapshots)
    monkeypatch.setattr(parser_api, "module_fingerprints", fail_module_snapshots)
    monkeypatch.setattr(loader_module, "module_snapshots", fail_module_snapshots, raising=False)
    monkeypatch.setattr(loader_module, "module_fingerprints", fail_module_snapshots, raising=False)
    cfg = build_cfg(tmp_path)
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")
    assert result.review.changes
    assert calls == []


def test_impact_read_write_sites_preserve_both_version_blocks(tmp_path: Path) -> None:
    watch_official = (
        "\n   EQUATIONBLOCK Watch COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      ValveOpen = Flow > 1;\n"
        "\n   EQUATIONBLOCK Touch COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      Flow = 1;\n"
    )
    watch_draft = (
        "\n   EQUATIONBLOCK Watch COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      ValveOpen = False;\n"
        "\n   EQUATIONBLOCK Touch COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
        "      ValveOpen = True;\n"
    )
    official = OFFICIAL_PROGRAM.replace(
        "      ValveOpen = Flow > 0;\n",
        "      ValveOpen = Flow > 0;\n" + watch_official,
    )
    draft = DRAFT_PROGRAM.replace(
        "      ValveOpen = Flow > 5;\n",
        "      ValveOpen = Flow > 5;\n" + watch_draft,
    )
    cfg = build_cfg(tmp_path)
    write_project(Path(str(cfg["program_dir"])), name="Demo", official_text=official, draft_text=draft)
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    main_change = next(
        change
        for change in result.review.changes
        if change.statement_context == "equation Main" and change.semantic_context is not None
    )
    assert main_change.semantic_context is not None
    flow_fact = next(fact for fact in main_change.semantic_context.reads if fact.symbol == "Demo.Flow")
    assert "Demo (equation Watch)" in flow_fact.read_by
    assert "Demo (equation Touch)" in flow_fact.written_by

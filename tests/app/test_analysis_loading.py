# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.models.ast_model import ModuleHeader
from sattline_parser.project import ProjectLoadError

from sattlint import cache as cache_module
from sattlint.analyzers import registry as analyzer_registry_module
from sattlint.application import (
    checks_execution,
)
from sattlint.application import (
    project as project_application,
)
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict, ConfigMode, ConfigPathValue
from sattlint.core.syntax import CodeMode
from sattlint.graphics.validation import PictureDisplayPathRow, PictureDisplayRecord
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture, SourceSpan
from sattlint.project import (
    loading as analysis_loading_module,
)
from sattlint.project import loading_support as loading_support_module
from sattlint.project import (
    support as support_module,
)
from sattlint.project.parser_adapter import ParserProjectBinding
from tests.helpers import AnalysisGraphStub
from tests.helpers.app_projects import MINI_PROJECT_SOURCE
from tests.helpers.graphics_attachments_support import graphics_attachments
from tests.helpers.parser_project_graph import project_graph_from_pictures, project_graph_with_sources


def _config(
    *,
    program_dir: ConfigPathValue | None = None,
    abb_lib_dir: ConfigPathValue | None = None,
    other_lib_dirs: list[ConfigPathValue] | None = None,
    analyzed_programs_and_libraries: list[str] | None = None,
    mode: ConfigMode | None = None,
    debug: bool | None = None,
) -> ConfigDict:
    """The built-in defaults with the named loader knobs overridden."""
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    if program_dir is not None:
        cfg["program_dir"] = program_dir
    if abb_lib_dir is not None:
        cfg["ABB_lib_dir"] = abb_lib_dir
    if other_lib_dirs is not None:
        cfg["other_lib_dirs"] = other_lib_dirs
    if analyzed_programs_and_libraries is not None:
        cfg["analyzed_programs_and_libraries"] = analyzed_programs_and_libraries
    if mode is not None:
        cfg["mode"] = mode
    if debug is not None:
        cfg["debug"] = debug
    return cfg


def _picture(name: str) -> BasePicture:
    """A real, empty base picture for delegation seams."""
    return BasePicture(header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)))


def test_app_analysis_wrappers_delegate_to_underlying_helpers(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        support_module,
        "target_validation_warnings",
        lambda target, warnings: [f"{target}:{len(warnings)}"],
    )
    monkeypatch.setattr(
        project_application, "iter_loaded_projects", lambda *_args, **_kwargs: iter([("TargetA", "bp", "g")])
    )
    monkeypatch.setattr(project_application, "source_paths_for_current_target", lambda *_args: {Path("TargetA.s")})
    monkeypatch.setattr(project_application, "target_is_library", lambda *_args: True)
    monkeypatch.setattr(analyzer_registry_module, "get_selectable_analyzers", lambda: ["variables"])

    assert project_application._target_validation_warnings("TargetA", ["a", "b"]) == ["TargetA:2"]
    picture = _picture("TargetA")
    graph = ProjectGraph()
    assert list(project_application.iter_loaded_projects(_config())) == [("TargetA", "bp", "g")]
    assert project_application.source_paths_for_current_target(picture, graph) == {Path("TargetA.s")}
    assert project_application.target_is_library(_config(), picture, graph) is True
    assert checks_execution.get_enabled_analyzers() == ["variables"]


def test_target_validation_warnings_keeps_only_the_targets_warnings():
    assert project_application._target_validation_warnings(
        "ColumnLib",
        [
            "ColumnLib: dependency 'MissingVendorLib' has no code file",
            "ColumnLib: warning one",
            "dep_b: warning two",
        ],
    ) == [
        "ColumnLib: dependency 'MissingVendorLib' has no code file",
        "ColumnLib: warning one",
    ]


def test_analysis_loading_helpers_cover_target_accessors_and_refresh_formatting(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(support_module, "get_analyzed_targets", lambda cfg: ["TargetA"])
    monkeypatch.setattr(support_module, "require_analyzed_targets", lambda cfg: ["TargetB"])

    assert project_application._get_analyzed_targets(_config()) == ["TargetA"]
    assert project_application._require_analyzed_targets(_config()) == ["TargetB"]
    assert loading_support_module._workspace_dependency_suffixes("draft") == (".l", ".z")
    assert loading_support_module._workspace_dependency_suffixes("official") == (".z",)
    assert loading_support_module._workspace_dependency_suffixes(CodeMode.DRAFT) == (".l", ".z")
    assert loading_support_module._workspace_dependency_suffixes(CodeMode.OFFICIAL) == (".z",)
    assert (
        loading_support_module._format_refresh_stage_timings(
            {"load_or_parse": 0.1, "validate": 0.2},
        )
        == "AST refresh stage totals: load_or_parse=0.1000s, validate=0.2000s"
    )


def test_analysis_loading_reverse_consumer_helpers_cover_scan_and_queueing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    program_dir = tmp_path / "programs"
    other_dir = tmp_path / "other"
    error_dir = tmp_path / "error"
    missing_dir = tmp_path / "missing"
    program_dir.mkdir()
    other_dir.mkdir()
    error_dir.mkdir()

    (program_dir / "consumer.l").write_text("", encoding="utf-8")
    (program_dir / "consumer.z").write_text("", encoding="utf-8")
    (program_dir / "selected.l").write_text("", encoding="utf-8")
    (program_dir / "notes.txt").write_text("", encoding="utf-8")
    (other_dir / "consumer.z").write_text("", encoding="utf-8")
    (other_dir / "remote.z").write_text("", encoding="utf-8")

    original_iterdir = Path.iterdir

    def fake_iterdir(path: Path):
        if path == error_dir:
            raise OSError("boom")
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", fake_iterdir)

    cfg = _config(
        program_dir=program_dir,
        other_lib_dirs=[other_dir, error_dir, missing_dir],
        mode="draft",
    )

    # Draft prefers ``.l`` and falls back to ``.z`` when a program has no
    # ``.l`` sidecar, so every program keeps its dependency list.
    assert list(loading_support_module._iter_workspace_reverse_library_consumer_dependency_files(cfg)) == [
        ("consumer", program_dir / "consumer.l"),
        ("selected", program_dir / "selected.l"),
        ("remote", other_dir / "remote.z"),
    ]

    visits: list[tuple[str, Path]] = []
    deps_paths = {
        "CandidateA": program_dir / "CandidateA.z",
        "NoDeps": program_dir / "NoDeps.z",
        "NoPath": None,
        "DupLocal": program_dir / "CandidateA.z",
        # The consumer closure asks for the consumers of every discovered
        # consumer; ``selected.l`` has no dependency list, so the walk stops.
        "Selected": program_dir / "selected.l",
    }
    deps_map = {
        None: ["Selected"],
        program_dir / "CandidateA.z": ["Selected"],
        program_dir / "NoDeps.z": ["Other"],
        other_dir / "Remote.z": ["Selected"],
        other_dir / "Ignore.z": ["Other"],
    }

    class FakeLoader:
        def _visit(
            self,
            target_name: str,
            graph: ProjectGraph,
            syntax_only: bool,
            requester_dir: Path | None = None,
            syntax_check: bool = False,
        ) -> None:
            self.visit_target(target_name, graph, syntax_only, requester_dir, syntax_check)

        def _find_deps_with_context(self, target_name: str, requester_dir: Path | None = None) -> Path | None:
            del requester_dir
            return deps_paths[target_name]

        def _read_deps(self, deps_path: Path | None) -> list[str]:
            return deps_map.get(deps_path, [])

        def visit_target(
            self,
            target_name: str,
            graph: ProjectGraph,
            syntax_only: bool,
            requester_dir: Path | None,
            syntax_check: bool,
        ) -> None:
            del graph, syntax_only, syntax_check
            assert requester_dir is not None
            visits.append((target_name, requester_dir))

        def find_dependency_path(self, target_name: str) -> Path | None:
            return self._find_deps_with_context(target_name)

        def read_dependency_names(self, deps_path: Path | None) -> list[str]:
            return self._read_deps(deps_path)

    loader = FakeLoader()

    def find_dependency_path_fn(target_name: str) -> Path | None:
        return loader.find_dependency_path(target_name)

    def read_dependency_names_fn(deps_path: Path | None) -> list[str]:
        return loader.read_dependency_names(deps_path)

    def visit_targets_fn(targets: list[tuple[str, Path | None]]) -> None:
        for target_name, requester_dir in targets:
            loader.visit_target(target_name, ProjectGraph(), False, requester_dir, False)

    # The target's program/library classification takes no part in consumer
    # discovery: any dependant that references the selected target loads.
    monkeypatch.setattr(
        loading_support_module,
        "_iter_workspace_reverse_library_consumer_dependency_files",
        lambda _cfg: iter(
            [
                ("Selected", program_dir / "selected.l"),
                ("NoIterPath", None),
                ("Remote", other_dir / "Remote.z"),
                ("Ignore", other_dir / "Ignore.z"),
                ("CandidateA", program_dir / "CandidateA.z"),
            ]
        ),
    )

    analysis_loading_module._include_reverse_library_consumers(
        cfg,
        selected_target="Selected",
        root_bp=_picture("BasePicture"),
        graph=ProjectGraph(),
        find_dependency_path_fn=find_dependency_path_fn,
        read_dependency_names_fn=read_dependency_names_fn,
        visit_targets_fn=visit_targets_fn,
        require_analyzed_targets_fn=lambda _cfg: ["Selected", "CandidateA", "NoDeps", "NoPath", "DupLocal"],
    )

    assert visits == [
        ("CandidateA", program_dir),
        ("DupLocal", program_dir),
        ("Remote", other_dir),
    ]


def test_analysis_loading_cache_manifest_files_adds_companions_and_dependency_manifests():
    cfg = _config(program_dir="programs", mode="draft")
    graph = project_graph_from_pictures(
        {"TargetA": _picture("TargetA"), "TargetB": _picture("TargetB")},
        source_paths={"TargetA": Path("programs/TargetA.s"), "TargetB": None},
        libraries={"TargetA": "programs", "TargetB": "libraries"},
    )

    def resolve_graphics_companion_path_fn(source_path: Path, **_kwargs: object) -> Path:
        return source_path.with_suffix(".g")

    manifest_files = analysis_loading_module.cache_manifest_files(
        cfg,
        graph,
        find_dependency_path_fn=lambda target_name: (
            Path("libraries" if target_name == "TargetB" else "programs") / f"{target_name}.z"
        ),
        resolve_graphics_companion_path_fn=resolve_graphics_companion_path_fn,
    )

    assert manifest_files == {
        Path("programs/TargetA.s"),
        Path("programs/TargetA.g"),
        Path("programs/TargetA.z"),
        Path("libraries/TargetB.z"),
    }


def test_visit_targets_into_graph_keeps_consumers_that_load(monkeypatch: pytest.MonkeyPatch):
    converted: list[str] = []
    failures: list[tuple[str, str]] = []

    def fake_load_parser_project(
        _binding: ParserProjectBinding, targets: list[str], **_kwargs: object
    ) -> SimpleNamespace:
        raise ProjectLoadError(targets[0], "missing code file")

    def fake_load_parser_projects(
        _binding: ParserProjectBinding, targets: list[str], **_kwargs: object
    ) -> dict[str, SimpleNamespace]:
        results: dict[str, SimpleNamespace] = {}
        for name in targets:
            if name == "ConsumerB":
                results[name] = SimpleNamespace(project=None, error=ProjectLoadError(name, "missing code file"))
            else:
                results[name] = SimpleNamespace(project=SimpleNamespace(names=(name,)), error=None)
        return results

    def fake_convert_project_into_graph(
        _project: object,
        _graph: ProjectGraph,
        *,
        binding: ParserProjectBinding,
        root_names: list[str],
    ) -> None:
        del binding
        converted.extend(root_names)

    def fake_record_project_load_failure(_graph: ProjectGraph, name: str, exception: BaseException) -> None:
        failures.append((name, str(exception)))

    monkeypatch.setattr(analysis_loading_module, "load_parser_project", fake_load_parser_project)
    monkeypatch.setattr(analysis_loading_module, "load_parser_projects", fake_load_parser_projects)
    monkeypatch.setattr(analysis_loading_module, "build_project_analysis", fake_convert_project_into_graph)
    monkeypatch.setattr(analysis_loading_module, "attach_parser_project", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(analysis_loading_module, "record_project_load_failure", fake_record_project_load_failure)

    analysis_loading_module._visit_targets_into_graph(
        ParserProjectBinding(
            program_dir=Path("programs"),
            other_lib_dirs=(),
            abb_lib_dir=None,
            mode=CodeMode.DRAFT,
        ),
        ProjectGraph(),
        [("ConsumerA", None), ("ConsumerB", None)],
    )

    assert converted == ["ConsumerA"]
    assert [name for name, _message in failures] == ["ConsumerB"]
    assert "missing code file" in failures[0][1]


def test_visit_targets_into_graph_batch_marks_every_consumer_as_root(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[str, tuple[str, ...]]] = []

    def fake_convert_project_into_graph(
        _project: object,
        _graph: ProjectGraph,
        *,
        binding: ParserProjectBinding,
        root_names: list[str],
    ) -> None:
        del binding
        calls.append((root_names[0], tuple(root_names[1:])))

    monkeypatch.setattr(
        analysis_loading_module,
        "load_parser_project",
        lambda _binding, targets, **_kwargs: SimpleNamespace(names=tuple(targets)),
    )
    monkeypatch.setattr(analysis_loading_module, "build_project_analysis", fake_convert_project_into_graph)
    monkeypatch.setattr(analysis_loading_module, "attach_parser_project", lambda *_args, **_kwargs: None)

    analysis_loading_module._visit_targets_into_graph(
        ParserProjectBinding(
            program_dir=Path("programs"),
            other_lib_dirs=(),
            abb_lib_dir=None,
            mode=CodeMode.DRAFT,
        ),
        ProjectGraph(),
        [("ConsumerA", None), ("ConsumerB", None)],
    )

    # The shared project validates both consumers as roots, so a consumer that
    # is also another consumer's dependency keeps its root-scope diagnostics.
    assert calls == [("ConsumerA", ("ConsumerB",))]


def test_record_project_load_failure_names_the_program_message_and_dependency():
    graph = ProjectGraph()

    loading_support_module.record_project_load_failure(
        graph,
        "Consumer",
        ProjectLoadError("Dep", "missing code file", dependency="Dep"),
    )

    failure = graph.diagnostics.failures["CONSUMER"]
    assert failure.name == "Consumer"
    assert failure.line is None
    assert failure.column is None
    assert "missing code file" in failure.message
    assert "dependency 'Dep'" in failure.message
    assert graph.diagnostics.missing == [failure.message]


def test_analysis_loading_cache_manifest_files_adds_distribution_companions(tmp_path: Path):
    draft_body = tmp_path / "Draft.s"
    official_body = tmp_path / "Official.x"
    for path in (draft_body, official_body):
        path.write_text("", encoding="utf-8")
    draft_companion = draft_body.with_suffix(".p")
    official_companion = official_body.with_suffix(".q")
    for path in (draft_companion, official_companion):
        path.write_text("", encoding="utf-8")

    graph = project_graph_with_sources([draft_body, official_body])

    manifest_files = analysis_loading_module.cache_manifest_files(
        _config(program_dir=tmp_path, mode="draft"),
        graph,
        find_dependency_path_fn=lambda _target_name: None,
        resolve_graphics_companion_path_fn=lambda _source_path, **_kwargs: None,
    )

    assert manifest_files == {draft_body, draft_companion, official_body, official_companion, tmp_path}


def test_reverse_consumer_scan_prefers_the_mode_sidecar_and_falls_back(tmp_path: Path):
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    (program_dir / "Both.l").write_text("", encoding="utf-8")
    (program_dir / "Both.z").write_text("", encoding="utf-8")
    (program_dir / "OfficialOnly.z").write_text("", encoding="utf-8")

    draft = loading_support_module._iter_workspace_reverse_library_consumer_dependency_files(
        _config(program_dir=program_dir, other_lib_dirs=[], mode="draft")
    )
    assert list(draft) == [
        ("Both", program_dir / "Both.l"),
        ("OfficialOnly", program_dir / "OfficialOnly.z"),
    ]

    official = loading_support_module._iter_workspace_reverse_library_consumer_dependency_files(
        _config(program_dir=program_dir, other_lib_dirs=[], mode="official")
    )
    assert list(official) == [("Both", program_dir / "Both.z"), ("OfficialOnly", program_dir / "OfficialOnly.z")]


def test_cache_manifest_uses_one_mode_for_both_companion_families():
    graph = project_graph_with_sources([Path("programs/Target.s")])
    seen: dict[str, object] = {}

    def graphics_companion(_source: Path, *, mode: CodeMode | None = None) -> None:
        seen["graphics"] = mode
        return None

    def distribution_companion(_source: Path, *, mode: CodeMode | None = None) -> None:
        seen["distribution"] = mode
        return None

    analysis_loading_module.cache_manifest_files(
        _config(),
        graph,
        find_dependency_path_fn=lambda _name: None,
        resolve_graphics_companion_path_fn=graphics_companion,
        resolve_distribution_companion_path_fn=distribution_companion,
    )

    assert str(seen["graphics"]) == "CodeMode.OFFICIAL"
    assert str(seen["distribution"]) == "LoadMode.OFFICIAL"


def test_reverse_consumer_scan_ignores_a_missing_program_dir():
    assert list(loading_support_module._iter_workspace_reverse_library_consumer_dependency_files(_config())) == []


def _draft_project_cfg(program_dir: Path, target_name: str) -> ConfigDict:
    return _config(
        program_dir=program_dir,
        other_lib_dirs=[],
        mode="draft",
        debug=False,
        analyzed_programs_and_libraries=[target_name],
    )


def _load_draft_target(program_dir: Path, target_name: str) -> ProjectGraph:
    _root_bp, graph = project_application.load_project(
        _draft_project_cfg(program_dir, target_name),
        target_name,
        refresh_ast=True,
        status_update_fn=lambda _line: None,
        get_cache_dir_fn=lambda: None,
    )
    return graph


def test_an_unreadable_unrelated_sidecar_warns_and_keeps_the_target(tmp_path: Path):
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    (program_dir / "Main.s").write_text(MINI_PROJECT_SOURCE, encoding="utf-8")
    # 0x81 is undefined in CP1252, so reading this sidecar raises a decode error.
    (program_dir / "Broken.l").write_bytes(b"\x81\n")

    graph = _load_draft_target(program_dir, "Main")

    assert set(graph.view.program_names()) == {"Main"}
    assert any("Broken.l" in warning for warning in graph.diagnostics.warnings)
    assert graph.diagnostics.failures == {}


def test_a_readable_sidecar_still_loads_its_consumer(tmp_path: Path):
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    (program_dir / "Dep.s").write_text(MINI_PROJECT_SOURCE, encoding="utf-8")
    (program_dir / "Consumer.s").write_text(MINI_PROJECT_SOURCE, encoding="utf-8")
    (program_dir / "Consumer.l").write_text("Dep\n", encoding="utf-8")

    graph = _load_draft_target(program_dir, "Dep")

    assert set(graph.view.program_names()) == {"Dep", "Consumer"}
    assert graph.diagnostics.warnings == []


def test_cache_manifest_tracks_a_sidecar_of_a_unit_that_does_not_consume_the_target(tmp_path: Path):
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    target = program_dir / "Target.s"
    target.write_text("", encoding="utf-8")
    unrelated = program_dir / "Unrelated.z"
    unrelated.write_text("Other\n", encoding="utf-8")
    cfg = _config(program_dir=program_dir, other_lib_dirs=[], mode="official")

    files = analysis_loading_module.cache_manifest_files(
        cfg,
        project_graph_with_sources([target]),
        find_dependency_path_fn=lambda _name: None,
        resolve_graphics_companion_path_fn=lambda *_args, **_kwargs: None,
    )

    assert unrelated in files
    snapshot = cache_module.snapshot_manifest(files)
    assert snapshot is not None
    assert cache_module._validate_manifest(snapshot)

    # Negative control: a file outside the tracked roots leaves the entry valid.
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    assert cache_module._validate_manifest(snapshot)

    # Editing the sidecar so it starts naming the target invalidates the entry.
    unrelated.write_text("Other\nTarget\n", encoding="utf-8")
    assert not cache_module._validate_manifest(snapshot)


def _graph_with_scr_asset(
    source_path: Path,
    raw_text: str,
    *,
    source_files: set[Path] | None = None,
) -> ProjectGraph:
    graph = AnalysisGraphStub(
        source_files={source_path} if source_files is None else source_files,
        graphics_attachments={
            "Target": graphics_attachments(
                file_name=source_path.with_suffix(".g").name,
                picture_display_records=[
                    PictureDisplayRecord(
                        record_index=1,
                        record_start_line=1,
                        record_end_line=1,
                        path_rows=(
                            PictureDisplayPathRow(
                                record_index=1,
                                index_token="",
                                index_value=0,
                                kind="literal",
                                raw_text=raw_text,
                                span=SourceSpan(start=0, end=0, line=1, column=1),
                            ),
                        ),
                    )
                ],
            )
        },
    )
    graph.record_root_origin("Target", source_path=source_path, library_name="programs")
    return cast(ProjectGraph, graph)


def test_cache_manifest_tracks_a_picture_display_asset_candidate(tmp_path: Path):
    """The cached graph carries the asset warning, so a probe change must invalidate it."""
    program_dir = tmp_path / "programs"
    program_dir.mkdir()
    body = program_dir / "Target.s"
    body.write_text("", encoding="utf-8")
    graph = _graph_with_scr_asset(body, "scr:pump.bmp")
    cfg = _config(program_dir=program_dir, other_lib_dirs=[], mode="draft")

    def manifest_files() -> set[Path]:
        return analysis_loading_module.cache_manifest_files(
            cfg,
            graph,
            find_dependency_path_fn=lambda _name: None,
            resolve_graphics_companion_path_fn=lambda *_args, **_kwargs: None,
        )

    # The asset is absent, so the manifest covers the probed directory entry.
    files = manifest_files()
    assert program_dir in files
    snapshot = cache_module.snapshot_manifest(files)
    assert snapshot is not None
    assert cache_module._validate_manifest(snapshot)

    # Adding the asset changes the directory entry, so the warning is recomputed.
    scr = program_dir / "scr"
    scr.mkdir()
    asset = scr / "pump.bmp"
    asset.write_bytes(b"bmp")
    assert not cache_module._validate_manifest(snapshot)

    # With the asset present the file itself is tracked, so removing it invalidates.
    files = manifest_files()
    assert asset in files
    snapshot = cache_module.snapshot_manifest(files)
    assert snapshot is not None
    assert cache_module._validate_manifest(snapshot)
    asset.unlink()
    assert not cache_module._validate_manifest(snapshot)


def test_cache_manifest_tracks_a_missing_asset_parent_directory(tmp_path: Path) -> None:
    """A scr asset whose folder is absent must still go stale when it appears."""
    program_dir = tmp_path / "programs"
    body = program_dir / "Target.s"
    graph = _graph_with_scr_asset(body, "scr:pump.bmp", source_files=set())
    cfg = _config(program_dir=program_dir, other_lib_dirs=[], mode="draft")

    def manifest_files() -> set[Path]:
        return analysis_loading_module.cache_manifest_files(
            cfg,
            graph,
            find_dependency_path_fn=lambda _name: None,
            resolve_graphics_companion_path_fn=lambda *_args, **_kwargs: None,
        )

    # No candidate parent exists yet, so the closest existing directory is kept.
    files = manifest_files()
    assert tmp_path in files
    snapshot = cache_module.snapshot_manifest(files)
    assert snapshot is not None

    # Negative control: an unchanged snapshot stays valid.
    assert cache_module._validate_manifest(snapshot)

    # Creating the folder that will hold the asset changes the directory entry,
    # so the entry that recorded the missing location is no longer trusted.
    program_dir.mkdir()
    assert not cache_module._validate_manifest(snapshot)

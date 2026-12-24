# pyright: reportUnknownLambdaType=false, reportUnknownArgumentType=false
from collections.abc import Callable, Iterable, Iterator, Mapping
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.models.ast_model import BasePicture
from sattline_parser.project import LoadValidation

from sattlint import console as console_module
from sattlint.application import (
    checks as checks_application,
)
from sattlint.application import (
    output as output_module,
)
from sattlint.application import (
    project as project_application,
)
from sattlint.application.project import LoadedProject
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict, ConfigMode, ConfigPathValue
from sattlint.core.progress import AnalysisProgressEvent, ProgressPhase
from sattlint.models.project_graph import ProjectGraph
from sattlint.project import loading as analysis_loading_module
from sattlint.project.loader_config import LoadStageTimingSink
from sattlint.project.parser_adapter import ParserProjectBinding
from tests.helpers import AnalysisGraphStub, named_object

LoadedProjectParts = tuple[str, object, object]


def _config(
    *,
    program_dir: ConfigPathValue | None = None,
    abb_lib_dir: ConfigPathValue | None = None,
    icf_dir: ConfigPathValue | None = None,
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
    if icf_dir is not None:
        cfg["icf_dir"] = icf_dir
    if other_lib_dirs is not None:
        cfg["other_lib_dirs"] = other_lib_dirs
    if analyzed_programs_and_libraries is not None:
        cfg["analyzed_programs_and_libraries"] = analyzed_programs_and_libraries
    if mode is not None:
        cfg["mode"] = mode
    if debug is not None:
        cfg["debug"] = debug
    return cfg


def _load_project_double(
    source: Callable[..., tuple[object, object]],
) -> Callable[..., tuple[BasePicture, ProjectGraph]]:
    """Adapt a loader double whose picture and graph are stand-in views."""
    return cast(Callable[..., tuple[BasePicture, ProjectGraph]], source)


def _loaded_projects(
    source: Callable[..., Iterable[LoadedProjectParts]],
) -> Callable[..., Iterator[LoadedProject]]:
    """Adapt a duck-typed target double to the loader callback seam."""
    return cast(Callable[..., Iterator[LoadedProject]], source)


def test_load_project_attaches_report_cache_metadata_after_successful_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    parser_cache_dirs: list[Path | None] = []
    source = tmp_path / "programs" / "TargetA.s"
    source.parent.mkdir()
    source.write_text("x := 1;", encoding="utf-8")
    root_bp = named_object("TargetA", origin_file="TargetA.s")
    graph = AnalysisGraphStub(
        ast_by_name={"TargetA": root_bp},
        missing=[],
        warnings=[],
        source_files={source},
    )

    def fake_build_parser_binding(
        cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        stage_timing_sink: LoadStageTimingSink | None = None,
        graphics_timing_sink: LoadStageTimingSink | None = None,
    ) -> SimpleNamespace:
        del cfg
        parser_cache_dirs.append(parser_cache_dir)
        return SimpleNamespace(
            status_update_fn=status_update_fn,
            stage_timing_sink=stage_timing_sink,
            graphics_timing_sink=graphics_timing_sink,
        )

    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(analysis_loading_module, "_load_parser_graph", lambda *_args, **_kwargs: graph)
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(analysis_loading_module, "_project_analysis_picture", lambda bp, graph: "merged")

    result = project_application.load_project(
        _config(
            program_dir="programs",
            other_lib_dirs=[],
            abb_lib_dir="abb",
            mode="draft",
            debug=False,
            analyzed_programs_and_libraries=["TargetA"],
        ),
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        get_cache_dir_fn=lambda: Path("cache-dir"),
    )

    assert result == ("merged", graph)
    assert parser_cache_dirs == [Path("cache-dir")]
    assert graph.cache_provenance.analysis_cache_key == "cache-key"
    assert source in graph.cache_provenance.analysis_manifest_files
    assert graph.cache_provenance.analysis_manifest_snapshot is not None


def test_load_project_runs_when_the_cache_directory_is_unusable(monkeypatch: pytest.MonkeyPatch):
    root_bp = named_object("TargetA", origin_file="TargetA.s")
    graph = AnalysisGraphStub(
        ast_by_name={"TargetA": root_bp},
        missing=[],
        warnings=[],
        source_files={Path("programs/TargetA.s")},
    )

    def fake_build_parser_binding(
        cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        stage_timing_sink: LoadStageTimingSink | None = None,
        graphics_timing_sink: LoadStageTimingSink | None = None,
    ) -> SimpleNamespace:
        del cfg
        return SimpleNamespace(
            status_update_fn=status_update_fn,
            stage_timing_sink=stage_timing_sink,
            graphics_timing_sink=graphics_timing_sink,
        )

    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(analysis_loading_module, "_load_parser_graph", lambda *_args, **_kwargs: graph)
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(analysis_loading_module, "_project_analysis_picture", lambda bp, graph: "merged")

    result = project_application.load_project(
        _config(
            program_dir="programs",
            other_lib_dirs=[],
            abb_lib_dir="abb",
            mode="draft",
            debug=False,
            analyzed_programs_and_libraries=["TargetA"],
        ),
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        get_cache_dir_fn=lambda: None,
    )

    assert result == ("merged", graph)


def test_load_project_skips_cache_when_a_dependency_is_unavailable(monkeypatch: pytest.MonkeyPatch):
    root_bp = named_object("TargetA", origin_file="TargetA.s")
    graph = AnalysisGraphStub(
        ast_by_name={"TargetA": root_bp},
        missing=["Missing code file for 'MissingLib' (draft)"],
        unavailable_libraries={"MISSINGLIB"},
        source_files={Path("programs/TargetA.s")},
    )

    monkeypatch.setattr(project_application, "get_cache_dir", lambda: Path("cache-dir"))
    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", lambda *_args, **_kwargs: SimpleNamespace())
    monkeypatch.setattr(analysis_loading_module, "_load_parser_graph", lambda *_args, **_kwargs: graph)
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(analysis_loading_module, "_project_analysis_picture", lambda bp, _graph: bp)

    result = project_application.load_project(
        _config(
            program_dir="programs",
            other_lib_dirs=[],
            abb_lib_dir="abb",
            mode="draft",
            debug=False,
            analyzed_programs_and_libraries=["TargetA"],
        ),
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
    )

    assert result == (root_bp, graph)
    assert graph.cache_provenance.analysis_cache_key is None


def test_load_project_raises_default_error_when_target_missing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        analysis_loading_module, "build_parser_binding", lambda *_args, **_kwargs: SimpleNamespace(debug_fn=None)
    )
    monkeypatch.setattr(
        analysis_loading_module,
        "_load_parser_graph",
        lambda *_args, **_kwargs: AnalysisGraphStub(
            ast_by_name={}, missing=[], warnings=[], failures={}, source_files=set()
        ),
    )
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", lambda *_args, **_kwargs: [])

    with pytest.raises(RuntimeError, match="Target 'TargetA' was not parsed"):
        project_application.load_project(
            _config(
                program_dir="programs",
                other_lib_dirs=[],
                abb_lib_dir="abb",
                mode="draft",
                debug=False,
                analyzed_programs_and_libraries=["TargetA"],
            ),
            cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        )


def test_load_project_raises_value_error_when_loader_config_missing():
    # The loader contract needs ``debug``; the table stays partial on purpose.
    incomplete_cfg = cast(
        ConfigDict,
        {
            "program_dir": "programs",
            "other_lib_dirs": [],
            "ABB_lib_dir": "abb",
            "mode": "draft",
            "analyzed_programs_and_libraries": ["TargetA"],
        },
    )

    with pytest.raises(ValueError, match="Missing loader config keys: debug"):
        project_application.load_project(
            incomplete_cfg,
            cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        )


def test_load_program_ast_returns_loaded_program(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        analysis_loading_module,
        "_load_parser_graph",
        lambda _binding, program_name, **_kwargs: AnalysisGraphStub(ast_by_name={program_name: "bp-main"}),
    )

    result = project_application.load_program_ast(
        _config(
            program_dir="programs",
            other_lib_dirs=[],
            abb_lib_dir="abb",
            mode="draft",
            debug=False,
        ),
        "TargetA",
    )

    assert result[0] == "bp-main"
    assert result[1].view.program_names() == ("TargetA",)


def test_refresh_ast_cache_returns_true_without_targets():
    assert project_application.refresh_ast_cache(_config(), get_analyzed_targets_fn=lambda _cfg: []) is True


def test_load_project_collects_stage_timings(monkeypatch: pytest.MonkeyPatch):
    root_bp = named_object("TargetA", origin_file="TargetA.s")
    graph = AnalysisGraphStub(ast_by_name={"TargetA": root_bp})

    def fake_build_parser_binding(
        cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        stage_timing_sink: LoadStageTimingSink | None = None,
        graphics_timing_sink: LoadStageTimingSink | None = None,
    ) -> SimpleNamespace:
        del cfg, parser_cache_dir, status_update_fn
        return SimpleNamespace(
            stage_timing_sink=stage_timing_sink,
            graphics_timing_sink=graphics_timing_sink,
        )

    def fake_load_parser_graph(
        binding: ParserProjectBinding,
        target_name: str,
        *,
        validate: LoadValidation,
        extra_roots: tuple[str, ...] = (),
        reverse_consumers: tuple[str, ...] = (),
    ) -> AnalysisGraphStub:
        del target_name, extra_roots, reverse_consumers
        assert validate.value == "invoked"
        assert binding.stage_timing_sink is not None
        assert binding.graphics_timing_sink is not None
        binding.stage_timing_sink("TargetA", "load_or_parse", 0.1)
        binding.stage_timing_sink("TargetA", "validate", 0.2)
        binding.graphics_timing_sink("TargetA", "attach-graphics", 0.3)
        return graph

    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(analysis_loading_module, "_load_parser_graph", fake_load_parser_graph)
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(analysis_loading_module, "_project_analysis_picture", lambda bp, _graph: bp)

    result = project_application.load_project(
        _config(
            program_dir="programs",
            other_lib_dirs=[],
            abb_lib_dir="abb",
            mode="draft",
            debug=False,
            analyzed_programs_and_libraries=["TargetA"],
        ),
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        collect_stage_timings=True,
    )

    assert result == (root_bp, graph)
    assert graph.timings.load_stage_timings == {"load_or_parse": 0.1, "validate": 0.2}
    assert graph.timings.load_stage_timings_by_program == {"TargetA": {"load_or_parse": 0.1, "validate": 0.2}}
    assert graph.timings.graphics_load_timings == {"attach-graphics": 0.3}
    assert graph.timings.graphics_load_timings_by_program == {"TargetA": {"attach-graphics": 0.3}}


def test_load_project_uses_custom_target_load_error_factory(monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, object] = {}

    class CustomLoadError(RuntimeError):
        pass

    def fake_build_parser_binding(
        cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        stage_timing_sink: LoadStageTimingSink | None = None,
        graphics_timing_sink: LoadStageTimingSink | None = None,
    ) -> SimpleNamespace:
        del cfg
        return SimpleNamespace(
            status_update_fn=status_update_fn,
            stage_timing_sink=stage_timing_sink,
            graphics_timing_sink=graphics_timing_sink,
        )

    monkeypatch.setattr(project_application, "get_cache_dir", lambda: Path("cache-dir"))
    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(
        analysis_loading_module,
        "_load_parser_graph",
        lambda *_args, **_kwargs: AnalysisGraphStub(
            ast_by_name={}, missing=["missing-lib"], warnings=["warn-lib"], failures={}, source_files=set()
        ),
    )
    monkeypatch.setattr(
        analysis_loading_module, "find_dependency_path", lambda *_args, **_kwargs: Path("programs/TargetA.z")
    )
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", lambda *_args, **_kwargs: ["DepA"])

    def make_error(target_name: str, **kwargs: object) -> Exception:
        captured.update({"target_name": target_name, **kwargs})
        return CustomLoadError(f"custom:{target_name}")

    with pytest.raises(CustomLoadError, match="custom:TargetA"):
        project_application.load_project(
            _config(
                program_dir="programs",
                other_lib_dirs=[],
                abb_lib_dir="abb",
                mode="draft",
                debug=False,
                analyzed_programs_and_libraries=["TargetA"],
            ),
            cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
            target_load_error_factory=make_error,
        )

    assert captured == {
        "target_name": "TargetA",
        "resolved": [],
        "missing": ["missing-lib"],
        "warnings": ["warn-lib"],
        "direct_dependencies": ["DepA"],
        "failures": {},
    }


def test_load_program_ast_raises_when_program_missing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        analysis_loading_module,
        "_load_parser_graph",
        lambda *_args, **_kwargs: AnalysisGraphStub(ast_by_name={"Other": "bp-other"}, source_files=set()),
    )

    with pytest.raises(RuntimeError, match="Program 'TargetA' not parsed"):
        project_application.load_program_ast(
            _config(
                program_dir="programs",
                other_lib_dirs=[],
                abb_lib_dir="abb",
                mode="draft",
                debug=False,
            ),
            "TargetA",
        )


def test_iter_loaded_projects_passes_collect_stage_timings_to_load_project(monkeypatch: pytest.MonkeyPatch):
    seen: list[tuple[str | None, bool, bool]] = []

    def fake_load_project(
        _cfg: ConfigDict,
        target_name: str | None = None,
        *,
        refresh_ast: bool = False,
        collect_stage_timings: bool = False,
        **_kwargs: object,
    ) -> tuple[object, object]:
        seen.append((target_name, refresh_ast, collect_stage_timings))
        return (named_object(target_name or "Unknown"), AnalysisGraphStub())

    monkeypatch.setattr(project_application, "emit_output", lambda *_args, **_kwargs: None)

    results = list(
        project_application.iter_loaded_projects(
            _config(analyzed_programs_and_libraries=["TargetA"], debug=True),
            refresh_ast=True,
            require_analyzed_targets_fn=lambda _cfg: ["TargetA"],
            load_project_fn=_load_project_double(fake_load_project),
        )
    )

    assert [target_name for target_name, _bp, _graph in results] == ["TargetA"]
    assert seen == [("TargetA", True, True)]


def test_iter_loaded_projects_reports_loading_progress_for_every_target(monkeypatch: pytest.MonkeyPatch):
    events: list[AnalysisProgressEvent] = []

    def fake_load_project(
        _cfg: ConfigDict,
        target_name: str | None = None,
        **_kwargs: object,
    ) -> tuple[object, object]:
        if target_name == "Broken":
            raise RuntimeError("boom")
        return (named_object(target_name or "Unknown"), AnalysisGraphStub(unavailable_libraries=set()))

    monkeypatch.setattr(project_application, "emit_output", lambda *_args, **_kwargs: None)

    results = list(
        project_application.iter_loaded_projects(
            _config(analyzed_programs_and_libraries=["TargetA", "Broken", "TargetB"]),
            require_analyzed_targets_fn=lambda _cfg: ["TargetA", "Broken", "TargetB"],
            load_project_fn=_load_project_double(fake_load_project),
            progress_fn=events.append,
        )
    )

    assert [target_name for target_name, _bp, _graph in results] == ["TargetA", "TargetB"]
    assert [(event.phase, event.target_index, event.target_total, event.target_name) for event in events] == [
        (ProgressPhase.LOADING, 1, 3, "TargetA"),
        (ProgressPhase.LOADING, 2, 3, "Broken"),
        (ProgressPhase.TARGET_COMPLETE, 2, 3, "Broken"),
        (ProgressPhase.LOADING, 3, 3, "TargetB"),
    ]


def test_run_checks_success_path_pauses(monkeypatch: pytest.MonkeyPatch):
    lines: list[str] = []
    pauses: list[str] = []

    monkeypatch.setattr(output_module, "emit_output", lambda message: lines.append(message))

    checks_application.run_checks(
        _config(),
        ["state-inference"],
        iter_loaded_projects_fn=_loaded_projects(
            lambda *_args, **_kwargs: iter(
                [
                    (
                        "TargetA",
                        SimpleNamespace(header=SimpleNamespace(name="TargetA")),
                        AnalysisGraphStub(unavailable_libraries=set()),
                    )
                ]
            )
        ),
        get_enabled_analyzers_fn=lambda: [
            SimpleNamespace(
                key="state-inference",
                name="State inference",
                run=lambda _context: SimpleNamespace(summary=lambda: "state inference summary"),
            )
        ],
        target_is_library_fn=lambda *_args, **_kwargs: False,
        pause_fn=lambda: pauses.append("pause"),
    )

    assert any("state inference summary" in line for line in lines)
    assert pauses == ["pause"]


def test_load_project_runs_without_a_parser_cache_directory(monkeypatch: pytest.MonkeyPatch):
    parser_cache_dirs: list[Path | None] = []
    root_bp = named_object("TargetA", origin_file="TargetA.s")
    graph = AnalysisGraphStub(
        ast_by_name={"TargetA": root_bp},
        missing=[],
        warnings=[],
        source_files={Path("programs/TargetA.s")},
    )

    def fake_build_parser_binding(*_args: object, **kwargs: object) -> SimpleNamespace:
        parser_cache_dirs.append(cast(Path | None, kwargs.get("parser_cache_dir")))
        return SimpleNamespace()

    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(analysis_loading_module, "_load_parser_graph", lambda *_args, **_kwargs: graph)
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(analysis_loading_module, "_project_analysis_picture", lambda bp, _graph: bp)

    result = project_application.load_project(
        _config(
            program_dir="programs",
            other_lib_dirs=[],
            abb_lib_dir="abb",
            mode="draft",
            debug=False,
            analyzed_programs_and_libraries=["TargetA"],
        ),
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        get_cache_dir_fn=lambda: None,
    )

    assert result == (root_bp, graph)
    assert parser_cache_dirs == [None]


def test_refresh_ast_keeps_the_verified_parser_cache_and_has_no_graph_cache(
    monkeypatch: pytest.MonkeyPatch,
):
    root_bp = named_object("TargetA", origin_file="TargetA.s")
    graph = AnalysisGraphStub(
        ast_by_name={"TargetA": root_bp},
        missing=[],
        warnings=[],
        source_files={Path("programs/TargetA.s")},
    )
    parser_cache_dirs: list[Path | None] = []

    def fake_build_parser_binding(
        _cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        **_kwargs: object,
    ) -> SimpleNamespace:
        parser_cache_dirs.append(parser_cache_dir)
        return SimpleNamespace()

    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(analysis_loading_module, "_load_parser_graph", lambda *_args, **_kwargs: graph)
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(analysis_loading_module, "_project_analysis_picture", lambda bp, graph: "merged")
    cfg = _config(
        program_dir="programs",
        other_lib_dirs=[],
        abb_lib_dir="abb",
        mode="draft",
        debug=False,
        analyzed_programs_and_libraries=["TargetA"],
    )

    project_application.load_project(
        cfg,
        cache_key_for_target_fn=lambda _cfg, _target: "key",
        get_cache_dir_fn=lambda: Path("cache-dir"),
        refresh_ast=False,
    )
    project_application.load_project(
        cfg,
        cache_key_for_target_fn=lambda _cfg, _target: "key",
        get_cache_dir_fn=lambda: Path("cache-dir"),
        refresh_ast=True,
    )

    # Both loads leave the parser's per-file cache active; the refresh flag no
    # longer bypasses a SattLint project-graph cache because none exists.
    assert parser_cache_dirs == [Path("cache-dir"), Path("cache-dir")]


def test_load_program_ast_uses_live_status_only_for_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    expected = (cast(BasePicture, object()), ProjectGraph())

    def fake_direct(_cfg: ConfigDict, program_name: str) -> tuple[BasePicture, ProjectGraph]:
        calls.append(("direct", program_name))
        return expected

    def fake_live(
        _cfg: ConfigDict,
        program_name: str,
        *,
        live_status_line_factory: object,
    ) -> tuple[BasePicture, ProjectGraph]:
        del live_status_line_factory
        calls.append(("live", program_name))
        return expected

    monkeypatch.setattr(analysis_loading_module, "load_program_ast", fake_direct)
    monkeypatch.setattr(analysis_loading_module, "load_program_ast_with_live_status", fake_live)
    monkeypatch.setattr(console_module, "live_status_enabled", lambda: False)
    cfg = _config()

    assert project_application.load_program_ast(cfg, "TargetA") is expected
    assert calls == [("direct", "TargetA")]

    monkeypatch.setattr(console_module, "live_status_enabled", lambda: True)
    assert project_application.load_program_ast(cfg, "TargetA") is expected
    assert calls[-1] == ("live", "TargetA")

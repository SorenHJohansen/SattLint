# pyright: reportUnknownLambdaType=false, reportUnknownArgumentType=false, reportPrivateUsage=false

"""Tests for app analysis project loading, the report cache, and parser cache wiring."""

import logging
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.ast import Assignment, VarRef
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    Equation,
    ModuleCode,
    ModuleHeader,
    ScalarDatatype,
    Variable,
)
from sattline_parser.project import LoadValidation

import sattlint.cache as cache_mod
from sattlint.analyzers.datatype_fields import analyze_datatype_fields
from sattlint.analyzers.variables import IssueKind, analyze_variables
from sattlint.application import project as project_application
from sattlint.cache import (
    ANALYSIS_REPORT_CACHE_VERSION,
    AnalysisReportCache,
    compute_analysis_report_cache_key,
)
from sattlint.config import DEFAULT_CONFIG
from sattlint.config._narrow import is_str_keyed_dict
from sattlint.config.types import ConfigDict, ConfigMode, ConfigPathValue
from sattlint.core.syntax import CodeMode
from sattlint.models._variable_issues import VariableTargetIssue
from sattlint.models.project_graph import ProjectFailure, ProjectGraph
from sattlint.project import loading as analysis_loading_module
from sattlint.project.loader_config import LoadStageTimingSink
from sattlint.project.parser_adapter import ParserProjectBinding
from tests.helpers import AnalysisGraphStub, named_object
from tests.helpers.app_projects import build_mini_project_context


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
    """A complete config table with only the named knobs overridden."""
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


def test_iter_loaded_projects_emits_debug_load_summary_when_debug_enabled(monkeypatch: pytest.MonkeyPatch):
    lines: list[str] = []
    project_bp = named_object("TargetA")
    graph = AnalysisGraphStub(
        source_files={Path("programs/TargetA.s"), Path("libs/Dep.l")},
        warnings=["warn"],
        missing=["MissingLib"],
        unavailable_libraries={"MissingVendorLib"},
        load_stage_timings={
            "load_or_parse": 1.25,
            "validate": 0.5,
            "attach_graphics": 0.25,
            "index": 0.1,
        },
        graphics_load_timings={
            "picture-display-warnings": 0.1,
            "validate-graphics-file": 0.4,
        },
    )

    monkeypatch.setattr(project_application, "emit_output", lambda message: lines.append(message))

    loaded = list(
        project_application.iter_loaded_projects(
            _config(debug=True),
            refresh_ast=True,
            require_analyzed_targets_fn=lambda _cfg: ["TargetA"],
            load_project_fn=_load_project_double(lambda _cfg, **_kwargs: (project_bp, graph)),
        )
    )

    assert loaded == [("TargetA", project_bp, graph)]
    assert any(
        "DEBUG load summary for TargetA: source_files=2, warnings=1, missing=1, unavailable_libraries=1" in line
        for line in lines
    )
    assert any(
        "AST refresh stage totals:" in line and "load_or_parse=1.2500s" in line and "graphics=0.2500s" in line
        for line in lines
    )
    assert any("Graphics load phase totals:" in line and "validate-graphics-file=0.4000s" in line for line in lines)


def test_analysis_report_cache_round_trips_report_payload(tmp_path: Path):
    source_path = tmp_path / "TargetA.s"
    source_path.write_text("code", encoding="utf-8")
    report_cache = AnalysisReportCache(tmp_path)
    key = compute_analysis_report_cache_key("project-key", "variables:unused")
    report = {"issues": ["unused"]}

    assert report_cache.save(key, report=report, files=[source_path]) is True

    loaded = report_cache.load(key)

    assert is_str_keyed_dict(loaded)
    assert report_cache.validate(loaded, fast=False) is True
    assert loaded["report"] == report


def test_analysis_report_cache_invalidates_stale_manifest(tmp_path: Path):
    source_path = tmp_path / "TargetA.s"
    source_path.write_text("code", encoding="utf-8")
    report_cache = AnalysisReportCache(tmp_path)
    key = compute_analysis_report_cache_key("project-key", "variables:unused")

    assert report_cache.save(key, report={"issues": []}, files=[source_path]) is True
    assert report_cache.load(key) is not None

    source_path.write_text("code changed", encoding="utf-8")

    assert report_cache.load(key) is None


def test_analysis_report_cache_rejects_legacy_payload(tmp_path: Path):
    source_path = tmp_path / "TargetA.s"
    source_path.write_text("code", encoding="utf-8")
    report_cache = AnalysisReportCache(tmp_path)
    key = compute_analysis_report_cache_key("project-key", "variables:unused")
    stat_result = source_path.stat()
    payload: dict[str, object] = {
        "version": ANALYSIS_REPORT_CACHE_VERSION + 1,
        "cache_key": key,
        "report": {"issues": []},
        "files": {str(source_path): (stat_result.st_mtime_ns, stat_result.st_size)},
    }

    cache_mod._save_pickle_payload(report_cache.cache_dir / f"{key}.pickle", payload)

    assert report_cache.load(key) is None


def test_analysis_report_cache_save_returns_false_for_unpicklable_report(tmp_path: Path):
    source_path = tmp_path / "TargetA.s"
    source_path.write_text("code", encoding="utf-8")
    report_cache = AnalysisReportCache(tmp_path)
    key = compute_analysis_report_cache_key("project-key", "variables:unused")

    assert report_cache.save(key, report=lambda: None, files=[source_path]) is False

    loaded = report_cache.load(key)
    assert loaded is None or report_cache.validate(loaded, fast=False) is False


@pytest.mark.parametrize(
    ("mode", "code_suffix", "deps_suffix", "graphics_suffix"),
    [
        ("draft", ".s", ".l", ".g"),
        ("official", ".x", ".z", ".y"),
    ],
)
def test_load_project_wires_the_parser_cache_and_attaches_report_metadata(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: ConfigMode,
    code_suffix: str,
    deps_suffix: str,
    graphics_suffix: str,
):
    parser_cache_dirs: list[Path | None] = []
    programs_dir = tmp_path / "programs"
    abb_dir = tmp_path / "abb"
    programs_dir.mkdir()
    abb_dir.mkdir()

    code_path = programs_dir / f"TargetA{code_suffix}"
    deps_path = programs_dir / f"TargetA{deps_suffix}"
    graphics_path = programs_dir / f"TargetA{graphics_suffix}"
    code_path.write_text("code", encoding="utf-8")
    deps_path.write_text("Dependency\n", encoding="utf-8")
    graphics_path.write_text("graphics", encoding="utf-8")

    root_bp = named_object("TargetA", origin_file=code_path.name)

    def fake_find_dependency_path(binding: ParserProjectBinding, target_name: str, **_kwargs: object) -> Path | None:
        assert target_name == "TargetA"
        return deps_path

    def fake_read_dependency_names(deps_path_arg: Path) -> list[str]:
        assert deps_path_arg == deps_path
        return ["Dependency"]

    def fake_build_parser_binding(
        cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        stage_timing_sink: LoadStageTimingSink | None = None,
        graphics_timing_sink: LoadStageTimingSink | None = None,
    ) -> ParserProjectBinding:
        del cfg
        parser_cache_dirs.append(parser_cache_dir)
        return ParserProjectBinding(
            program_dir=Path("programs"),
            other_lib_dirs=(),
            abb_lib_dir=None,
            mode=CodeMode.DRAFT,
            status_update_fn=status_update_fn,
            stage_timing_sink=stage_timing_sink,
            graphics_timing_sink=graphics_timing_sink,
        )

    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(
        analysis_loading_module,
        "_load_parser_graph",
        lambda *_args, **_kwargs: AnalysisGraphStub(ast_by_name={"TargetA": root_bp}, source_files={code_path}),
    )
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", fake_find_dependency_path)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", fake_read_dependency_names)

    def fake__project_analysis_picture(root_bp: BasePicture, _graph: ProjectGraph) -> object:
        return ("bp-fresh", root_bp.header.name)

    monkeypatch.setattr(analysis_loading_module, "_project_analysis_picture", fake__project_analysis_picture)

    cache_dir = tmp_path / "cache-dir"
    saved_bp, saved_graph = project_application.load_project(
        _config(
            program_dir=programs_dir,
            abb_lib_dir=abb_dir,
            other_lib_dirs=[],
            mode=mode,
            debug=False,
            analyzed_programs_and_libraries=["TargetA"],
        ),
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        get_cache_dir_fn=lambda: cache_dir,
    )

    assert saved_bp == ("bp-fresh", "TargetA")
    assert getattr(saved_graph, "source_files", None) == {code_path}
    assert parser_cache_dirs == [cache_dir]
    assert saved_graph.cache_provenance.analysis_cache_key == "cache-key"
    assert saved_graph.cache_provenance.analysis_manifest_files == frozenset(
        {code_path, deps_path, graphics_path, programs_dir, abb_dir}
    )


def test_load_project_raises_target_load_error_when_root_program_missing(monkeypatch: pytest.MonkeyPatch):
    loader_kwargs: dict[str, object] = {}

    def fake_build_parser_binding(
        cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        stage_timing_sink: LoadStageTimingSink | None = None,
        graphics_timing_sink: LoadStageTimingSink | None = None,
    ) -> ParserProjectBinding:
        del cfg
        loader_kwargs.update({"status_update_fn": status_update_fn})
        return ParserProjectBinding(
            program_dir=Path("programs"),
            other_lib_dirs=(),
            abb_lib_dir=None,
            mode=CodeMode.DRAFT,
            status_update_fn=status_update_fn,
            stage_timing_sink=stage_timing_sink,
            graphics_timing_sink=graphics_timing_sink,
        )

    def fake_load_parser_graph(
        binding: ParserProjectBinding,
        target_name: str,
        *,
        validate: LoadValidation,
        extra_roots: Sequence[str] = (),
        reverse_consumers: Sequence[str] = (),
    ) -> AnalysisGraphStub:
        return AnalysisGraphStub(
            ast_by_name={"Dependency": "bp-dependency"},
            missing=["dep parse error"],
            warnings=["dep warning"],
            failures={"DEP": ProjectFailure("dep", "dep parse error", line=9, column=3)},
            source_files={Path("programs/Dependency.s")},
        )

    captured: dict[str, object] = {}

    monkeypatch.setattr(project_application, "get_cache_dir", lambda: Path("cache-dir"))
    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(analysis_loading_module, "_load_parser_graph", fake_load_parser_graph)
    monkeypatch.setattr(
        analysis_loading_module, "find_dependency_path", lambda *_args, **_kwargs: Path("programs/TargetA.l")
    )
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", lambda *_args, **_kwargs: ["Dependency"])

    def fake_error_factory(target_name: str, **kwargs: object) -> Exception:
        captured.update({"target_name": target_name, **kwargs})
        return RuntimeError(f"missing {target_name}")

    with pytest.raises(RuntimeError, match="missing TargetA"):
        project_application.load_project(
            _config(
                program_dir="programs",
                abb_lib_dir="abb",
                other_lib_dirs=["libs"],
                mode="draft",
                debug=True,
                analyzed_programs_and_libraries=["TargetA"],
            ),
            target_load_error_factory=fake_error_factory,
        )

    assert captured == {
        "target_name": "TargetA",
        "resolved": ["Dependency"],
        "missing": ["dep parse error"],
        "warnings": ["dep warning"],
        "direct_dependencies": ["Dependency"],
        "failures": {"DEP": ProjectFailure("dep", "dep parse error", line=9, column=3)},
    }
    assert callable(loader_kwargs.get("status_update_fn"))


def test_load_program_ast_raises_when_program_was_not_parsed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        analysis_loading_module,
        "_load_parser_graph",
        lambda _binding, _program_name, **_kwargs: AnalysisGraphStub(ast_by_name={"Other": "bp-other"}),
    )

    with pytest.raises(RuntimeError, match="Program 'TargetA' not parsed"):
        project_application.load_program_ast(
            _config(
                program_dir="programs",
                abb_lib_dir="abb",
                other_lib_dirs=[],
                mode="draft",
                debug=False,
            ),
            "TargetA",
        )


def test_load_project_parses_portable_mini_project(tmp_path: Path):
    context = build_mini_project_context(tmp_path)

    project_bp, graph = project_application.load_project(
        cast(ConfigDict, context["cfg"]),
        get_cache_dir_fn=lambda: tmp_path / "cache-dir",
    )

    assert project_bp.header.name == "BasePicture"
    assert context["target_name"] in graph.view.program_names()
    target_file = context["target_file"]
    assert isinstance(target_file, Path)
    assert target_file.resolve() in graph.view.source_files()


def test_load_project_library_target_includes_configured_reverse_consumers(monkeypatch: pytest.MonkeyPatch):
    visit_calls: list[tuple[str, Path, bool]] = []

    root_bp = named_object("LibraryTarget", origin_file="LibraryTarget.s")

    def fake_find_dependency_path(binding: ParserProjectBinding, target_name: str, **_kwargs: object) -> Path | None:
        mapping = {
            "LibraryTarget": None,
            "ConsumerTarget": Path("ProjectLib/ConsumerTarget.l"),
            "OtherTarget": Path("programs/OtherTarget.l"),
        }
        return mapping.get(target_name)

    def fake_read_dependency_names(deps_path: Path) -> list[str]:
        if deps_path == Path("ProjectLib/ConsumerTarget.l"):
            return ["LibraryTarget"]
        if deps_path == Path("programs/OtherTarget.l"):
            return ["Elsewhere"]
        return []

    def fake_build_parser_binding(
        cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        stage_timing_sink: LoadStageTimingSink | None = None,
        graphics_timing_sink: LoadStageTimingSink | None = None,
    ) -> ParserProjectBinding:
        del cfg
        return ParserProjectBinding(
            program_dir=Path("programs"),
            other_lib_dirs=(),
            abb_lib_dir=None,
            mode=CodeMode.DRAFT,
            status_update_fn=status_update_fn,
            stage_timing_sink=stage_timing_sink,
            graphics_timing_sink=graphics_timing_sink,
        )

    def fake_visit_targets_into_graph(
        binding: ParserProjectBinding,
        graph: AnalysisGraphStub,
        targets: list[tuple[str, Path | None]],
    ) -> None:
        del binding
        for target_name, requester_dir in targets:
            assert requester_dir is not None
            visit_calls.append((target_name, requester_dir, False))
            graph.ast_by_name[target_name] = named_object(target_name)
            graph.source_files.add(Path(f"ProjectLib/{target_name}.s"))

    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(
        analysis_loading_module,
        "_load_parser_graph",
        lambda *_args, **_kwargs: AnalysisGraphStub(
            ast_by_name={"LibraryTarget": root_bp},
            source_files={Path("ProjectLib/LibraryTarget.s")},
        ),
    )
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", fake_find_dependency_path)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", fake_read_dependency_names)
    monkeypatch.setattr(analysis_loading_module, "_visit_targets_into_graph", fake_visit_targets_into_graph)

    def fake__project_analysis_picture(bp: BasePicture, graph: AnalysisGraphStub) -> object:
        return (bp.header.name, tuple(sorted(graph.ast_by_name)))

    monkeypatch.setattr(
        analysis_loading_module,
        "_project_analysis_picture",
        fake__project_analysis_picture,
    )

    project_bp, graph = project_application.load_project(
        _config(
            program_dir="programs",
            abb_lib_dir="abb",
            other_lib_dirs=["ProjectLib"],
            mode="draft",
            debug=False,
            analyzed_programs_and_libraries=["LibraryTarget", "ConsumerTarget", "OtherTarget"],
        ),
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        get_cache_dir_fn=lambda: Path("cache-dir"),
    )

    assert project_bp == ("LibraryTarget", ("ConsumerTarget", "LibraryTarget"))
    assert sorted(graph.view.program_names()) == ["ConsumerTarget", "LibraryTarget"]
    assert visit_calls == [("ConsumerTarget", Path("ProjectLib"), False)]


def test_load_project_library_target_includes_workspace_reverse_consumers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    visit_calls: list[tuple[str, Path, bool]] = []

    programs_dir = tmp_path / "programs"
    project_lib_dir = tmp_path / "ProjectLib"
    abb_dir = tmp_path / "abb"
    programs_dir.mkdir()
    project_lib_dir.mkdir()
    abb_dir.mkdir()
    (programs_dir / "ProgramConsumer.l").write_text("LibraryTarget\n", encoding="utf-8")
    (programs_dir / "DeepConsumer.l").write_text("ProgramConsumer\n", encoding="utf-8")
    (abb_dir / "AbbConsumer.l").write_text("LibraryTarget\n", encoding="utf-8")

    root_bp = named_object("LibraryTarget", origin_file="LibraryTarget.s")

    def fake_find_dependency_path(binding: ParserProjectBinding, target_name: str, **_kwargs: object) -> Path | None:
        if target_name == "LibraryTarget":
            return None
        return programs_dir / f"{target_name}.l"

    def fake_read_dependency_names(deps_path: Path) -> list[str]:
        return [line.strip() for line in deps_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def fake_build_parser_binding(
        cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        stage_timing_sink: LoadStageTimingSink | None = None,
        graphics_timing_sink: LoadStageTimingSink | None = None,
    ) -> ParserProjectBinding:
        del cfg
        return ParserProjectBinding(
            program_dir=Path("programs"),
            other_lib_dirs=(),
            abb_lib_dir=None,
            mode=CodeMode.DRAFT,
            status_update_fn=status_update_fn,
            stage_timing_sink=stage_timing_sink,
            graphics_timing_sink=graphics_timing_sink,
        )

    def fake_visit_targets_into_graph(
        binding: ParserProjectBinding,
        graph: AnalysisGraphStub,
        targets: list[tuple[str, Path | None]],
    ) -> None:
        del binding
        for target_name, requester_dir in targets:
            assert requester_dir is not None
            visit_calls.append((target_name, requester_dir, False))
            graph.ast_by_name[target_name] = named_object(target_name)
            graph.source_files.add(requester_dir / f"{target_name}.s")

    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(
        analysis_loading_module,
        "_load_parser_graph",
        lambda *_args, **_kwargs: AnalysisGraphStub(
            ast_by_name={"LibraryTarget": root_bp},
            source_files={project_lib_dir / "LibraryTarget.s"},
        ),
    )
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", fake_find_dependency_path)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", fake_read_dependency_names)
    monkeypatch.setattr(analysis_loading_module, "_visit_targets_into_graph", fake_visit_targets_into_graph)

    def fake__project_analysis_picture(bp: BasePicture, graph: AnalysisGraphStub) -> object:
        return (bp.header.name, tuple(sorted(graph.ast_by_name)))

    monkeypatch.setattr(
        analysis_loading_module,
        "_project_analysis_picture",
        fake__project_analysis_picture,
    )

    project_bp, graph = project_application.load_project(
        _config(
            program_dir=programs_dir,
            abb_lib_dir=abb_dir,
            other_lib_dirs=[project_lib_dir],
            mode="draft",
            debug=False,
            analyzed_programs_and_libraries=["LibraryTarget"],
        ),
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        get_cache_dir_fn=lambda: tmp_path / "cache-dir",
    )

    # A consumer in the vendor root counts, and a consumer of that consumer
    # joins the closure one hop later: its imported module types can use the
    # target's types too.
    assert project_bp == (
        "LibraryTarget",
        ("AbbConsumer", "DeepConsumer", "LibraryTarget", "ProgramConsumer"),
    )
    assert sorted(graph.view.program_names()) == ["AbbConsumer", "DeepConsumer", "LibraryTarget", "ProgramConsumer"]
    assert visit_calls == [
        ("AbbConsumer", abb_dir, False),
        ("ProgramConsumer", programs_dir, False),
        ("DeepConsumer", programs_dir, False),
    ]


def test_load_project_library_target_workspace_program_usage_suppresses_unused_datatype_field(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    programs_dir = tmp_path / "programs"
    project_lib_dir = tmp_path / "ProjectLib"
    programs_dir.mkdir()
    project_lib_dir.mkdir()
    (programs_dir / "ProgramConsumer.l").write_text("LibraryTarget\n", encoding="utf-8")

    def _hdr(name: str) -> ModuleHeader:
        return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))

    def _varref(name: str) -> VarRef:
        return VarRef(name=name)

    library_datatype = DataType(
        name="ApplOpTxtType",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="LSH", datatype=ScalarDatatype.STRING),
            Variable(name="DrainPipe", datatype=ScalarDatatype.STRING),
        ],
        origin_file="LibraryTarget.s",
        origin_lib="LibraryTarget",
    )
    root_bp = BasePicture(
        header=_hdr("LibraryTarget"),
        datatype_defs=[library_datatype],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
        origin_file="LibraryTarget.s",
        origin_lib="LibraryTarget",
    )
    program_bp = BasePicture(
        header=_hdr("ProgramConsumer"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[
            Variable(name="OPText", datatype="ApplOpTxtType"),
            Variable(name="Sink", datatype=ScalarDatatype.STRING),
        ],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="ReadField",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("Sink"), value=_varref("OPText.LSH"))],
                )
            ],
            sequences=[],
        ),
        moduledef=None,
        origin_file="ProgramConsumer.s",
        origin_lib="Programs",
    )

    def fake_find_dependency_path(binding: ParserProjectBinding, target_name: str, **_kwargs: object) -> Path | None:
        if target_name == "LibraryTarget":
            return None
        return programs_dir / f"{target_name}.l"

    def fake_read_dependency_names(deps_path: Path) -> list[str]:
        return [line.strip() for line in deps_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def fake_build_parser_binding(
        cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        status_update_fn: Callable[[str], None] | None = None,
        stage_timing_sink: LoadStageTimingSink | None = None,
        graphics_timing_sink: LoadStageTimingSink | None = None,
    ) -> ParserProjectBinding:
        del cfg
        return ParserProjectBinding(
            program_dir=Path("programs"),
            other_lib_dirs=(),
            abb_lib_dir=None,
            mode=CodeMode.DRAFT,
            status_update_fn=status_update_fn,
            stage_timing_sink=stage_timing_sink,
            graphics_timing_sink=graphics_timing_sink,
        )

    def fake_visit_targets_into_graph(
        binding: ParserProjectBinding,
        graph: AnalysisGraphStub,
        targets: list[tuple[str, Path | None]],
    ) -> None:
        del binding
        for target_name, _requester_dir in targets:
            assert target_name == "ProgramConsumer"
            graph.ast_by_name[target_name] = program_bp
            graph.source_files.add(Path(f"{target_name}.s"))

    def __project_analysis_picture(bp: BasePicture, graph: AnalysisGraphStub) -> BasePicture:
        raw_consumer = graph.ast_by_name.get("ProgramConsumer")
        consumer_bp = raw_consumer if isinstance(raw_consumer, BasePicture) else None
        return BasePicture(
            header=bp.header,
            datatype_defs=bp.datatype_defs,
            moduletype_defs=bp.moduletype_defs,
            localvariables=[] if consumer_bp is None else consumer_bp.localvariables,
            submodules=[],
            modulecode=None if consumer_bp is None else consumer_bp.modulecode,
            moduledef=None,
            origin_file=bp.origin_file,
            origin_lib=bp.origin_lib,
        )

    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(
        analysis_loading_module,
        "_load_parser_graph",
        lambda *_args, **_kwargs: AnalysisGraphStub(
            ast_by_name={"LibraryTarget": root_bp},
            source_files={project_lib_dir / "LibraryTarget.s"},
        ),
    )
    monkeypatch.setattr(analysis_loading_module, "find_dependency_path", fake_find_dependency_path)
    monkeypatch.setattr(analysis_loading_module, "read_dependency_names", fake_read_dependency_names)
    monkeypatch.setattr(analysis_loading_module, "_visit_targets_into_graph", fake_visit_targets_into_graph)
    monkeypatch.setattr(analysis_loading_module, "_project_analysis_picture", __project_analysis_picture)

    project_bp, _graph = project_application.load_project(
        _config(
            program_dir=programs_dir,
            abb_lib_dir=tmp_path / "abb",
            other_lib_dirs=[project_lib_dir],
            mode="draft",
            debug=False,
            analyzed_programs_and_libraries=["LibraryTarget"],
        ),
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        get_cache_dir_fn=lambda: tmp_path / "cache-dir",
    )

    report = analyze_datatype_fields(project_bp, analyzed_target_is_library=True)
    unused_fields = {
        issue.field_path
        for issue in report.issues
        if issue.kind is IssueKind.UNUSED_DATATYPE_FIELD and issue.datatype_name == "ApplOpTxtType"
    }

    assert unused_fields == {"DrainPipe"}


def test_ensure_ast_cache_skips_when_the_parser_cache_is_initialized(tmp_path: Path) -> None:
    lines: list[str] = []
    cache_dir = tmp_path / "cache-dir"
    parser_cache = cache_dir / "file_ast"
    parser_cache.mkdir(parents=True)
    (parser_cache / ".parser-identity").write_text("identity", encoding="utf-8")
    loaded: list[str] = []

    def fail_load_project(*_args: object, **_kwargs: object) -> tuple[object, object]:
        loaded.append("load")
        raise AssertionError("initialized parser cache must skip the eager refresh")

    ok = project_application.ensure_ast_cache(
        _config(analyzed_programs_and_libraries=["Fresh"]),
        load_project_fn=_load_project_double(fail_load_project),
        get_cache_dir_fn=lambda: cache_dir,
        emit_output_fn=lines.append,
    )

    assert ok is True
    assert loaded == []
    assert lines == ["Parser AST cache is ready; entries are validated on demand."]


def test_ensure_ast_cache_loads_each_target_and_reports_failures(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    lines: list[str] = []
    load_calls: list[tuple[str, object]] = []

    def fake_load_project(
        _cfg: ConfigDict,
        target_name: str | None = None,
        **kwargs: object,
    ) -> tuple[object, object]:
        load_calls.append((str(target_name), kwargs.get("status_update_fn")))
        if target_name == "Broken":
            raise RuntimeError("boom")
        return (SimpleNamespace(), SimpleNamespace())

    monkeypatch.setattr(project_application, "emit_output", lambda message: lines.append(message))

    ok = project_application.ensure_ast_cache(
        _config(analyzed_programs_and_libraries=["Fresh", "Broken"]),
        load_project_fn=_load_project_double(fake_load_project),
        get_cache_dir_fn=lambda: tmp_path / "cache-dir",
    )

    assert ok is False
    assert [target for target, _status in load_calls] == ["Fresh", "Broken"]
    assert all(callable(status) for _target, status in load_calls)
    assert any("Refreshing parser AST cache for 2 target(s)..." in line for line in lines)
    assert any("Loading Fresh... (1/2)" in line for line in lines)
    assert any("✔ Parser AST cache refreshed" in line for line in lines)
    assert any("Loading Broken... (2/2)" in line for line in lines)
    assert any("Failed to refresh parser AST cache for Broken: boom" in line for line in lines)


def test_ensure_ast_cache_logs_debug_traceback_on_refresh_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
):
    lines: list[str] = []

    def fail_load_project(
        _cfg: ConfigDict,
        target_name: str | None = None,
        **_kwargs: object,
    ) -> tuple[object, object]:
        raise RuntimeError("boom")

    monkeypatch.setattr(project_application, "emit_output", lambda message: lines.append(message))

    with caplog.at_level(logging.ERROR, logger="SattLint"):
        ok = project_application.ensure_ast_cache(
            _config(debug=True),
            get_analyzed_targets_fn=lambda _cfg: ["Broken"],
            load_project_fn=_load_project_double(fail_load_project),
            get_cache_dir_fn=lambda: tmp_path / "cache-dir",
        )

    assert ok is False
    assert any("Failed to refresh parser AST cache for Broken: boom" in line for line in lines)
    assert any("Failed to refresh parser AST cache for 'Broken'" in message for message in caplog.messages)
    assert "Traceback (most recent call last)" in caplog.text


def test_ensure_ast_cache_returns_true_without_targets() -> None:
    assert project_application.ensure_ast_cache(_config(), get_analyzed_targets_fn=lambda _cfg: []) is True


LIBRARY_WITH_UNUSED_SOURCE = """
"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: MyLib"

BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
    UsedLocal: integer := 0;
    UnusedLocal: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        UsedLocal = 1;
ENDDEF (*BasePicture*);
"""

DEP_SOURCE = """
"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: DepA"

BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
    DepLocal: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        DepLocal = 1;
ENDDEF (*BasePicture*);
"""


def test_load_project_library_target_resolves_origin_and_finds_unused(tmp_path: Path):
    program_dir = tmp_path / "programs"
    lib_dir = tmp_path / "projectlib"
    abb_dir = tmp_path / "abb_lib"
    program_dir.mkdir(parents=True, exist_ok=True)
    lib_dir.mkdir(parents=True, exist_ok=True)
    abb_dir.mkdir(parents=True, exist_ok=True)

    target_name = "MyLib"
    target_file = lib_dir / f"{target_name}.s"
    dep_file = lib_dir / f"{target_name}.l"
    dep_src_file = lib_dir / "DepA.s"
    dep_dep_file = lib_dir / "DepA.l"

    target_file.write_text(LIBRARY_WITH_UNUSED_SOURCE, encoding="utf-8")
    dep_file.write_text("DepA\n", encoding="utf-8")
    dep_src_file.write_text(DEP_SOURCE, encoding="utf-8")
    dep_dep_file.write_text("", encoding="utf-8")

    cfg = _config(
        program_dir=program_dir,
        abb_lib_dir=abb_dir,
        other_lib_dirs=[lib_dir],
        analyzed_programs_and_libraries=[target_name],
        mode="draft",
        debug=False,
    )

    project_bp, graph = project_application.load_project(
        cfg,
        refresh_ast=True,
        get_cache_dir_fn=lambda: tmp_path / "cache-dir",
    )

    assert getattr(project_bp, "origin_file", None) == f"{target_name}.s"
    assert getattr(project_bp, "origin_lib", None) == "projectlib"
    assert target_name in graph.view.program_names()
    assert graph.program_for("DepA") is not None

    report = analyze_variables(
        project_bp,
        config=dict(cfg),
        debug=False,
        unavailable_libraries=set(),
        analyzed_target_is_library=True,
        selected_issue_kinds={IssueKind.UNUSED},
    )

    unused_names = {issue.variable.name for issue in report.unused if isinstance(issue, VariableTargetIssue)}
    assert "UnusedLocal" in unused_names, f"Expected UnusedLocal in unused variables, got: {unused_names}"
    assert "UsedLocal" not in unused_names
    assert "DepLocal" not in unused_names


def test_load_program_asts_loads_the_batch_once_through_the_parser_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    program_a = named_object("ProgramA")
    program_b = named_object("ProgramB")
    graph = AnalysisGraphStub(
        ast_by_name={"ProgramA": program_a, "ProgramB": program_b},
        source_files={Path("ProgramA.x")},
    )
    parse_calls: list[tuple[str, object]] = []
    parser_cache_dirs: list[Path | None] = []
    cache_dir = tmp_path / "cache-dir"

    def _fake_load(_binding: object, target: str, **kwargs: object) -> object:
        parse_calls.append((target, kwargs.get("extra_roots")))
        return graph

    class FakeBinding:
        def new_lookup(self) -> object:
            return SimpleNamespace()

    def fake_build_parser_binding(
        _cfg: Mapping[str, object],
        *,
        parser_cache_dir: Path | None = None,
        **_kwargs: object,
    ) -> object:
        parser_cache_dirs.append(parser_cache_dir)
        return FakeBinding()

    monkeypatch.setattr(analysis_loading_module, "_load_parser_graph", _fake_load)
    monkeypatch.setattr(analysis_loading_module, "build_parser_binding", fake_build_parser_binding)
    monkeypatch.setattr(analysis_loading_module, "cache_manifest_files", lambda *_a, **_k: set())
    monkeypatch.setattr(cache_mod, "get_cache_dir_or_none", lambda: cache_dir)

    cfg = _config(
        program_dir="programs",
        abb_lib_dir="abb",
        other_lib_dirs=[],
        mode="draft",
        debug=False,
        analyzed_programs_and_libraries=["TargetA"],
        icf_dir="",
    )

    asts, loaded_graph = analysis_loading_module.load_program_asts(cfg, ["ProgramA", "ProgramB"])

    assert asts == {"ProgramA": program_a, "ProgramB": program_b}
    assert loaded_graph is graph
    assert parse_calls == [("ProgramA", ("ProgramB",))]
    assert parser_cache_dirs == [cache_dir]
    assert graph.cache_provenance.analysis_cache_key == cache_mod.compute_cache_key(
        cfg,
        analysis_target="icf-program-batch::PROGRAMA|PROGRAMB",
    )

    # The parser owns the per-file cache: a later batch still calls the parser
    # rather than restoring a SattLint-cached project graph.
    cached_asts, cached_graph = analysis_loading_module.load_program_asts(cfg, ["ProgramB", "ProgramA"])

    assert len(parse_calls) == 2
    assert cached_asts == asts
    assert cached_graph is graph
    assert parser_cache_dirs == [cache_dir, cache_dir]

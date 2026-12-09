# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Project loading seams: config coercion, cache orchestration, and load failures.

Each test names the user-visible result of one failure or classification path:
the binding a configuration resolves to, the report cache decision, the target
a load refuses or continues past, and the graph or program view it returns.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from sattlint.cache import AnalysisReportCache, ASTCache
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core.syntax import CodeMode
from sattlint.graphics.validation import PictureDisplayPathRow, PictureDisplayRecord
from sattlint.models.cache_provenance import CacheProvenance
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture, ModuleHeader, ProjectLoadError, ProjectLookup, SourceSpan
from sattlint.project import cache as project_cache
from sattlint.project import loading as loading_module
from sattlint.project.loader_config import build_parser_binding
from sattlint.project.parser_adapter import ParserProjectBinding
from sattlint.utils.casefolding import unit_key
from tests.helpers import AnalysisGraphStub, NamedObject, named_object
from tests.helpers.graphics_attachments_support import graphics_attachments

_PROGRAM = """"Syntax version 2.23, date: 2026-02-02-11:05:04.749 N"
"Original file date: ---"
"Program date: 2026-02-02-11:05:04.749, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   vUnused: integer;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""


def _partial_config(**values: object) -> ConfigDict:
    """A deliberately partial configuration table the loader has to tolerate."""
    return cast(ConfigDict, values)


def _loader_config(**overrides: object) -> ConfigDict:
    values: dict[str, object] = {
        "program_dir": "",
        "other_lib_dirs": [],
        "ABB_lib_dir": "",
        "mode": "official",
        "debug": False,
    }
    values.update(overrides)
    return _partial_config(**values)


def _project_config(root: Path, targets: Sequence[str]) -> ConfigDict:
    (root / "programs").mkdir(parents=True, exist_ok=True)
    (root / "libs").mkdir(exist_ok=True)
    cfg = ConfigDict(**DEFAULT_CONFIG)
    cfg["program_dir"] = str(root / "programs")
    cfg["ABB_lib_dir"] = str(root / "libs")
    cfg["icf_dir"] = ""
    cfg["other_lib_dirs"] = []
    cfg["mode"] = "draft"
    cfg["debug"] = False
    cfg["analyzed_programs_and_libraries"] = list(targets)
    return cfg


def _config_with_analysis(cfg: ConfigDict, **analysis: object) -> ConfigDict:
    values: dict[str, object] = dict(cfg)
    values["analysis"] = analysis
    return _partial_config(**values)


def _source_snapshot(cfg: ConfigDict) -> loading_module._SourceSizeSnapshot:
    """The stat snapshot the preflight accepts, exposed for the test's assertion."""
    return loading_module._source_size_snapshot(
        loading_module._configured_source_roots(cfg),
        loading_module._source_suffixes(cfg),
        loading_module.source_byte_limit(cfg),
        loading_module.project_byte_limit(cfg),
    )


def _write_project(root: Path, targets: Sequence[str]) -> None:
    (root / "programs").mkdir(parents=True, exist_ok=True)
    libs = root / "libs"
    libs.mkdir(exist_ok=True)
    for name in targets:
        (libs / f"{name}.s").write_text(_PROGRAM.format(name=name), encoding="utf-8", newline="\n")


def _picture(name: str = "TargetA", *, origin_file: str | None = None) -> BasePicture:
    return BasePicture(
        header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        origin_file=origin_file,
        modulecode=None,
        moduledef=None,
    )


def _unused_binding() -> ParserProjectBinding:
    """A binding the patched parser loaders never read."""
    return ParserProjectBinding(program_dir=None, other_lib_dirs=(), abb_lib_dir=None, mode=CodeMode.DRAFT)


# --------------------------------------------------------------------------- #
# Loader config coercion and the parser binding
# --------------------------------------------------------------------------- #


class _TextPathLike:
    """A path-like value whose text is already a string."""

    def __init__(self, text: str) -> None:
        self._text = text

    def __fspath__(self) -> str:
        return self._text


class _NonTextPathLike:
    """A path-like value that yields a non-string, which the loader refuses."""

    def __fspath__(self) -> object:
        return b"/tmp/bytes"


class _NonCallablePathLike:
    __fspath__ = "not callable"


def test_the_debug_binding_logs_every_line_of_a_message(caplog: pytest.LogCaptureFixture) -> None:
    binding = build_parser_binding(_loader_config(debug=True))

    with caplog.at_level(logging.DEBUG, logger="SattLint"):
        assert binding.debug_fn is not None
        binding.debug_fn("first\nsecond")
        binding.debug_fn("")

    messages = [record.getMessage() for record in caplog.records if record.name == "SattLint"]
    assert messages == ["[DEBUG] first", "[DEBUG] second", "[DEBUG] "]


def test_a_path_like_root_is_expanded_like_a_string(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    binding = build_parser_binding(
        _loader_config(
            program_dir=_TextPathLike("~/Programs"),
            other_lib_dirs=(_TextPathLike("~/Libs"),),
            ABB_lib_dir=_TextPathLike("~/ABB"),
        )
    )

    assert binding.program_dir == home / "Programs"
    assert binding.other_lib_dirs == (home / "Libs",)
    assert binding.abb_lib_dir == home / "ABB"


def test_a_blank_path_like_root_is_not_configured() -> None:
    binding = build_parser_binding(_loader_config(program_dir=_TextPathLike("   "), ABB_lib_dir=_TextPathLike("\t")))

    assert binding.program_dir is None
    assert binding.abb_lib_dir is None


@pytest.mark.parametrize(
    "value",
    [_NonTextPathLike(), _NonCallablePathLike()],
    ids=["non-text", "non-callable"],
)
def test_a_path_like_root_without_text_is_rejected(value: object) -> None:
    with pytest.raises(ValueError, match="must be path-like"):
        build_parser_binding(_loader_config(program_dir=value))


@pytest.mark.parametrize("value", [5, "libs", None], ids=["int", "text", "none"])
def test_a_library_list_that_is_not_an_object_iterable_is_rejected(value: object) -> None:
    with pytest.raises(ValueError, match="must be an iterable of path-like values"):
        build_parser_binding(_loader_config(other_lib_dirs=value))


@pytest.mark.parametrize("value", ["yes", 0, 1, None], ids=["text", "zero", "one", "none"])
def test_a_debug_flag_that_is_not_a_bool_is_rejected(value: object) -> None:
    with pytest.raises(ValueError, match="must be a bool"):
        build_parser_binding(_loader_config(debug=value))


def test_a_code_mode_wrapper_value_is_unwrapped() -> None:
    binding = build_parser_binding(_loader_config(mode=SimpleNamespace(value="draft")))

    assert binding.mode is CodeMode.DRAFT


@pytest.mark.parametrize(
    "value",
    [None, "", object(), SimpleNamespace(value=3), SimpleNamespace()],
    ids=["none", "blank", "plain-object", "non-text-value", "missing-value"],
)
def test_an_unsupported_code_mode_is_rejected(value: object) -> None:
    with pytest.raises(ValueError, match="Unsupported code mode"):
        build_parser_binding(_loader_config(mode=value))


# --------------------------------------------------------------------------- #
# Analysis report cache orchestration
# --------------------------------------------------------------------------- #


class _ReportCacheStub:
    """Records the report-cache calls the orchestration makes."""

    def __init__(self, payload: object = None) -> None:
        self.payload = payload
        self.loaded: list[str] = []
        self.saved: list[dict[str, object]] = []

    def load(self, cache_key: str) -> object | None:
        self.loaded.append(cache_key)
        return self.payload

    def save(self, cache_key: str, **payload: object) -> None:
        self.saved.append({"key": cache_key, **payload})


def _report_cache(cache: _ReportCacheStub) -> AnalysisReportCache:
    return cast(AnalysisReportCache, cache)


def _report_cache_key(project_key: str, analyzer_key: str) -> str:
    return f"{project_key}/{analyzer_key}"


def _provenance_graph(cache_key: str, files: frozenset[Path] = frozenset()) -> ProjectGraph:
    return ProjectGraph(cache_provenance=CacheProvenance(analysis_cache_key=cache_key, analysis_manifest_files=files))


def _create_report_cache(
    *,
    use_cache: bool,
    debug_enabled: bool,
    cache_dir: Path | None,
) -> AnalysisReportCache | None:
    return project_cache.create_analysis_report_cache(
        _loader_config(),
        use_cache=use_cache,
        debug_enabled_fn=lambda _cfg: debug_enabled,
        analysis_report_cache_cls=AnalysisReportCache,
        get_cache_dir_fn=lambda: cache_dir,
    )


@pytest.mark.parametrize("debug_logging", [True, False])
def test_a_disabled_cache_is_reported_once_and_never_built(
    debug_logging: bool, caplog: pytest.LogCaptureFixture
) -> None:
    if debug_logging:
        caplog.set_level(logging.DEBUG, logger="SattLint")

    result = project_cache.create_analysis_report_cache(
        _loader_config(),
        use_cache=False,
        debug_enabled_fn=lambda _cfg: pytest.fail("the debug probe must not run for a disabled cache"),
        analysis_report_cache_cls=AnalysisReportCache,
        get_cache_dir_fn=lambda: pytest.fail("a disabled cache must not resolve a directory"),
    )

    assert result is None
    assert ("Analysis report cache disabled by configuration" in caplog.text) is debug_logging


@pytest.mark.parametrize("debug_logging", [True, False])
def test_debug_mode_disables_the_report_cache(debug_logging: bool, caplog: pytest.LogCaptureFixture) -> None:
    if debug_logging:
        caplog.set_level(logging.DEBUG, logger="SattLint")

    result = project_cache.create_analysis_report_cache(
        _loader_config(),
        use_cache=True,
        debug_enabled_fn=lambda _cfg: True,
        analysis_report_cache_cls=AnalysisReportCache,
        get_cache_dir_fn=lambda: pytest.fail("debug mode must not resolve a cache directory"),
    )

    assert result is None
    assert ("Analysis report cache disabled in debug mode" in caplog.text) is debug_logging


def test_a_cache_directory_that_cannot_be_created_disables_the_cache(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="SattLint")

    result = _create_report_cache(use_cache=True, debug_enabled=False, cache_dir=None)

    assert result is None
    assert "the cache directory cannot be created" in caplog.text


def test_an_unusable_cache_location_degrades_to_no_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="SattLint")
    monkeypatch.setattr(project_cache.cache_module, "build_analysis_report_cache", lambda *_args: None)

    result = _create_report_cache(use_cache=True, debug_enabled=False, cache_dir=tmp_path)

    assert result is None
    assert "the cache directory cannot be used" in caplog.text


def test_a_graph_without_a_manifest_has_no_cache_metadata() -> None:
    graph = _provenance_graph("project-key")

    assert project_cache.graph_analysis_cache_metadata(graph) is None


@pytest.mark.parametrize("debug_logging", [True, False])
def test_a_graph_without_cache_metadata_runs_the_analyzer(
    debug_logging: bool, caplog: pytest.LogCaptureFixture
) -> None:
    if debug_logging:
        caplog.set_level(logging.DEBUG, logger="SattLint")
    cache = _ReportCacheStub()
    ran: list[str] = []

    def run() -> str:
        ran.append("run")
        return "fresh"

    result = project_cache.run_with_analysis_report_cache(
        ProjectGraph(),
        report_cache=_report_cache(cache),
        analyzer_cache_key="variables",
        run_fn=run,
        compute_analysis_report_cache_key_fn=_report_cache_key,
    )

    assert result == "fresh"
    assert ran == ["run"]
    assert cache.loaded == []
    assert ("graph missing cache metadata" in caplog.text) is debug_logging


@pytest.mark.parametrize("debug_logging", [True, False])
def test_a_current_report_is_served_without_running_the_analyzer(
    debug_logging: bool, caplog: pytest.LogCaptureFixture
) -> None:
    if debug_logging:
        caplog.set_level(logging.DEBUG, logger="SattLint")
    graph = _provenance_graph("project-key", frozenset({Path("programs/TargetA.s")}))
    cache = _ReportCacheStub(payload={"report": "cached"})
    ran: list[str] = []

    def run() -> str:
        ran.append("run")
        return "fresh"

    result = project_cache.run_with_analysis_report_cache(
        graph,
        report_cache=_report_cache(cache),
        analyzer_cache_key="variables",
        run_fn=run,
        compute_analysis_report_cache_key_fn=_report_cache_key,
    )

    assert result == "cached"
    assert ran == []
    assert cache.loaded == ["project-key/variables"]
    assert ("Analysis report cache hit: variables" in caplog.text) is debug_logging


def test_a_missing_report_is_computed_and_stored(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG, logger="SattLint")
    source = tmp_path / "TargetA.s"
    source.write_text("body", encoding="utf-8")
    graph = _provenance_graph("project-key", frozenset({source}))
    cache = _ReportCacheStub(payload=None)
    ran: list[str] = []

    def run() -> str:
        ran.append("run")
        return "fresh"

    result = project_cache.run_with_analysis_report_cache(
        graph,
        report_cache=_report_cache(cache),
        analyzer_cache_key="variables",
        run_fn=run,
        compute_analysis_report_cache_key_fn=_report_cache_key,
    )

    assert result == "fresh"
    assert ran == ["run"]
    assert len(cache.saved) == 1
    assert cache.saved[0]["key"] == "project-key/variables"
    assert cache.saved[0]["report"] == "fresh"
    assert "Analysis report cache miss: variables" in caplog.text


def test_an_unreadable_manifest_file_keeps_the_report_out_of_the_cache(tmp_path: Path) -> None:
    graph = _provenance_graph("project-key", frozenset({tmp_path / "gone.s"}))
    cache = _ReportCacheStub(payload=None)
    ran: list[str] = []

    def run() -> str:
        ran.append("run")
        return "fresh"

    result = project_cache.run_with_analysis_report_cache(
        graph,
        report_cache=_report_cache(cache),
        analyzer_cache_key="variables",
        run_fn=run,
        compute_analysis_report_cache_key_fn=_report_cache_key,
    )

    # Nothing can prove the report current, so the run still answers but the
    # next invocation recomputes it.
    assert result == "fresh"
    assert ran == ["run"]
    assert cache.saved == []


# --------------------------------------------------------------------------- #
# Source size preflight
# --------------------------------------------------------------------------- #


def test_an_unreadable_root_contributes_no_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    (root / "Huge.s").write_bytes(b"x" * 4096)
    real_iterdir = Path.iterdir

    def unreadable_iterdir(path: Path) -> Iterator[Path]:
        if path == root:
            raise OSError("permission denied")
        return real_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", unreadable_iterdir)
    cfg = _config_with_analysis(_project_config(tmp_path, ["Huge"]), source_byte_limit=1, project_byte_limit=1)

    # The unreadable root is the parser's failure to report, not the preflight's.
    loading_module.validate_target_inputs(cfg, target_name="Huge", target_names=["Huge"])

    snapshot = _source_snapshot(cfg)
    assert snapshot.file_count == 0
    assert snapshot.total_bytes == 0


def test_a_file_that_cannot_be_stat_ed_is_not_counted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    broken = root / "Broken.s"
    broken.write_bytes(b"x" * 4096)
    (root / "Small.s").write_bytes(b"x")
    real_stat = Path.stat

    def failing_stat(path: Path, *args: object, **kwargs: object) -> os.stat_result:
        if path == broken:
            raise OSError("cannot stat")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", failing_stat)
    cfg = _config_with_analysis(_project_config(tmp_path, ["Small"]), source_byte_limit=16, project_byte_limit=16)

    loading_module.validate_target_inputs(cfg, target_name="Small", target_names=["Small"])

    # The unstattable file is skipped; only the readable source is charged.
    snapshot = _source_snapshot(cfg)
    assert snapshot.file_count == 1
    assert snapshot.total_bytes == 1


def test_a_directory_named_like_source_is_not_counted(tmp_path: Path) -> None:
    root = tmp_path / "libs"
    root.mkdir()
    (root / "Nested.s").mkdir()
    (root / "Small.s").write_bytes(b"x" * 8)
    cfg = _config_with_analysis(_project_config(tmp_path, ["Small"]), source_byte_limit=16, project_byte_limit=16)

    loading_module.validate_target_inputs(cfg, target_name="Small", target_names=["Small"])

    # A directory whose name looks like source is not a source file.
    snapshot = _source_snapshot(cfg)
    assert snapshot.file_count == 1
    assert snapshot.total_bytes == 8


def test_one_source_reached_through_two_roots_counts_once(tmp_path: Path) -> None:
    first = tmp_path / "first" / "Libs"
    first.mkdir(parents=True)
    real_source = first / "Only.s"
    real_source.write_bytes(b"x" * 477)
    second = tmp_path / "second" / "Alias"
    second.mkdir(parents=True)
    (second / "Copy.s").symlink_to(real_source)
    cfg = _project_config(tmp_path, ["Only"])
    cfg["program_dir"] = str(first)
    cfg["other_lib_dirs"] = [str(second)]
    cfg["ABB_lib_dir"] = ""
    cfg = _config_with_analysis(cfg, project_byte_limit=700)

    # Both roots are searched, and the same real file must not be charged twice.
    loading_module.validate_target_inputs(cfg, target_name="Only", target_names=["Only"])

    snapshot = _source_snapshot(cfg)
    assert snapshot.file_count == 1
    assert snapshot.total_bytes == 477


# --------------------------------------------------------------------------- #
# Discovery sessions and target classification
# --------------------------------------------------------------------------- #


def _session(
    cfg: ConfigDict,
    *,
    lookup: object,
    targets: Sequence[str] = ("TargetA",),
    skip_keys: frozenset[str] = frozenset(),
    thread_id: int | None = None,
) -> loading_module._LoadSession:
    binding = build_parser_binding(cfg)
    return loading_module._LoadSession(
        thread_id=loading_module.get_ident() if thread_id is None else thread_id,
        roots=binding.roots,
        mode=binding.parser_mode().value,
        debug=binding.debug_fn is not None,
        lookup=cast(ProjectLookup, lookup),
        targets=tuple(targets),
        skip_keys=skip_keys,
    )


class _LookupStub:
    def __init__(self, code_path: Path | None = None) -> None:
        self.code_path = code_path

    def find_code(self, _target_name: str) -> Path | None:
        return self.code_path


class _FailingLookup:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def find_code(self, _target_name: str) -> Path | None:
        raise self.error


def test_a_session_from_another_thread_answers_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_project(tmp_path, ("TargetA",))
    cfg = _project_config(tmp_path, ["TargetA"])
    session = _session(
        cfg,
        lookup=_LookupStub(tmp_path / "libs" / "TargetA.s"),
        skip_keys=frozenset({unit_key("TargetA")}),
        thread_id=loading_module.get_ident() + 1,
    )
    monkeypatch.setattr(loading_module, "_LOAD_SESSIONS", [session])

    assert loading_module.target_is_library_by_name(cfg, "TargetA") is None
    assert loading_module._skip_keys_for(cfg, ["TargetA"]) == frozenset()


def test_discarding_a_session_keeps_an_unrelated_frame(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _project_config(tmp_path, ["TargetA"])
    first = _session(cfg, lookup=_LookupStub(), targets=("First",))
    second = _session(cfg, lookup=_LookupStub(), targets=("Second",))
    monkeypatch.setattr(loading_module, "_LOAD_SESSIONS", [first, second])

    loading_module._discard_load_session(first)

    assert list(loading_module._LOAD_SESSIONS) == [second]


def test_discarding_a_frame_that_is_not_registered_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _session(_project_config(tmp_path, ["TargetA"]), lookup=_LookupStub())
    monkeypatch.setattr(loading_module, "_LOAD_SESSIONS", [])

    loading_module._discard_load_session(session)

    assert list(loading_module._LOAD_SESSIONS) == []


def test_target_classification_answers_unknown_without_a_loadable_configuration() -> None:
    # A configuration that cannot build a binding must not move its error out
    # of the per-target failure report.
    assert loading_module.target_is_library_by_name(_partial_config(), "TargetA") is None


@pytest.mark.parametrize(
    "error",
    [
        OSError("unreadable root"),
        ProjectLoadError("TargetA", "missing code file"),
        RuntimeError("discovery failed"),
        ValueError("bad root"),
    ],
    ids=["os-error", "load-error", "runtime-error", "value-error"],
)
def test_target_classification_treats_a_discovery_error_as_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    _write_project(tmp_path, ("TargetA",))
    cfg = _project_config(tmp_path, ["TargetA"])
    session = _session(cfg, lookup=_FailingLookup(error))
    monkeypatch.setattr(loading_module, "_LOAD_SESSIONS", [session])

    assert loading_module.target_is_library_by_name(cfg, "TargetA") is None


def test_the_single_matching_origin_file_identifies_the_target() -> None:
    graph = ProjectGraph(source_files={Path("libs/Shared.s"), Path("programs/Other.s")})
    project_bp = _picture(origin_file="Shared.s")

    paths = loading_module.source_paths_for_current_target(
        project_bp,
        graph,
        unit_equal_fn=lambda left, right: unit_key(left) == unit_key(right),
        unit_key_fn=unit_key,
    )

    assert paths == {Path("libs/Shared.s")}


def test_an_unconfigured_program_directory_classifies_no_library() -> None:
    assert (
        loading_module.target_is_library(
            _partial_config(),
            _picture(),
            ProjectGraph(),
            source_paths_for_current_target_fn=lambda *_args: {Path("x.s")},
            is_within_directory_fn=lambda *_args: False,
        )
        is False
    )
    assert loading_module.target_is_library_for_code_path(_partial_config(), Path("x.s")) is False


# --------------------------------------------------------------------------- #
# Graphics asset manifest paths
# --------------------------------------------------------------------------- #


def _picture_display_record(raw_text: str) -> PictureDisplayRecord:
    return PictureDisplayRecord(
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


def _graph_with_asset(source_path: Path, raw_text: str) -> ProjectGraph:
    graph = ProjectGraph()
    graph.record_root_origin("Target", source_path=source_path, library_name="graphics")
    graph.graphics_attachments["Target"] = graphics_attachments(
        file_name=source_path.with_suffix(".g").name,
        picture_display_records=(_picture_display_record(raw_text),),
    )
    return graph


def _manifest_for(graph: ProjectGraph, cfg: ConfigDict | None = None) -> set[Path]:
    return loading_module.cache_manifest_files(
        cfg or _partial_config(mode="draft"),
        graph,
        find_dependency_path_fn=lambda _name: None,
        resolve_graphics_companion_path_fn=lambda *_args, **_kwargs: None,
    )


def test_a_probe_directory_that_cannot_be_inspected_falls_back_upward(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graphics_dir = tmp_path / "graphics"
    graphics_dir.mkdir()
    body = graphics_dir / "Target.s"
    body.write_text("body", encoding="utf-8")
    graph = _graph_with_asset(body, "scr:pump.bmp")
    blocked = {graphics_dir, graphics_dir / "scr"}
    real_is_dir = Path.is_dir

    def guarded_is_dir(path: Path) -> bool:
        if path in blocked:
            raise OSError("cannot inspect")
        return real_is_dir(path)

    monkeypatch.setattr(Path, "is_dir", guarded_is_dir)

    assert tmp_path in _manifest_for(graph)


def test_a_probe_below_no_readable_directory_records_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    graphics_dir = tmp_path / "graphics"
    graphics_dir.mkdir()
    body = graphics_dir / "Target.s"
    graph = _graph_with_asset(body, "scr:pump.bmp")
    # A filesystem that reports no directory at all: the probe has no entry to
    # snapshot, so it contributes nothing rather than a fabricated location.
    monkeypatch.setattr(Path, "is_dir", lambda _path: False)

    assert loading_module._graphics_asset_manifest_paths(graph) == set()


def test_a_probe_without_a_program_origin_is_skipped() -> None:
    graph = ProjectGraph()
    graph.graphics_attachments["Target"] = graphics_attachments(
        file_name="Target.g",
        picture_display_records=(_picture_display_record("scr:pump.bmp"),),
    )

    assert loading_module._graphics_asset_manifest_paths(graph) == set()


def test_the_manifest_records_every_existing_configured_library(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    # A blank entry between two roots is skipped, and the scan continues.
    cfg = _partial_config(other_lib_dirs=[str(first), "   ", str(second)], mode="official")

    files = _manifest_for(ProjectGraph(), cfg)

    assert {first, second} <= files


# --------------------------------------------------------------------------- #
# Consumer visits, project views, and program batches
# --------------------------------------------------------------------------- #


def test_visiting_an_empty_consumer_list_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    graph = ProjectGraph()
    loads: list[object] = []
    monkeypatch.setattr(loading_module, "load_parser_project", lambda *_args, **_kwargs: loads.append(object()))

    loading_module._visit_targets_into_graph(_unused_binding(), graph, [], lib_names={})

    assert loads == []
    assert graph.diagnostics.failures == {}


def test_a_consumer_missing_from_the_batch_result_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graph = ProjectGraph()

    def failing_load(_binding: object, targets: Sequence[str], **_kwargs: object) -> object:
        raise ProjectLoadError(targets[0], "missing code file")

    monkeypatch.setattr(loading_module, "load_parser_project", failing_load)
    monkeypatch.setattr(loading_module, "load_parser_projects", lambda *_args: {})

    loading_module._visit_targets_into_graph(_unused_binding(), graph, [("ConsumerA", None)], lib_names={})

    failure = graph.diagnostics.failures[unit_key("ConsumerA")]
    assert failure.name == "ConsumerA"
    assert "target was not loaded" in failure.message


def _stub_project_load(monkeypatch: pytest.MonkeyPatch, graph: object) -> None:
    monkeypatch.setattr(loading_module, "build_parser_binding", lambda *_args, **_kwargs: SimpleNamespace())
    monkeypatch.setattr(loading_module, "_load_parser_graph", lambda *_args, **_kwargs: graph)
    monkeypatch.setattr(loading_module, "find_dependency_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(loading_module, "read_dependency_names", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(loading_module, "_include_reverse_library_consumers", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(loading_module, "cache_manifest_files", lambda *_args, **_kwargs: set())
    monkeypatch.setattr(loading_module, "_attach_analysis_cache_metadata", lambda *_args, **_kwargs: None)


def _load_project(cfg: ConfigDict, target_name: str = "TargetA") -> tuple[BasePicture, ProjectGraph]:
    return loading_module.load_project(
        cfg,
        target_name,
        require_analyzed_targets_fn=lambda _cfg: ["TargetA"],
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        target_load_error_factory=None,
        get_cache_dir_fn=lambda: None,
        ast_cache_cls=ASTCache,
    )


def test_a_merged_project_view_adopts_the_resolved_origin_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _project_config(tmp_path, ["TargetA"])
    root_bp = named_object("TargetA", origin_file="Stale.s", origin_lib="stale")
    graph = AnalysisGraphStub(ast_by_name={"TargetA": root_bp}, source_files={Path("libs/TargetA.s")})
    graph.record_root_origin("TargetA", source_path=Path("libs/TargetA.s"), library_name="libs")
    _stub_project_load(monkeypatch, graph)
    monkeypatch.setattr(loading_module, "merge_project_basepicture", lambda bp, _graph: bp)

    project_bp, returned = _load_project(cfg)

    assert returned is graph
    assert isinstance(project_bp, NamedObject)
    assert project_bp.origin_file == "TargetA.s"
    assert project_bp.origin_lib == "libs"


def test_a_load_without_a_parsed_target_and_no_error_factory_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _project_config(tmp_path, ["TargetA"])
    _stub_project_load(monkeypatch, ProjectGraph())

    with pytest.raises(RuntimeError, match="Target 'TargetA' was not parsed"):
        _load_project(cfg)


def test_an_empty_program_batch_returns_an_empty_graph() -> None:
    asts, graph = loading_module.load_program_asts(_partial_config(mode="draft"), [])

    assert asts == {}
    assert isinstance(graph, ProjectGraph)
    assert graph.ast_by_name == {}


def _stub_program_batch(
    monkeypatch: pytest.MonkeyPatch,
    graph: object,
    *,
    cache_dir: Path | None = None,
    cache: object = None,
) -> None:
    monkeypatch.setattr(loading_module, "build_parser_binding", lambda *_args, **_kwargs: SimpleNamespace())
    monkeypatch.setattr(loading_module, "_load_parser_graph", lambda *_args, **_kwargs: graph)
    monkeypatch.setattr(loading_module, "find_dependency_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(loading_module.cache_module, "get_cache_dir_or_none", lambda: cache_dir)
    monkeypatch.setattr(loading_module.cache_module, "build_ast_cache", lambda *_args: cache)


def test_a_program_missing_from_the_batch_graph_fails_the_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    graph = AnalysisGraphStub(ast_by_name={"First": named_object("First")})
    _stub_program_batch(monkeypatch, graph)

    with pytest.raises(RuntimeError, match="'Second'"):
        loading_module.load_program_asts(_project_config(tmp_path, []), ["First", "Second"])


class _BatchCacheStub:
    def __init__(self, *, save_error: OSError | None = None) -> None:
        self.save_error = save_error
        self.saved: list[dict[str, object]] = []

    def load_validated(self, _cache_key: str) -> object | None:
        return None

    def manifest_paths(self, _cache_key: str) -> frozenset[Path]:
        return frozenset()

    def save(self, cache_key: str, **payload: object) -> None:
        if self.save_error is not None:
            raise self.save_error
        self.saved.append({"key": cache_key, **payload})


def test_an_incomplete_batch_is_returned_without_being_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    graph = AnalysisGraphStub(ast_by_name={"First": named_object("First"), "Second": named_object("Second")})
    graph.diagnostics.unavailable_libraries.add(unit_key("MissingLib"))
    cache = _BatchCacheStub()
    _stub_program_batch(monkeypatch, graph, cache_dir=tmp_path / "cache", cache=cache)

    asts, returned = loading_module.load_program_asts(_project_config(tmp_path, []), ["First", "Second"])

    assert set(asts) == {"First", "Second"}
    assert returned is graph
    assert cache.saved == []
    assert graph.cache_provenance.analysis_cache_key is None


def test_a_batch_cache_write_failure_keeps_the_loaded_programs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="SattLint")
    graph = AnalysisGraphStub(ast_by_name={"First": named_object("First"), "Second": named_object("Second")})
    cache = _BatchCacheStub(save_error=OSError("disk full"))
    _stub_program_batch(monkeypatch, graph, cache_dir=tmp_path / "cache", cache=cache)

    asts, returned = loading_module.load_program_asts(_project_config(tmp_path, []), ["First", "Second"])

    assert set(asts) == {"First", "Second"}
    assert returned is graph
    assert "AST cache write failed for the program batch" in caplog.text


def test_an_unavailable_cache_directory_skips_the_refresh(tmp_path: Path) -> None:
    emitted: list[str] = []
    loaded: list[str] = []

    def load_project_fn(*_args: object, **_kwargs: object) -> tuple[BasePicture, ProjectGraph]:
        loaded.append("load")
        return _picture(), ProjectGraph()

    result = loading_module.ensure_ast_cache(
        _project_config(tmp_path, ["TargetA"]),
        get_analyzed_targets_fn=lambda _cfg: ["TargetA"],
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        load_project_fn=load_project_fn,
        ast_cache_cls=ASTCache,
        get_cache_dir_fn=lambda: None,
        emit_output_fn=emitted.append,
    )

    assert result is True
    assert loaded == []
    assert emitted == ["AST cache is unavailable; skipping the cache refresh."]


def test_several_matching_origin_files_fall_through_to_the_target_name() -> None:
    """Several files with the origin name are ambiguous, so the target name wins."""
    graph = ProjectGraph(source_files={Path("libs/Shared.s"), Path("other/Shared.s"), Path("programs/TargetA.s")})
    project_bp = _picture(origin_file="Shared.s")

    paths = loading_module.source_paths_for_current_target(
        project_bp,
        graph,
        unit_equal_fn=lambda left, right: unit_key(left) == unit_key(right),
        unit_key_fn=unit_key,
    )

    assert paths == {Path("programs/TargetA.s")}


def test_a_loaded_picture_reports_its_graph_unit_name(tmp_path: Path) -> None:
    """A parsed picture's header says BasePicture; the graph knows the unit name."""
    cfg = _project_config(tmp_path, ["TargetA"])
    _write_project(tmp_path, ["TargetA"])

    project_bp, graph = _load_project(cfg)

    assert graph.program_name_for(project_bp) == "TargetA"
    paths = loading_module.source_paths_for_current_target(
        project_bp,
        graph,
        unit_equal_fn=lambda left, right: unit_key(left) == unit_key(right),
        unit_key_fn=unit_key,
    )
    assert paths == set(graph.source_files)

# pyright: reportPrivateUsage=false
"""Behavior coverage for core infrastructure helpers.

These tests pin the failure and fallback arcs of the profiling recorder, the
syntax-validation dispatcher, call-signature derivation, the memory sampler's
platform guards, and the small console/timing/progress/AST helpers.
"""

from __future__ import annotations

import builtins
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import TypeIs, cast

import pytest
from lark.exceptions import VisitError
from sattline_parser.ast import BasePicture, LitStringTail, ModuleHeader, VarRef, VarTail

from sattlint.config.string_capacities import STANDARD_STRING_CAPACITIES, StringCapacities
from sattlint.core import interaction, profiling, syntax, terminal
from sattlint.core import memory as memory_module
from sattlint.core.ast_tools import iter_variable_refs
from sattlint.core.call_signatures import CallParameter, resolve_call_signature
from sattlint.core.origin import is_root_origin
from sattlint.core.progress import PROGRESS_PREFIX, parse_progress_line
from sattlint.core.timings import NamedTimings, PhaseTiming, TimingBottleneck
from sattlint.graphics.picture_display_paths import PictureDisplayOccurrence, PictureDisplayRecord
from sattlint.graphics.validation import GraphicsMessage, GraphicsValidationResult
from sattlint.validation.shared import ValidationNotice

# ---------------------------------------------------------------------------
# profiling.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_timings", "expected"),
    [
        ({"stage": 12.5}, {"stage": 12.5}),
        ({"stage": "12.5"}, {"stage": 12.5}),
        ({"stage": -3}, {"stage": 0.0}),
        ({"stage": "not-a-number"}, {}),
        ({"stage": True}, {}),
        ({"stage": None}, {}),
        ({1: 5.0, "kept": 2.0}, {"kept": 2.0}),
        (["not", "a", "mapping"], {}),
    ],
)
def test_named_timings_normalization_drops_unusable_entries(
    raw_timings: object,
    expected: dict[str, float],
) -> None:
    normalized = profiling.normalize_named_timings_ms(raw_timings)

    assert normalized.to_dict() == expected


def test_named_timings_normalization_applies_the_scale() -> None:
    normalized = profiling.normalize_named_timings_ms({"stage": 2}, scale=1000.0)

    assert normalized.to_dict() == {"stage": 2000.0}


@pytest.mark.parametrize(
    ("raw_phase_timings", "expected"),
    [
        ([], ()),
        ([5], ()),
        ([PhaseTiming(phase="", duration_ms=1.0)], ()),
        ([PhaseTiming(phase="scan", duration_ms=1.5)], (PhaseTiming(phase="scan", duration_ms=1.5),)),
        ([{"phase": "scan", "duration_ms": 2}], (PhaseTiming(phase="scan", duration_ms=2.0),)),
        ([{"phase": "", "duration_ms": 1}], ()),
        ([{"phase": "scan", "duration_ms": "bad"}], ()),
        (["not a phase record"], ()),
        ("not a sequence", ()),
    ],
)
def test_phase_timing_normalization_keeps_only_complete_phases(
    raw_phase_timings: object,
    expected: tuple[PhaseTiming, ...],
) -> None:
    assert profiling.normalize_phase_timings_ms(raw_phase_timings) == expected


def test_named_bottleneck_uses_casefolded_name_order_to_break_a_tie() -> None:
    # Plain string order would pick "a"; the casefolded comparison picks "B".
    bottleneck = profiling.bottleneck_from_named_timings({"a": 5.0, "B": 5.0}, kind="stage")

    assert bottleneck is not None
    assert (bottleneck.name, bottleneck.duration_ms) == ("B", 5.0)


def test_bottleneck_helpers_return_none_without_measurements() -> None:
    assert profiling.bottleneck_from_named_timings({}, kind="stage") is None
    assert profiling.bottleneck_from_phase_timings([], kind="analyzer-phase") is None


def test_profiling_log_path_is_none_when_the_cache_is_unusable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(profiling.cache_module, "get_cache_dir_or_none", lambda: None)

    assert profiling.profiling_log_path() is None


def test_profiling_is_enabled_only_by_a_truthy_environment_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SATTLINT_PROFILE", raising=False)
    monkeypatch.delenv("SATTLINT_PROFILE_ANALYZERS", raising=False)

    assert profiling.is_profiling_enabled() is False

    monkeypatch.setenv("SATTLINT_PROFILE", " YES ")

    assert profiling.is_profiling_enabled() is True


def test_create_profiler_returns_a_noop_recorder_until_profiling_is_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SATTLINT_PROFILE", raising=False)
    monkeypatch.delenv("SATTLINT_PROFILE_ANALYZERS", raising=False)

    assert profiling.create_profiler().enabled is False

    monkeypatch.setenv("SATTLINT_PROFILE", "1")

    assert profiling.create_profiler().enabled is True


def test_disabled_recorder_emit_is_a_no_op() -> None:
    profiling.ProfileRecorder(None).emit(operation="analyze", target_name="TargetA", duration_ms=1.0)


def test_recorder_enabled_tracks_whether_a_log_path_is_configured(tmp_path: Path) -> None:
    assert profiling.ProfileRecorder(None).enabled is False
    assert profiling.ProfileRecorder(tmp_path / "profile.jsonl").enabled is True


def test_owner_only_mode_leaves_a_missing_path_to_its_creator(tmp_path: Path) -> None:
    missing = tmp_path / "not" / "created"

    profiling._ensure_owner_only_mode(missing, 0o700)

    assert not missing.exists()


@pytest.mark.skipif(os.name != "posix", reason="requires a character device path")
def test_profile_log_open_rejects_a_non_regular_file() -> None:
    assert profiling._open_profile_log(Path("/dev/null")) is None


class _UnreadableFstatOs:
    """Delegates to ``os`` but fails the descriptor inspection."""

    def __getattr__(self, name: str) -> object:
        return getattr(os, name)

    def fstat(self, _fd: int) -> os.stat_result:
        raise OSError("fstat failed")


def test_profile_log_open_closes_the_handle_it_cannot_inspect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Only the profiler's view of ``os`` fails: pytest's capture layer also
    # calls ``os.fstat``, so replacing the real module attribute would break it.
    monkeypatch.setattr(profiling, "os", _UnreadableFstatOs())
    log_path = tmp_path / "profile.jsonl"

    assert profiling._open_profile_log(log_path) is None
    assert log_path.exists()


def _read_events(path: Path) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parsed: object = json.loads(line)
        assert _mapping(parsed)
        events.append(parsed)
    return events


def _mapping(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def _picture() -> BasePicture:
    return BasePicture(
        header=ModuleHeader(name="Target", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        modulecode=None,
        moduledef=None,
    )


def test_cancelled_event_records_cancellation_instead_of_success(tmp_path: Path) -> None:
    log_path = tmp_path / "profile" / "profile.jsonl"
    recorder = profiling.ProfileRecorder(log_path)

    recorder.emit(
        operation="analyze",
        target_name="TargetA",
        duration_ms=1.5,
        success=True,
        cancelled=True,
    )

    event = _read_events(log_path)[0]
    assert event["cancelled"] is True
    assert "success" not in event


def test_event_without_payload_or_success_omits_both_fields(tmp_path: Path) -> None:
    log_path = tmp_path / "profile" / "profile.jsonl"
    recorder = profiling.ProfileRecorder(log_path)

    recorder.emit(operation="load", target_name="TargetA", duration_ms=2.0)

    event = _read_events(log_path)[0]
    assert "success" not in event
    assert "payload" not in event


def test_completed_event_records_its_success(tmp_path: Path) -> None:
    log_path = tmp_path / "profile" / "profile.jsonl"
    recorder = profiling.ProfileRecorder(log_path)

    recorder.emit(operation="analyze", target_name="TargetA", duration_ms=1.0, success=False)

    assert _read_events(log_path)[0]["success"] is False


def test_event_whose_payload_cannot_be_serialized_is_dropped(tmp_path: Path) -> None:
    log_path = tmp_path / "profile" / "profile.jsonl"
    recorder = profiling.ProfileRecorder(log_path)
    mixed_keys = cast(Mapping[str, object], {1: "one", "two": 2})

    recorder.emit(operation="analyze", target_name="TargetA", duration_ms=1.0, payload=mixed_keys)

    assert not log_path.exists()


def test_event_whose_parent_cannot_be_created_is_dropped(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    recorder = profiling.ProfileRecorder(blocker / "profile" / "profile.jsonl")

    recorder.emit(operation="analyze", target_name="TargetA", duration_ms=1.0)

    assert blocker.read_text(encoding="utf-8") == "not a directory"


def test_rotation_failure_truncates_the_log_instead_of_renaming(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(profiling, "PROFILE_LOG_MAX_BYTES", 700)
    log_path = tmp_path / "profile" / "profile.jsonl"
    recorder = profiling.ProfileRecorder(log_path)

    def failing_replace(_source: object, _target: object) -> None:
        raise OSError("rename denied")

    monkeypatch.setattr(profiling.os, "replace", failing_replace)

    for index in range(30):
        recorder.emit(
            operation="analyze",
            target_name=f"Target{index}",
            duration_ms=1.0,
            payload={"padding": "x" * 80},
        )

    assert not log_path.with_name("profile.jsonl.1").exists()
    assert log_path.stat().st_size <= 700
    assert _read_events(log_path)[-1]["target_name"] == "Target29"


def test_rotation_without_a_path_is_a_no_op() -> None:
    profiling.ProfileRecorder(None)._rotate_log()


def test_event_is_dropped_when_the_rotated_log_cannot_be_reopened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(profiling, "PROFILE_LOG_MAX_BYTES", 700)
    log_path = tmp_path / "profile" / "profile.jsonl"
    recorder = profiling.ProfileRecorder(log_path)
    for index in range(20):
        recorder.emit(operation="analyze", target_name=f"Before{index}", duration_ms=1.0, payload={"p": "x" * 80})
    existing = log_path.read_bytes()

    real_open = profiling._open_profile_log
    opens: list[int] = []

    def flaky_open(path: Path) -> int | None:
        opens.append(1)
        if len(opens) == 2:
            return None
        return real_open(path)

    monkeypatch.setattr(profiling, "_open_profile_log", flaky_open)

    recorder.emit(operation="analyze", target_name="Dropped", duration_ms=1.0, payload={"p": "x" * 80})

    assert len(opens) == 2
    assert not log_path.exists()
    assert log_path.with_name("profile.jsonl.1").read_bytes() == existing


# ---------------------------------------------------------------------------
# timings.py
# ---------------------------------------------------------------------------


def test_named_timings_lookup_reports_a_missing_name() -> None:
    timings = NamedTimings.of({"collect": 1.5, "report": 2.5})

    assert timings["report"] == 2.5
    assert timings.to_dict() == {"collect": 1.5, "report": 2.5}
    assert list(timings) == ["collect", "report"]
    assert len(timings) == 2
    with pytest.raises(KeyError, match="missing"):
        _ = timings["missing"]


def test_timing_payloads_omit_an_absent_analyzer_key() -> None:
    assert PhaseTiming(phase="scan", duration_ms=1.5).to_dict() == {"phase": "scan", "duration_ms": 1.5}

    without_key = TimingBottleneck(kind="analyzer", name="scan", duration_ms=1.0)
    assert without_key.to_dict() == {"kind": "analyzer", "name": "scan", "duration_ms": 1.0}

    with_key = TimingBottleneck(kind="analyzer", name="scan", duration_ms=1.0, analyzer_key="variables")
    assert with_key.to_dict()["analyzer_key"] == "variables"


# ---------------------------------------------------------------------------
# progress.py
# ---------------------------------------------------------------------------


def _progress_document(fields: Mapping[str, object]) -> str:
    payload: dict[str, object] = {
        "record_type": "progress",
        "schema_version": 1,
        "phase": "analyzing",
        **fields,
    }
    return PROGRESS_PREFIX + json.dumps(payload)


def test_progress_integer_fields_reject_bools_and_clamp_negatives() -> None:
    event = parse_progress_line(_progress_document({"target_total": True, "analyzer_total": -2, "target_index": "3"}))

    assert event is not None
    assert (event.target_total, event.analyzer_total, event.target_index) == (0, 0, 0)


def test_progress_integer_fields_keep_real_counts() -> None:
    event = parse_progress_line(_progress_document({"target_total": 4, "target_index": 1}))

    assert event is not None
    assert (event.target_total, event.target_index) == (4, 1)


# ---------------------------------------------------------------------------
# origin.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("origin_file", "origin_lib", "root_file", "root_lib", "expected"),
    [
        (None, "Library", "Main.s", "Library", True),
        ("Other/Main.s", None, "Main.s", "Library", True),
        ("Other/Main.s", "Library", None, "Library", True),
        (None, None, None, None, True),
        ("Main.x", "Library", "Main.s", "Library", False),
        ("Other/Main.s", "Other", "Main.s", "Library", False),
    ],
)
def test_origin_is_root_owned_unless_both_sides_name_a_different_artifact(
    origin_file: str | None,
    origin_lib: str | None,
    root_file: str | None,
    root_lib: str | None,
    expected: bool,
) -> None:
    assert (
        is_root_origin(
            origin_file,
            origin_lib,
            root_origin_file=root_file,
            root_origin_library=root_lib,
        )
        is expected
    )


# ---------------------------------------------------------------------------
# terminal.py
# ---------------------------------------------------------------------------


def test_default_windows_clear_uses_the_replaceable_module_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(terminal, "clear_windows_console", lambda: calls.append("clear"))

    terminal._default_clear_windows_console()

    assert calls == ["clear"]


# ---------------------------------------------------------------------------
# interaction.py
# ---------------------------------------------------------------------------


def test_quit_app_honors_an_explicit_clear_screen_hook() -> None:
    calls: list[str] = []

    with pytest.raises(interaction.QuitAppError):
        interaction.quit_app(clear_screen_fn=lambda: calls.append("clear"))

    assert calls == ["clear"]


def test_quit_app_defaults_to_the_terminal_clear_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(interaction.terminal_module, "clear_screen", lambda: calls.append("clear"))

    with pytest.raises(interaction.QuitAppError):
        interaction.quit_app()

    assert calls == ["clear"]


def test_confirm_accepts_the_documented_yes_spellings(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = iter(["y", " YES ", "no", ""])
    prompts: list[str] = []
    monkeypatch.setattr(builtins, "input", lambda prompt="": prompts.append(prompt) or next(responses))

    assert [interaction.confirm("Continue") for _ in range(4)] == [True, True, False, False]
    assert prompts == ["Continue [y/N]: "] * 4


def test_prompt_returns_the_default_for_empty_input(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = iter(["", "  custom  "])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(responses))

    assert interaction.prompt("Output", "report.docx") == "report.docx"
    assert interaction.prompt("Name") == "custom"


# ---------------------------------------------------------------------------
# ast_tools.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tail_value", "expected"),
    [
        (5, []),
        (True, []),
        ("BoundName", [VarRef(name="BoundName")]),
        (LitStringTail(keyword="LitString", text="Quoted"), []),
    ],
)
def test_variable_tails_only_yield_a_reference_when_they_bind_a_name(
    tail_value: str | bool | int | float | LitStringTail,
    expected: list[VarRef],
) -> None:
    tail = VarTail(direction="in", value=tail_value)

    assert list(iter_variable_refs(tail)) == expected


# ---------------------------------------------------------------------------
# call_signatures.py
# ---------------------------------------------------------------------------


def _sample_parameter() -> CallParameter:
    signature = resolve_call_signature("abs")

    assert signature is not None
    return signature.parameters[0]


@pytest.mark.parametrize(
    ("name", "datatype", "expected"),
    [
        ("Status", "integer", "status"),
        ("DebugStatus", "integer", "status"),
        ("RunStatus", "integer", "status"),
        ("Handshake", "AsyncOperation", "async-operation"),
        ("AsyncOperation", "integer", "async-operation"),
        ("Count", "integer", None),
    ],
)
def test_parameter_channel_kind_uses_status_names_and_async_operations(
    name: str,
    datatype: str,
    expected: str | None,
) -> None:
    parameter = CallParameter(replace(_sample_parameter().builtin, name=name, datatype=datatype))

    assert parameter.channel_kind == expected


def test_status_channel_requires_an_output_direction() -> None:
    base = _sample_parameter().builtin

    assert CallParameter(replace(base, name="Status", direction="out")).is_status_channel is True
    assert CallParameter(replace(base, name="Status", direction="in")).is_status_channel is False
    assert CallParameter(replace(base, name="Count", direction="out")).is_status_channel is False


def test_call_signature_exposes_the_builtin_name() -> None:
    signature = resolve_call_signature("abs")

    assert signature is not None
    assert signature.name == signature.builtin.name
    assert signature.name


def test_resolving_a_missing_call_name_returns_none() -> None:
    assert resolve_call_signature(None) is None
    assert resolve_call_signature("") is None
    assert resolve_call_signature("NoSuchBuiltin_") is None


# ---------------------------------------------------------------------------
# memory.py
# ---------------------------------------------------------------------------


def _reset_trim_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory_module, "_trim_resolved", False)
    monkeypatch.setattr(memory_module, "_trim_function", None)


def test_malloc_trim_is_absent_off_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    _reset_trim_resolution(monkeypatch)
    monkeypatch.setattr(memory_module.sys, "platform", "win32")

    assert memory_module._malloc_trim_fn() is None


def test_current_rss_is_unknown_off_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory_module.sys, "platform", "darwin")

    assert memory_module.current_rss_bytes() is None


# ---------------------------------------------------------------------------
# syntax.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "code", "deps", "graphics", "code_candidates", "deps_candidates"),
    [
        (syntax.CodeMode.OFFICIAL, ".x", ".z", ".y", (".x",), (".z",)),
        (syntax.CodeMode.DRAFT, ".s", ".l", ".g", (".s", ".x"), (".l", ".z")),
    ],
)
def test_code_mode_extensions_and_fallbacks(
    mode: syntax.CodeMode,
    code: str,
    deps: str,
    graphics: str,
    code_candidates: tuple[str, ...],
    deps_candidates: tuple[str, ...],
) -> None:
    assert syntax.code_ext(mode) == code
    assert syntax.deps_ext(mode) == deps
    assert syntax.graphics_ext(mode) == graphics
    assert syntax.code_ext_candidates(mode) == code_candidates
    assert syntax.deps_ext_candidates(mode) == deps_candidates


@pytest.mark.parametrize(
    ("raw_mode", "expected"),
    [
        (None, None),
        ("", None),
        ("   ", None),
        (syntax.CodeMode.DRAFT, syntax.CodeMode.DRAFT),
        ("DRAFT", syntax.CodeMode.DRAFT),
        (" official ", syntax.CodeMode.OFFICIAL),
    ],
)
def test_normalize_code_mode_accepts_only_known_modes(
    raw_mode: syntax.CodeMode | str | None,
    expected: syntax.CodeMode | None,
) -> None:
    assert syntax.normalize_code_mode(raw_mode) is expected


def test_parse_source_text_forwards_options_validates_and_returns_the_picture() -> None:
    picture = _picture()
    calls: dict[str, object] = {}
    validated: list[BasePicture] = []

    def parse(src: str, **options: object) -> BasePicture:
        calls["src"] = src
        calls.update(options)
        return picture

    result = syntax.parse_source_text(
        "source",
        parser=None,
        transformer=None,
        debug=None,
        parser_core_parse_source_text_fn=parse,
        validate_transformed_basepicture_fn=validated.append,
    )

    assert result is picture
    assert calls == {"src": "source", "parser": None, "transformer": None, "debug": None}
    assert validated == [picture]


def test_parse_source_file_forwards_options_validates_and_returns_the_picture(tmp_path: Path) -> None:
    picture = _picture()
    calls: dict[str, object] = {}
    validated: list[BasePicture] = []

    def parse(code_path: Path, **options: object) -> BasePicture:
        calls["path"] = code_path
        calls.update(options)
        return picture

    code_path = tmp_path / "Program.s"

    result = syntax.parse_source_file(
        code_path,
        parser=None,
        transformer=None,
        debug=None,
        parser_core_parse_source_file_fn=parse,
        validate_transformed_basepicture_fn=validated.append,
    )

    assert result is picture
    assert calls == {"path": code_path, "parser": None, "transformer": None, "debug": None}
    assert validated == [picture]


class _PositionedError(Exception):
    def __init__(self, message: str, line: int | None = None, column: int | None = None) -> None:
        super().__init__(message)
        self.line = line
        self.column = column


def test_extract_error_position_reads_a_wrapped_visit_error() -> None:
    wrapped = _PositionedError("bad transform", 7, 3)
    visit_error = VisitError("rule", object(), wrapped)

    assert syntax.extract_error_position(visit_error) == (7, 3)


def test_extract_error_position_reads_a_directly_positioned_exception() -> None:
    assert syntax.extract_error_position(_PositionedError("direct", 2, 9)) == (2, 9)


def _constant_source(_path: Path) -> str:
    return "source"


class _PositionedRuntimeError(RuntimeError):
    def __init__(self, message: str, line: int, column: int) -> None:
        super().__init__(message)
        self.line = line
        self.column = column


def _raised_parse(exception: Exception) -> Callable[..., BasePicture]:
    def parse(_src: str, **_options: object) -> BasePicture:
        raise exception

    return parse


def test_transform_failure_reports_the_wrapped_error_position(tmp_path: Path) -> None:
    wrapped = _PositionedError("bad transform", 7, 3)

    result = syntax.validate_single_file_syntax(
        tmp_path / "Program.s",
        source_text_for_parse_fn=_constant_source,
        parser_core_parse_source_text_fn=_raised_parse(VisitError("rule", object(), wrapped)),
    )

    assert result.ok is False
    assert result.stage == "transform"
    assert result.message == "bad transform"
    assert (result.line, result.column) == (7, 3)


@pytest.mark.parametrize(
    ("exception", "expected_stage"),
    [
        (ValueError("bad value"), "validation"),
        (_PositionedRuntimeError("positioned runtime", 4, 2), "parse"),
    ],
)
def test_parse_time_exceptions_choose_a_stage_from_the_reported_position(
    tmp_path: Path,
    exception: Exception,
    expected_stage: str,
) -> None:
    result = syntax.validate_single_file_syntax(
        tmp_path / "Program.s",
        source_text_for_parse_fn=_constant_source,
        parser_core_parse_source_text_fn=_raised_parse(exception),
    )

    assert result.ok is False
    assert result.stage == expected_stage
    assert result.message == str(exception)


def test_unexpected_parse_exception_without_a_position_is_reraised(tmp_path: Path) -> None:
    with pytest.raises(KeyError, match="boom"):
        syntax.validate_single_file_syntax(
            tmp_path / "Program.s",
            source_text_for_parse_fn=_constant_source,
            parser_core_parse_source_text_fn=_raised_parse(KeyError("boom")),
        )


def test_unexpected_parse_exception_with_a_position_is_reported(tmp_path: Path) -> None:
    result = syntax.validate_single_file_syntax(
        tmp_path / "Program.s",
        source_text_for_parse_fn=_constant_source,
        parser_core_parse_source_text_fn=_raised_parse(_PositionedError("unexpected", 5, 1)),
    )

    assert result.ok is False
    assert result.stage == "parse"
    assert result.message == "unexpected"
    assert (result.line, result.column) == (5, 1)


def test_graphics_target_without_a_paired_source_skips_path_checks(tmp_path: Path) -> None:
    graphics_path = tmp_path / "Program.g"
    graphics_result = GraphicsValidationResult(
        messages=(GraphicsMessage(severity="error", message="bad graphics", line=2, column=4),)
    )
    loaded: list[Path] = []

    result = syntax.validate_single_file_syntax(
        graphics_path,
        validate_graphics_file_fn=lambda _path: graphics_result,
        graphics_source_context_path_fn=lambda _path: None,
        load_picture_display_source_context_fn=lambda path: loaded.append(path) or None,
    )

    assert result.ok is False
    assert result.stage == "graphics"
    assert (result.message, result.line, result.column) == ("bad graphics", 2, 4)
    assert result.warnings == ()
    assert loaded == []


def test_graphics_target_with_a_parsed_pair_runs_path_checks(tmp_path: Path) -> None:
    graphics_path = tmp_path / "Program.g"
    graphics_result = GraphicsValidationResult(
        messages=(GraphicsMessage(severity="warning", message="graphics note", line=1, column=1),)
    )
    basepic = _picture()
    seen: dict[str, object] = {}

    def correlate(
        _basepic: BasePicture,
        records: tuple[PictureDisplayRecord, ...],
    ) -> tuple[PictureDisplayOccurrence, ...]:
        seen["records"] = records
        return ()

    def path_warnings(
        _basepic: BasePicture,
        _occurrences: tuple[PictureDisplayOccurrence, ...],
        *,
        capacities: StringCapacities,
    ) -> tuple[ValidationNotice, ...]:
        seen["capacities"] = capacities
        return (ValidationNotice(message="path warning"),)

    result = syntax.validate_single_file_syntax(
        graphics_path,
        validate_graphics_file_fn=lambda _path: graphics_result,
        graphics_source_context_path_fn=lambda _path: tmp_path / "Program.s",
        load_picture_display_source_context_fn=lambda _path: basepic,
        correlate_picture_display_records_fn=correlate,
        picture_display_path_warnings_fn=path_warnings,
    )

    assert result.ok is True
    assert result.stage == "ok"
    assert result.warnings == ("path warning", "graphics note")
    assert seen["records"] == ()
    assert seen["capacities"] is STANDARD_STRING_CAPACITIES

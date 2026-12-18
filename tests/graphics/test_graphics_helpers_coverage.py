"""Graphics attachment timing and source-context loading outcomes."""

from __future__ import annotations

from pathlib import Path

import pytest
from sattline_parser.models.ast_model import BasePicture, GraphObject, ModuleDef, ModuleHeader

from sattlint.config.string_capacities import STANDARD_STRING_CAPACITIES
from sattlint.graphics import graphics_context_helpers as context_helpers_module
from sattlint.graphics import graphics_helpers as graphics_helpers_module
from sattlint.graphics.graphics_context_helpers import (
    graphics_source_context_path,
    load_picture_display_source_context,
)
from sattlint.graphics.graphics_helpers import attach_graphics_companion
from sattlint.graphics.validation import GraphicsValidationResult
from sattlint.models.project_graph import EMPTY_GRAPHICS_ATTACHMENTS, ProjectGraph
from sattlint.parser_api import (
    GraphicsCompositeRecord,
    GraphicsMessage,
    GraphicsModel,
    GraphicsPictureDisplayRecord,
)

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "sample_sattline_files"


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def _base_picture() -> BasePicture:
    return BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(),
    )


def _graphics_model() -> GraphicsModel:
    return GraphicsModel(
        messages=(GraphicsMessage(severity="warning", message="stray token", line=3, column=2, length=1),)
    )


def test_attachment_without_a_companion_is_empty() -> None:
    graph = ProjectGraph()

    attachments = attach_graphics_companion(
        _base_picture(),
        graphics=None,
        companion_path=None,
        code_path=Path("/workspace/Root.s"),
        graph=graph,
        owner_name="Root",
        capacities=STANDARD_STRING_CAPACITIES,
    )

    assert attachments is EMPTY_GRAPHICS_ATTACHMENTS
    assert graph.diagnostics.warnings == []


def test_draft_body_records_timings_path_warnings_and_parser_messages() -> None:
    graph = ProjectGraph()
    timings: list[tuple[str, str, float]] = []
    statuses: list[str] = []

    attachments = attach_graphics_companion(
        _base_picture(),
        graphics=_graphics_model(),
        companion_path=Path("/workspace/Root.g"),
        code_path=Path("/workspace/Root.s"),
        graph=graph,
        owner_name="Root",
        capacities=STANDARD_STRING_CAPACITIES,
        timing_sink=lambda owner, phase, _elapsed: timings.append((owner, phase, 0.0)),
        status_callback=statuses.append,
    )

    assert [phase for _owner, phase, _elapsed in timings] == [
        "validate-graphics-file",
        "correlate-composites",
        "correlate-picture-display",
        "picture-display-warnings",
    ]
    assert {owner for owner, _phase, _elapsed in timings} == {"Root"}
    assert statuses == ["computing picture display path warnings"]
    assert attachments.picture_display_diagnostics_computed is True
    assert graph.diagnostics.warnings == ["Root: graphics validation warning: stray token"]


def test_draft_body_without_a_status_callback_still_computes_path_warnings() -> None:
    graph = ProjectGraph()

    attachments = attach_graphics_companion(
        _base_picture(),
        graphics=_graphics_model(),
        companion_path=Path("/workspace/Root.g"),
        code_path=Path("/workspace/Root.s"),
        graph=graph,
        owner_name="Root",
        capacities=STANDARD_STRING_CAPACITIES,
    )

    assert attachments.picture_display_diagnostics_computed is True
    assert attachments.picture_display_diagnostics == ()


def test_official_body_skips_path_warning_computation() -> None:
    graph = ProjectGraph()
    statuses: list[str] = []

    attachments = attach_graphics_companion(
        _base_picture(),
        graphics=_graphics_model(),
        companion_path=Path("/workspace/Root.y"),
        code_path=Path("/workspace/Root.x"),
        graph=graph,
        owner_name="Root",
        capacities=STANDARD_STRING_CAPACITIES,
        status_callback=statuses.append,
    )

    assert attachments.picture_display_diagnostics_computed is False
    assert attachments.picture_display_diagnostics == ()
    assert statuses == []
    assert graph.diagnostics.warnings == ["Root: graphics validation warning: stray token"]


def test_non_graphics_suffix_has_no_source_context(tmp_path: Path) -> None:
    notes = tmp_path / "Notes.txt"
    notes.write_text("notes", encoding="utf-8")

    assert graphics_source_context_path(notes) is None


def test_source_context_loads_a_parseable_body() -> None:
    base_picture = load_picture_display_source_context(FIXTURE_DIR / "EnableExpr.s")

    assert base_picture is not None
    assert base_picture.header.name == "BasePicture"


def test_source_context_returns_none_when_the_body_cannot_be_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_path = tmp_path / "Root.s"
    reached: list[Path] = []

    def _fail_read(path: Path) -> str:
        reached.append(path)
        raise OSError("unreadable body")

    monkeypatch.setattr(context_helpers_module, "source_text_for_parse", _fail_read)

    assert load_picture_display_source_context(source_path) is None
    assert reached == [source_path]


def test_picture_display_path_warnings_wraps_an_empty_occurrence_set() -> None:
    notices = context_helpers_module.picture_display_path_warnings(
        _base_picture(),
        (),
        capacities=STANDARD_STRING_CAPACITIES,
    )

    assert notices == ()


def test_graphics_validation_result_partitions_errors_and_warnings() -> None:
    result = GraphicsValidationResult(
        messages=(
            GraphicsMessage(severity="error", message="bad", line=1, column=1, length=1),
            GraphicsMessage(severity="warning", message="odd", line=2, column=1, length=1),
        )
    )

    assert [message.message for message in result.errors] == ["bad"]
    assert [message.message for message in result.warnings] == ["odd"]


def test_attachment_collects_placeholders_once_for_both_correlations(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def counting_collect(_base_picture: BasePicture, *, graph: object) -> tuple[object, ...]:
        del graph
        calls.append("collect")
        return ()

    monkeypatch.setattr(graphics_helpers_module, "collect_concrete_composite_placeholders", counting_collect)
    base_picture = BasePicture(
        header=_header("Root"),
        name="Root",
        moduledef=ModuleDef(graph_objects=[GraphObject("CompositeObject")]),
    )
    model = GraphicsModel(
        composite_records=(GraphicsCompositeRecord(record_index=1, family_code="5", start_line=1, end_line=2),),
        picture_display_records=(GraphicsPictureDisplayRecord(record_index=2, start_line=3, end_line=4, path_rows=()),),
    )
    graph = ProjectGraph()

    attachments = attach_graphics_companion(
        base_picture,
        graphics=model,
        companion_path=Path("/workspace/Root.g"),
        code_path=Path("/workspace/Root.s"),
        graph=graph,
        owner_name="Root",
        capacities=STANDARD_STRING_CAPACITIES,
    )

    assert calls == ["collect"]
    assert attachments.composite_occurrences == ()
    assert attachments.picture_display_occurrences == ()
    assert graph.diagnostics.warnings == []

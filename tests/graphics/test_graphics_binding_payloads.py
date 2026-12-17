"""Variable-binding payload normalization in the graphics validation seam."""

from pathlib import Path

from sattline_parser.project import GraphicsPayloadPosition, GraphicsPayloadPositionMap

from sattlint.graphics.validation import validate_graphics_file, validate_graphics_model
from sattlint.parser_api import (
    GraphicsBinding,
    GraphicsFieldBinding,
    GraphicsModel,
    GraphicsPictureDisplayRecord,
    SourceSpan,
    VarRef,
)

_BINDING_SPAN = SourceSpan(start=4, end=7, line=2, column=5)
_PAYLOAD_SPAN = SourceSpan(start=9, end=12, line=2, column=10)

#: Smallest companion a real parse accepts: one header row and one ``Var`` row.
_GRAPHICS_FILE_TEXT = '" Syntax version 2.23 "\n Var  True  6 Speed\n'


def _normalized(binding: GraphicsBinding, tmp_path: Path) -> GraphicsBinding:
    result = validate_graphics_model(GraphicsModel(bindings=(binding,)), tmp_path / "Root.g")
    (normalized,) = result.bindings
    return normalized


def test_graphics_file_var_binding_becomes_a_reference_with_the_parsed_span(tmp_path: Path) -> None:
    graphics_path = tmp_path / "Root.g"
    graphics_path.write_text(_GRAPHICS_FILE_TEXT, encoding="utf-8", newline="\n")

    result = validate_graphics_file(graphics_path)
    (binding,) = result.bindings
    value = binding.value

    assert isinstance(value, VarRef)
    assert value.name == "Speed"
    assert value.span is not None
    assert value.span == binding.span
    assert _GRAPHICS_FILE_TEXT[value.span.start : value.span.end] == "Speed"


def test_var_payload_without_a_span_uses_the_binding_span(tmp_path: Path) -> None:
    """The parser always reports a payload span for a ``var`` binding.

    This hand-built payload pins the fallback for a caller that supplies one
    without a span, which no companion source can express.
    """
    binding = GraphicsBinding(kind="var", raw_text="Speed", value={"var_name": "Speed"}, span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert isinstance(value, VarRef)
    assert value.span == _BINDING_SPAN


def test_payload_with_a_non_string_var_name_is_left_untouched(tmp_path: Path) -> None:
    """The parser writes a string name for every ``var`` row, so this shape is hand-built."""
    payload = {"var_name": 7, "span": _PAYLOAD_SPAN}
    binding = GraphicsBinding(kind="var", raw_text="7", value=payload, span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert value == payload


def test_payload_with_a_non_span_span_is_left_untouched(tmp_path: Path) -> None:
    """The parser reports a ``SourceSpan`` or nothing, so this shape is hand-built."""
    payload = {"var_name": "Speed", "span": "line 2"}
    binding = GraphicsBinding(kind="var", raw_text="Speed", value=payload, span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert value == payload


def test_payload_without_a_var_name_is_left_untouched(tmp_path: Path) -> None:
    """A parsed ``var`` payload always carries the name it bound, so this shape is hand-built."""
    payload = {"span": _PAYLOAD_SPAN}
    binding = GraphicsBinding(kind="var", raw_text="", value=payload, span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert value == payload


def test_empty_var_name_is_left_untouched(tmp_path: Path) -> None:
    """An empty ``Var`` row produces no binding, so this payload cannot come from source."""
    payload = {"var_name": "", "span": _PAYLOAD_SPAN}
    binding = GraphicsBinding(kind="var", raw_text="", value=payload, span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert value == payload


def test_non_mapping_value_is_left_untouched(tmp_path: Path) -> None:
    """A computed expression arrives typed, or as raw text when it fails to parse."""
    binding = GraphicsBinding(kind="expr", raw_text="Speed + 1", value="Speed + 1", span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert value == "Speed + 1"


def test_var_payload_with_a_none_span_uses_the_binding_span(tmp_path: Path) -> None:
    """An explicit None span falls back to the binding rather than dropping the reference.

    The parser never writes a None span, so this shape is hand-built.
    """
    binding = GraphicsBinding(
        kind="var",
        raw_text="Speed",
        value={"var_name": "Speed", "span": None},
        span=_BINDING_SPAN,
    )

    value = _normalized(binding, tmp_path).value

    assert isinstance(value, VarRef)
    assert value.span == _BINDING_SPAN


def test_record_field_binding_is_projected_when_not_in_the_top_level_list(tmp_path: Path) -> None:
    field = GraphicsFieldBinding(
        kind="var",
        written_kind="Var",
        stored_value="True",
        declared_length=4,
        payload="Flag",
        raw_text="Var True 4 Flag",
        line=2,
        column=1,
        span=SourceSpan(start=10, end=14, line=2, column=1),
    )
    record = GraphicsPictureDisplayRecord(
        record_index=1,
        start_line=2,
        end_line=3,
        path_rows=(),
        enable=field,
    )

    result = validate_graphics_model(
        GraphicsModel(picture_display_records=(record,)),
        tmp_path / "Root.g",
    )

    (binding,) = result.bindings
    assert binding.kind == "var"
    assert binding.raw_text == "Flag"
    assert isinstance(binding.value, VarRef)
    assert binding.value.name == "Flag"
    assert binding.value.span == binding.span


def test_uncertain_and_unparsed_graphics_bindings_produce_warnings(tmp_path: Path) -> None:
    span = SourceSpan(start=0, end=3, line=2, column=1)
    result = validate_graphics_model(
        GraphicsModel(
            bindings=(
                GraphicsBinding(
                    kind="lit",
                    raw_text="bad",
                    value=None,
                    expected_datatype="integer",
                    parsed_value=None,
                    span=span,
                ),
            ),
            inspection_bindings=(
                GraphicsBinding(
                    kind="var",
                    raw_text="Stray",
                    value={"var_name": "Stray"},
                    span=span,
                ),
            ),
        ),
        tmp_path / "Root.g",
    )

    warnings = [message.message for message in result.warnings]
    assert "Graphics literal 'bad' could not be parsed as integer" in warnings
    assert any("outside modelled records" in message for message in warnings)
    assert len(result.uncertain_bindings) == 1
    assert result.bindings[0].raw_text == "bad"


def test_var_payload_without_span_uses_position_map_span(tmp_path: Path) -> None:
    positions = tuple(GraphicsPayloadPosition(offset=20 + index, line=3, column=5 + index) for index in range(4))
    position_map = GraphicsPayloadPositionMap(
        normalized_text="Flag",
        positions=positions,
        end=GraphicsPayloadPosition(offset=24, line=3, column=9),
    )
    binding = GraphicsBinding(
        kind="var",
        raw_text="Flag",
        value={"var_name": "Flag"},
        span=_BINDING_SPAN,
        position_map=position_map,
    )

    value = _normalized(binding, tmp_path).value

    assert isinstance(value, VarRef)
    assert value.span == SourceSpan(start=20, end=24, line=3, column=5)


def test_empty_record_field_binding_and_duplicate_binding_are_skipped(tmp_path: Path) -> None:
    empty_field = GraphicsFieldBinding(
        kind="var",
        written_kind="Var",
        stored_value="True",
        declared_length=0,
        payload="",
        raw_text="Var True 0",
        line=2,
        column=1,
        span=SourceSpan(start=10, end=10, line=2, column=1),
    )
    record = GraphicsPictureDisplayRecord(
        record_index=1,
        start_line=2,
        end_line=3,
        path_rows=(),
        zoom_binding=empty_field,
    )
    span = SourceSpan(start=0, end=4, line=2, column=1)
    duplicate = GraphicsBinding(kind="var", raw_text="Flag", value={"var_name": "Flag"}, span=span)

    result = validate_graphics_model(
        GraphicsModel(
            bindings=(duplicate, duplicate),
            picture_display_records=(record,),
        ),
        tmp_path / "Root.g",
    )

    assert len(result.bindings) == 1
    assert result.bindings[0].raw_text == "Flag"

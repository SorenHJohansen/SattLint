"""Variable-binding payload normalization in the graphics validation seam."""

from pathlib import Path

from sattlint.graphics.validation import validate_graphics_file, validate_graphics_model
from sattlint.parser_api import GraphicsBinding, GraphicsModel, SourceSpan, VarRef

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

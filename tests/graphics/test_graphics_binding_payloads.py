"""Variable-binding payload normalization in the graphics validation seam."""

from pathlib import Path

from sattlint.graphics.validation import validate_graphics_model
from sattlint.parser_api import GraphicsBinding, GraphicsModel, SourceSpan, VarRef

_BINDING_SPAN = SourceSpan(start=4, end=7, line=2, column=5)
_PAYLOAD_SPAN = SourceSpan(start=9, end=12, line=2, column=10)


def _normalized(binding: GraphicsBinding, tmp_path: Path) -> GraphicsBinding:
    result = validate_graphics_model(GraphicsModel(bindings=(binding,)), tmp_path / "Root.g")
    (normalized,) = result.bindings
    return normalized


def test_var_payload_becomes_a_reference_with_the_reported_span(tmp_path: Path) -> None:
    binding = GraphicsBinding(
        kind="var",
        raw_text="Speed",
        value={"var_name": "Speed", "span": _PAYLOAD_SPAN},
        span=_BINDING_SPAN,
    )

    value = _normalized(binding, tmp_path).value

    assert isinstance(value, VarRef)
    assert value.name == "Speed"
    assert value.span == _PAYLOAD_SPAN


def test_var_payload_without_a_span_uses_the_binding_span(tmp_path: Path) -> None:
    binding = GraphicsBinding(kind="var", raw_text="Speed", value={"var_name": "Speed"}, span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert isinstance(value, VarRef)
    assert value.span == _BINDING_SPAN


def test_payload_with_a_non_string_var_name_is_left_untouched(tmp_path: Path) -> None:
    payload = {"var_name": 7, "span": _PAYLOAD_SPAN}
    binding = GraphicsBinding(kind="var", raw_text="7", value=payload, span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert value == payload


def test_payload_with_a_non_span_span_is_left_untouched(tmp_path: Path) -> None:
    payload = {"var_name": "Speed", "span": "line 2"}
    binding = GraphicsBinding(kind="var", raw_text="Speed", value=payload, span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert value == payload


def test_payload_without_a_var_name_is_left_untouched(tmp_path: Path) -> None:
    payload = {"span": _PAYLOAD_SPAN}
    binding = GraphicsBinding(kind="var", raw_text="", value=payload, span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert value == payload


def test_empty_var_name_is_left_untouched(tmp_path: Path) -> None:
    payload = {"var_name": "", "span": _PAYLOAD_SPAN}
    binding = GraphicsBinding(kind="var", raw_text="", value=payload, span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert value == payload


def test_non_mapping_value_is_left_untouched(tmp_path: Path) -> None:
    binding = GraphicsBinding(kind="expr", raw_text="Speed + 1", value="Speed + 1", span=_BINDING_SPAN)

    value = _normalized(binding, tmp_path).value

    assert value == "Speed + 1"


def test_var_payload_with_a_none_span_uses_the_binding_span(tmp_path: Path) -> None:
    """An explicit None span falls back to the binding rather than dropping the reference."""
    binding = GraphicsBinding(
        kind="var",
        raw_text="Speed",
        value={"var_name": "Speed", "span": None},
        span=_BINDING_SPAN,
    )

    value = _normalized(binding, tmp_path).value

    assert isinstance(value, VarRef)
    assert value.span == _BINDING_SPAN

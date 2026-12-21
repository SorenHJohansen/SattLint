"""Call signature views build their parameter tuple once."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sattlint.core import call_signatures as call_signatures_module
from sattlint.core.call_signatures import CallParameter, resolve_call_signature


def test_parameters_are_a_stable_tuple_per_signature() -> None:
    signature = resolve_call_signature("abs")

    assert signature is not None
    assert signature.parameters is signature.parameters
    assert signature.parameters[0].direction == "in"


def test_parameter_direction_predicates_cover_every_direction() -> None:
    signature = resolve_call_signature("abs")
    assert signature is not None
    base = signature.parameters[0].builtin

    expected = {
        "in": (True, False),
        "in var": (True, False),
        "out": (False, True),
        "inout": (True, True),
    }
    for direction, (reads, writes) in expected.items():
        parameter = CallParameter(replace(base, direction=direction))
        assert parameter.is_input is reads
        assert parameter.is_output is writes


def test_resolved_signature_is_cached_per_resolver(monkeypatch: pytest.MonkeyPatch) -> None:
    first = resolve_call_signature("abs")
    assert first is not None
    assert resolve_call_signature("abs") is first

    calls: list[str] = []

    def _missing(name: str) -> None:
        calls.append(name)
        return None

    with monkeypatch.context() as patch:
        patch.setattr(call_signatures_module, "get_function_signature", _missing)
        assert resolve_call_signature("abs") is None
        assert resolve_call_signature("abs") is None
        assert calls == ["abs"]

    assert resolve_call_signature("abs") is first


def test_call_parameter_exposes_its_builtin_name_and_datatype() -> None:
    signature = resolve_call_signature("abs")
    assert signature is not None
    parameter = signature.parameters[0]

    assert parameter.name == parameter.builtin.name
    assert parameter.datatype == parameter.builtin.datatype

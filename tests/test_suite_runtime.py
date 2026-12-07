"""Guards for the suite-wide runtime policies in `tests/conftest.py`."""

from __future__ import annotations

import pytest

from tests import conftest
from tests.conftest import ui_module_ends


@pytest.mark.parametrize(
    ("current_is_ui", "next_is_ui", "same_module", "expected"),
    [
        pytest.param(False, True, True, False, id="non-ui-test"),
        pytest.param(True, True, True, False, id="inside-the-ui-module"),
        pytest.param(True, True, False, True, id="next-ui-module"),
        pytest.param(True, False, False, True, id="leaving-the-ui-block"),
    ],
)
def test_the_ui_module_ends_only_after_its_last_test(
    current_is_ui: bool,
    next_is_ui: bool,
    same_module: bool,
    expected: bool,
) -> None:
    assert ui_module_ends(current_is_ui, next_is_ui, same_module) is expected


def test_the_collected_graph_is_collected_then_frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(conftest.gc, "collect", lambda: calls.append("collect"))
    monkeypatch.setattr(conftest.gc, "freeze", lambda: calls.append("freeze"))

    conftest.freeze_collected_graph()

    assert calls == ["collect", "freeze"]

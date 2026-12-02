# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Shell startup behavior outside the mounted app: bridge wiring."""

from __future__ import annotations

from typing import Any

import pytest

from sattlint import ui as app_textual
from sattlint.ui import _app_textual_app as app_textual_app_module
from tests.helpers.app_textual_support import typed_cfg


def test_run_textual_shell_runs_without_menu_interaction_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class FakeMainApp:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)

        def call_from_thread(self, callback: Any, request: Any) -> None:
            callback(request)

        def run(self) -> None:
            seen["main-run"] = True

    monkeypatch.setattr(app_textual_app_module, "SattLintTextualApp", FakeMainApp)

    app_textual.run_textual_shell(
        typed_cfg({"debug": False}),
        summarize_targets_fn=lambda _cfg: "",
        save_config_fn=lambda _path, _cfg: None,
        config_path=None,
        quit_app_error=RuntimeError,
    )

    assert seen["main-run"] is True
    assert seen["config_path"] is None

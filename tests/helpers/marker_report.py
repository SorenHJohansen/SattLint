"""Collect-only plugin that records the applied marker policy as JSON.

The marker policy tests enable this plugin with ``-p tests.helpers.marker_report``
and point ``SATTLINT_MARKER_REPORT`` at a temporary file. ``trylast`` makes the
hook observe the markers that ``tests/conftest.py`` applied during collection.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items: list[pytest.Item], config: pytest.Config) -> None:
    del config
    target = os.environ.get("SATTLINT_MARKER_REPORT")
    if not target:
        return
    report = {item.nodeid: sorted({marker.name for marker in item.own_markers}) for item in items}
    Path(target).write_text(json.dumps(report), encoding="utf-8")

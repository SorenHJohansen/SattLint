"""Collect-only plugin that records the applied marker policy as JSON.

The marker policy test enables this plugin with
``-p tests.helpers.marker_report`` and points ``SATTLINT_MARKER_REPORT`` at a
temporary file. One collection is enough: ``pytest_deselected`` records the
items rejected by a ``-m`` expression, and the ``trylast`` collection hook
records the survivors, so the union is the full applied marker map plus the
real selection result.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest


@dataclass(frozen=True)
class MarkerReport:
    """The applied marker map and the node ids one collection selected."""

    markers: Mapping[str, frozenset[str]]
    selected: frozenset[str]


_APPLIED: dict[str, frozenset[str]] = {}


def _record(items: list[pytest.Item]) -> None:
    for item in items:
        _APPLIED[item.nodeid] = frozenset(marker.name for marker in item.own_markers)


def pytest_deselected(items: list[pytest.Item]) -> None:
    """Record items rejected by ``-m`` or ``-k`` before the collection hook."""
    _record(items)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items: list[pytest.Item], config: pytest.Config) -> None:
    del config
    _record(items)
    target = os.environ.get("SATTLINT_MARKER_REPORT")
    if not target:
        return
    payload = {
        "markers": {nodeid: sorted(markers) for nodeid, markers in _APPLIED.items()},
        "selected": sorted(item.nodeid for item in items),
    }
    Path(target).write_text(json.dumps(payload), encoding="utf-8")


def load_report(path: Path) -> MarkerReport:
    """Read the JSON report written by this plugin."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    return MarkerReport(
        markers={nodeid: frozenset(markers) for nodeid, markers in payload["markers"].items()},
        selected=frozenset(payload["selected"]),
    )

# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

"""Late helper coverage tests split from test_reset_contamination_ratchet.py."""

from __future__ import annotations

import logging

import pytest

from sattlint.analyzers.reset_contamination import _reset_path_state as reset_path_state_module
from sattlint.analyzers.reset_contamination._reset_path_state import (
    PathCollectionDebug,
    merge_parallel_branch_results,
)
from sattlint.analyzers.reset_contamination._reset_path_writes import (
    path_covers_write,
    split_var_ref,
)


def test_reset_contamination_helpers_cover_debug_and_parallel_edge_cases(caplog: pytest.LogCaptureFixture) -> None:
    debug = PathCollectionDebug(enabled=True)
    trace_events: list[tuple[str, dict[str, object]]] = []

    def _record_trace(action: str, **data: object) -> None:
        trace_events.append((action, data))

    with caplog.at_level(logging.DEBUG, logger="SattLint"):
        PathCollectionDebug(enabled=False).emit("suppressed")
        PathCollectionDebug(enabled=True, trace_fn=_record_trace).emit("empty-detail")

    assert "reset-contamination empty-detail" in "\n".join(caplog.messages)
    assert trace_events == [("reset-contamination-empty-detail", {})]
    assert reset_path_state_module._merge_reset_states("run", "run") == "run"
    assert reset_path_state_module._merge_reset_states("run", "unknown") == "run"
    assert merge_parallel_branch_results([], debug=debug) == []
    assert split_var_ref("Counter") == ("Counter", "")
    assert path_covers_write({}, ("FLAG", "member")) is False


def test_reset_path_state_helper_covers_unknown_merge_branch() -> None:
    assert reset_path_state_module._merge_reset_states("unknown", "run") == "run"

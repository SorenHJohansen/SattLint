# pyright: reportPrivateUsage=false
"""Operation-count and cache-correctness guards for variable analysis helpers."""

from __future__ import annotations

from collections import defaultdict
from types import SimpleNamespace
from typing import cast

import pytest
from sattline_parser.models.ast_model import ScalarDatatype, Variable

from sattlint.analyzers.variables import VariablesAnalyzer
from sattlint.analyzers.variables import _variables_effect_flow as effect_flow_module
from sattlint.analyzers.variables import _variables_execution as variables_execution_module
from sattlint.analyzers.variables._variables_effect_flow import EffectFlowTracker


def _tracker(edges: dict[tuple[str, ...], set[tuple[str, ...]]] | None = None) -> EffectFlowTracker:
    resolved_edges: dict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set) if edges is None else edges
    return EffectFlowTracker(
        effect_flow_edges=resolved_edges,
        effect_flow_display_names={},
        external_effect_sinks=set(),
        effective_output_keys=set(),
        lookup_global_variable_fn=lambda _name: None,
        get_usage_fn=lambda _variable: None,
        canonical_path_fn=lambda _path, _variable, _field: None,
        record_access_fn=lambda _kind, _path, _context, _ref: None,
    )


def _reference_closure(
    edges: dict[tuple[str, ...], set[tuple[str, ...]]],
    sinks: set[tuple[str, ...]],
) -> set[tuple[str, ...]]:
    incoming: dict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
    for source_key, target_keys in edges.items():
        for target_key in target_keys:
            incoming[target_key].add(source_key)
    effective = set(sinks)
    pending = list(sinks)
    while pending:
        target_key = pending.pop()
        for source_key in incoming.get(target_key, ()):
            if source_key not in effective:
                effective.add(source_key)
                pending.append(source_key)
    return effective


def test_incremental_effective_output_closure_matches_reference_and_resets() -> None:
    edges: dict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
    tracker = _tracker(edges)
    sink = ("ROOT", "SINK")
    tracker.record_effect_flow(("ROOT", "A"), ("ROOT", "B"))
    tracker.record_effect_flow(("ROOT", "B"), sink)
    assert (
        tracker.compute_effective_output_keys({sink})
        == _reference_closure(edges, {sink})
        == {
            ("ROOT", "SINK"),
            ("ROOT", "B"),
            ("ROOT", "A"),
        }
    )

    # Growing the graph after a previous closure must extend it with new
    # predecessors without dropping or re-scanning old reachability.
    tracker.record_effect_flow(("ROOT", "C"), ("ROOT", "A"))
    tracker.record_effect_flow(("ROOT", "C"), ("ROOT", "A"))
    assert len(tracker._edge_log) == 3
    assert (
        tracker.compute_effective_output_keys({sink})
        == _reference_closure(edges, {sink})
        == {
            ("ROOT", "SINK"),
            ("ROOT", "B"),
            ("ROOT", "A"),
            ("ROOT", "C"),
        }
    )

    # A state reset clears cached closure state; stale predecessors must not leak.
    edges.clear()
    tracker.reset_effective_output_cache()
    tracker.record_effect_flow(("ROOT", "X"), ("ROOT", "Y"))
    new_sink = ("ROOT", "Y")
    assert tracker.compute_effective_output_keys({new_sink}) == {("ROOT", "X"), new_sink}
    assert tracker._effective_output_cache == {("ROOT", "X"), new_sink}


def test_folded_declaration_path_is_cached_per_path_list_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracker = _tracker()
    path = ["Root", "Panel"]
    calls: list[str] = []
    real_identifier_key = effect_flow_module.identifier_key

    def counting_identifier_key(value: str) -> str:
        calls.append(value)
        return real_identifier_key(value)

    monkeypatch.setattr(effect_flow_module, "identifier_key", counting_identifier_key)

    keys = [
        tracker.effect_key_for_variable(Variable(name=f"Var{index}", datatype=ScalarDatatype.INTEGER), path)
        for index in range(5)
    ]

    assert keys == [("ROOT", "PANEL", f"VAR{index}") for index in range(5)]
    # Two path segments folded once, then one variable-name key per call.
    assert len(calls) == 2 + 5
    assert tracker._effect_flow_display_names[keys[0]] == "Root.Panel.Var0"

    other_path = ["Root", "Panel"]
    tracker.effect_key_for_variable(Variable(name="Other", datatype=ScalarDatatype.INTEGER), other_path)
    assert len(calls) == 2 + 5 + 2 + 1


def test_duplicate_alias_links_merge_each_variable_once() -> None:
    root = Variable(name="Root", datatype=ScalarDatatype.INTEGER)
    middle = Variable(name="Middle", datatype=ScalarDatatype.INTEGER)
    leaf = Variable(name="Leaf", datatype=ScalarDatatype.INTEGER)

    class _Usage:
        def __init__(self) -> None:
            self.merges: list[str] = []
            self.read = True
            self.written = False
            self.ui_read = False
            self.non_ui_read = False
            self.field_reads: dict[str, list[object]] = {}
            self.field_writes: dict[str, list[object]] = {}
            self.usage_locations: list[object] = []
            self.ui_usage_locations: list[object] = []

        def merge_alias_usage(self, child: object, prefix: str) -> None:
            del child
            self.merges.append(prefix)

    usages = {
        id(root): _Usage(),
        id(middle): _Usage(),
        id(leaf): _Usage(),
    }

    def get_usage(variable: Variable) -> _Usage:
        return usages[id(variable)]

    helper = SimpleNamespace(
        _alias_links=[(root, middle, ""), (root, middle, ""), (middle, leaf, "")],
        _get_usage=get_usage,
    )

    variables_execution_module._apply_alias_back_propagation(cast(VariablesAnalyzer, helper))

    assert usages[id(root)].merges == [""]
    assert usages[id(middle)].merges == [""]
    assert usages[id(leaf)].merges == []

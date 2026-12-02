"""Corpus rule vocabulary shared by the workspace manifest runner.

A workspace manifest states what a full run should report in corpus-level rule
names such as ``semantic.never-read-write``. The analyzers report machine kind
ids such as ``never_read``. This module is the one translation between the two
vocabularies, so a manifest author reads one vocabulary while the runner still
asserts against the ids the analyzers emit.

Only labels whose spelling differs from the analyzer id need an entry. A label
that is already an analyzer id, for example ``never_read`` or
``spec.transition_prefix``, is looked up as its own analyzer id.

The translation is deliberately explicit rather than a prefix rule: a new
corpus label must be added here together with the analyzer id it pins, so a
label can never resolve to a rule that no analyzer owns.
"""

from __future__ import annotations

from collections.abc import Iterable

#: Corpus rule label -> analyzer finding id.
CORPUS_RULE_IDS: dict[str, str] = {
    "semantic.condition-always-false": "dataflow.condition_always_false",
    "semantic.condition-always-true": "dataflow.condition_always_true",
    "semantic.dead-overwrite": "dataflow.dead_overwrite",
    "semantic.duplicate-alarm-condition": "alarm.duplicate_condition",
    "semantic.duplicate-alarm-tag": "alarm.duplicate_tag",
    # The parser suppresses its duplicate-sibling diagnostic on the stated
    # contract that an analyzer reports it. No selectable analyzer emits it,
    # so the label resolves to the intended machine id and the manifest stays
    # in the schema-only list until an analyzer owns the rule again.
    "semantic.duplicate-sibling-name": "module.duplicate_sibling_name",
    "semantic.duplicate-transition-guard": "sfc_duplicate_transition_guard",
    "semantic.global-scope-minimization": "global_scope_minimization",
    "semantic.implicit-latch": "implicit_latch",
    "semantic.never-read-write": "never_read",
    "semantic.parallel-write-race": "sfc_parallel_write_race",
    "semantic.procedure-status-handling": "procedure_status",
    "semantic.read-before-write": "read_before_write",
    "semantic.read-only-datatype-field": "field_read_only",
    "semantic.read-only-non-const": "read_only_non_const",
    "semantic.same-cycle-shared-access": "same_cycle_parallel_read_write_hazard",
    "semantic.scan-cycle-implicit-new": "dataflow.scan_cycle_implicit_new",
    "semantic.scan-cycle-stale-read": "dataflow.scan_cycle_stale_read",
    "semantic.self-compare-condition": "dataflow.self_compare_condition",
    "semantic.unreachable-branch": "dataflow.unreachable_branch",
    "semantic.unreachable-sequence-node": "sfc_unreachable_sequence_node",
    "semantic.unreachable-transition": "sfc_unreachable_transition",
    "semantic.unsafe-default-true": "unsafe_boolean_default",
    "semantic.unused-variable": "unused",
}


def analyzer_id_for_label(label: str) -> str:
    """The analyzer finding id a corpus rule label pins."""
    return CORPUS_RULE_IDS.get(label, label)


def labels_for_analyzer_id(analyzer_id: str) -> set[str]:
    """Every corpus rule label that resolves to ``analyzer_id``."""
    labels = {label for label, target in CORPUS_RULE_IDS.items() if target == analyzer_id}
    if not labels:
        labels.add(analyzer_id)
    return labels


def analyzer_ids(labels: Iterable[str]) -> set[str]:
    """Resolve a collection of corpus labels to analyzer finding ids."""
    return {analyzer_id_for_label(label) for label in labels}


__all__ = [
    "CORPUS_RULE_IDS",
    "analyzer_id_for_label",
    "analyzer_ids",
    "labels_for_analyzer_id",
]

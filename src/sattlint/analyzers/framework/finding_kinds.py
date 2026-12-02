"""Per-kind finding metadata: the one severity and label source.

Every analyzer reports findings under a kind key. The severity policy answers
one CI question, whether a finding is certain enough to fail a build, so it is
keyed by kind rather than by analyzer category: one analyzer can report both
proven defects and advice. ``error`` is reserved for defects the tool can prove
from the parsed structure, uncertain heuristics and risky patterns are
``warning``, and naming, comment, complexity, and design advice is ``info``.

The label is the documented human spelling a filter and the results view show.
A kind without a label is humanized from its key, which keeps the two
historical keys that were never given a curated label unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from ...models.severity import Severity


@dataclass(frozen=True, slots=True)
class FindingKindMetadata:
    """The severity and optional human label a finding kind is reported with."""

    severity: Severity
    label: str | None = None


FINDING_KINDS: MappingProxyType[str, FindingKindMetadata] = MappingProxyType(
    {
        # Proven defects.
        "dataflow.dead_overwrite": FindingKindMetadata("error", "Dead overwrite"),
        "dataflow.conflicting_constants": FindingKindMetadata("error", "Conflicting constants"),
        "sfc_parallel_write_race": FindingKindMetadata("error", "Parallel write race"),
        "sfc_unreachable_transition": FindingKindMetadata("error", "Unreachable transition"),
        "sfc_duplicate_transition_guard": FindingKindMetadata("error", "Duplicate transition guard"),
        "sfc_missing_initial_step": FindingKindMetadata("error", "Missing initial step at sequence start"),
        "sfc_self_fork": FindingKindMetadata("error", "Self fork"),
        "sfc_cross_sequence_fork": FindingKindMetadata("error", "Cross-sequence fork"),
        "string_capacity.literal_overflow": FindingKindMetadata("error", "String literal overflow"),
        "string_capacity.assignment_overflow": FindingKindMetadata("error", "String assignment overflow"),
        "string_capacity.procedure_overflow": FindingKindMetadata("error", "String procedure overflow"),
        "reset_contamination": FindingKindMetadata("error", "Reset contamination"),
        "icf.unresolved_path": FindingKindMetadata("error", "ICF unresolved path"),
        "icf.invalid_field_path": FindingKindMetadata("error", "ICF invalid field path"),
        # Risky patterns and uncertain heuristics.
        "unused": FindingKindMetadata("warning", "Unused variable"),
        "field_read_only": FindingKindMetadata("warning", "Field read only"),
        "read_only_non_const": FindingKindMetadata("warning", "Read-only non-const"),
        "procedure_status": FindingKindMetadata("warning", "Procedure status"),
        "field_never_read": FindingKindMetadata("warning"),
        "never_read": FindingKindMetadata("warning", "Never read"),
        "record_component_order_dependence": FindingKindMetadata("warning", "Record component order dependence"),
        "write_without_effect": FindingKindMetadata("warning", "Write without effect"),
        "unknown_parameter_target": FindingKindMetadata("warning", "Unknown parameter target"),
        "string_mapping_mismatch": FindingKindMetadata("warning", "String mapping mismatch"),
        "min_max_mapping_mismatch": FindingKindMetadata("warning", "Min/Max mapping mismatch"),
        "shadowing": FindingKindMetadata("warning", "Variable shadowing"),
        "unsafe_boolean_default": FindingKindMetadata("warning", "Unsafe boolean default"),
        "read_before_write": FindingKindMetadata("warning", "Read before write"),
        "implicit_latch": FindingKindMetadata("warning", "Implicit latch"),
        "secure_candidate": FindingKindMetadata("warning", "Secure candidate"),
        "alarm.duplicate_tag": FindingKindMetadata("warning", "Duplicate alarm tag"),
        "alarm.duplicate_message_tag": FindingKindMetadata("warning", "Duplicate message tag"),
        "alarm.duplicate_event_tag": FindingKindMetadata("warning", "Duplicate event tag"),
        "alarm.duplicate_condition": FindingKindMetadata("warning", "Duplicate alarm condition"),
        "alarm.never_cleared": FindingKindMetadata("warning", "Alarm never cleared"),
        "library.io_name_mismatch": FindingKindMetadata("warning", "I/O module name mismatch"),
        "library.usage_value_invalid": FindingKindMetadata("warning", "Invalid DispHeader usage"),
        "module_layout.invalid_clipping": FindingKindMetadata("warning", "Invalid clipping bounds"),
        "module_layout.origo_not_centered_or_corner": FindingKindMetadata(
            "warning", "Module origin not centered or at the bottom-left"
        ),
        "module_layout.size_off_grid": FindingKindMetadata("warning", "Module size off grid"),
        "module_layout.position_off_grid": FindingKindMetadata("warning", "Module placement off grid"),
        "module_layout.object_outside_clipping": FindingKindMetadata("warning", "Object outside clipping bounds"),
        "picture_display_paths.unresolved": FindingKindMetadata("warning", "Unresolved PictureDisplay path"),
        "picture_display_paths.above_base": FindingKindMetadata("warning", "PictureDisplay path above base picture"),
        # Kept for stored run history; the analyzers that reported them are gone.
        "module.version_drift": FindingKindMetadata("warning", "Version drift"),
        "module.unused_type": FindingKindMetadata("warning", "Unused module type"),
        "same_cycle_parallel_read_write_hazard": FindingKindMetadata("warning", "Parallel read/write hazard"),
        "dataflow.condition_always_true": FindingKindMetadata("warning", "Condition always true"),
        "dataflow.condition_always_false": FindingKindMetadata("warning", "Condition always false"),
        "dataflow.unreachable_branch": FindingKindMetadata("warning", "Unreachable branch"),
        "dataflow.self_compare_condition": FindingKindMetadata("warning", "Self-compare condition"),
        "dataflow.scan_cycle_stale_read": FindingKindMetadata("warning", "Stale :OLD read"),
        "dataflow.scan_cycle_implicit_new": FindingKindMetadata("warning", "Implicit :NEW read"),
        "dataflow.non_state_multi_site": FindingKindMetadata("warning", "Non-State multi-site write"),
        "sfc_unreachable_sequence_node": FindingKindMetadata("warning", "Unreachable sequence node"),
        "icf.program_mismatch": FindingKindMetadata("warning", "ICF program mismatch"),
        "icf.reference_case_mismatch": FindingKindMetadata("warning", "ICF reference case mismatch"),
        "icf.unit_tag_mismatch": FindingKindMetadata("warning", "ICF unit tag mismatch"),
        "icf.group_tag_mismatch": FindingKindMetadata("warning", "ICF group tag mismatch"),
        "icf.missing_journal_field": FindingKindMetadata("warning", "ICF missing journal field"),
        "icf.unit_structure_drift": FindingKindMetadata("warning", "ICF unit structure drift"),
        "icf.value_prefix_inconsistency": FindingKindMetadata("warning", "ICF value prefix inconsistency"),
        "icf.file_too_large": FindingKindMetadata("warning", "ICF file too large"),
        "icf.program_load_failed": FindingKindMetadata("warning", "ICF program load failed"),
        "icf.issue": FindingKindMetadata("warning"),
        # Naming, comment, complexity, and design advice.
        "magic_number": FindingKindMetadata("info", "Magic number"),
        "comment_code": FindingKindMetadata("info", "Commented-out code"),
        "module.cyclomatic_complexity": FindingKindMetadata("info", "High cyclomatic complexity"),
        "step.cyclomatic_complexity": FindingKindMetadata("info", "High step complexity"),
        "equation.cyclomatic_complexity": FindingKindMetadata("info", "High equation block complexity"),
        "spec.sequence_step_prefix": FindingKindMetadata("info", "Sequence step prefix"),
        "spec.transition_name_missing": FindingKindMetadata("info", "Transition name missing"),
        "spec.transition_prefix": FindingKindMetadata("info", "Transition prefix"),
        "spec.sequence_name_prefix": FindingKindMetadata("info", "Sequence name prefix"),
        "spec.equation_block_prefix": FindingKindMetadata("info", "Equation block name prefix"),
        "string_style.narrower_datatype": FindingKindMetadata("info", "String datatype wider than needed"),
        "string_style.generic_copy": FindingKindMetadata("info", "Generic variable copy on strings"),
        "unused_datatype": FindingKindMetadata("info", "Unused datatype"),
        "unused_datatype_field": FindingKindMetadata("info", "Unused datatype field"),
        "datatype_duplication": FindingKindMetadata("info", "Extractable nested record"),
        "global_scope_minimization": FindingKindMetadata("info", "Global scope minimization"),
        "hidden_global_coupling": FindingKindMetadata("info", "Hidden global coupling"),
        "high_fan_in_out": FindingKindMetadata("info", "High fan-in/out"),
    }
)

__all__ = [
    "FINDING_KINDS",
    "FindingKindMetadata",
]

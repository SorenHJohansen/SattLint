from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

from ..analyzers.framework.issue import Findings
from ..core.timings import PhaseTiming
from ..models._variable_issues import (
    DatatypeDuplicationIssue,
    DatatypeIssue,
    DuplicateLocation,
    FieldNeverReadIssue,
    FieldPathVariableIssue,
    FieldReadOnlyIssue,
    GlobalScopeMinimizationIssue,
    HiddenGlobalCouplingIssue,
    HighFanInOutIssue,
    ImplicitLatchIssue,
    IssueKind,
    MagicNumberIssue,
    MinMaxMappingMismatchIssue,
    NestedRecordCandidateIssue,
    NeverReadIssue,
    ProcedureStatusIssue,
    ReadBeforeWriteIssue,
    ReadOnlyNonConstIssue,
    RecordComponentOrderIssue,
    RelatedVariableIssue,
    ResetContaminationIssue,
    SecureCandidateIssue,
    ShadowingIssue,
    StringMappingMismatchIssue,
    UnknownParameterTargetIssue,
    UnsafeBooleanDefaultIssue,
    UnusedDatatypeFieldIssue,
    UnusedDatatypeIssue,
    UnusedIssue,
    VariableIssue,
    VariableIssueBase,
    VariableTargetIssue,
    WriteWithoutEffectIssue,
)
from ..resolution.access_graph import AccessEvent
from ..resolution.paths import CanonicalPathKey
from ._variables_report_rendering import (
    append_datatype_duplication,
    append_magic_numbers,
    append_min_max_mapping_mismatch,
    append_record_component_order_dependence,
    append_string_mapping_mismatch,
    append_unused_datatype_fields,
    append_unused_datatypes,
    append_variable_issue_list,
    count_string_mapping_mismatch_rows,
)

__all__ = [
    "ALL_VARIABLE_ANALYSIS_KINDS",
    "DATATYPE_FIELD_ANALYSIS_KINDS",
    "DEFAULT_VARIABLE_ANALYSIS_KINDS",
    "RETIRED_VARIABLE_ANALYSIS_KINDS",
    "SECTION_TITLES",
    "SUMMARY_SECTION_ORDER",
    "DatatypeDuplicationIssue",
    "DatatypeIssue",
    "DuplicateLocation",
    "FieldNeverReadIssue",
    "FieldPathVariableIssue",
    "FieldReadOnlyIssue",
    "GlobalScopeMinimizationIssue",
    "HiddenGlobalCouplingIssue",
    "HighFanInOutIssue",
    "ImplicitLatchIssue",
    "IssueKind",
    "MagicNumberIssue",
    "MinMaxMappingMismatchIssue",
    "NestedRecordCandidateIssue",
    "NeverReadIssue",
    "ProcedureStatusIssue",
    "ReadBeforeWriteIssue",
    "ReadOnlyNonConstIssue",
    "RecordComponentOrderIssue",
    "RelatedVariableIssue",
    "ResetContaminationIssue",
    "SecureCandidateIssue",
    "ShadowingIssue",
    "StringMappingMismatchIssue",
    "UnknownParameterTargetIssue",
    "UnsafeBooleanDefaultIssue",
    "UnusedDatatypeFieldIssue",
    "UnusedDatatypeIssue",
    "UnusedIssue",
    "VariableIssue",
    "VariableIssueBase",
    "VariableSectionRenderer",
    "VariableTargetIssue",
    "VariablesReport",
    "WriteWithoutEffectIssue",
]

DEFAULT_VARIABLE_ANALYSIS_KINDS: tuple[IssueKind, ...] = (
    IssueKind.UNUSED,
    IssueKind.READ_ONLY_NON_CONST,
    IssueKind.NEVER_READ,
    IssueKind.RECORD_COMPONENT_ORDER_DEPENDENCE,
    IssueKind.STRING_MAPPING_MISMATCH,
    IssueKind.DATATYPE_DUPLICATION,
    IssueKind.MIN_MAX_MAPPING_MISMATCH,
    IssueKind.MAGIC_NUMBER,
    IssueKind.RESET_CONTAMINATION,
    IssueKind.SECURE_CANDIDATE,
    IssueKind.SHADOWING,
    IssueKind.UNSAFE_BOOLEAN_DEFAULT,
    IssueKind.READ_BEFORE_WRITE,
    IssueKind.WRITE_WITHOUT_EFFECT,
    IssueKind.GLOBAL_SCOPE_MINIMIZATION,
    IssueKind.HIDDEN_GLOBAL_COUPLING,
    IssueKind.HIGH_FAN_IN_OUT,
)

# Field verdicts are global: a field is reported only when no loaded unit
# reads or writes it. Per-instance read-only and never-read verdicts are not
# part of this analyzer.
DATATYPE_FIELD_ANALYSIS_KINDS: tuple[IssueKind, ...] = (
    IssueKind.UNUSED_DATATYPE,
    IssueKind.UNUSED_DATATYPE_FIELD,
)

# Retired per-instance field verdicts. They are no longer produced, but the
# kinds and their report sections stay known so a stored run still renders.
RETIRED_PER_INSTANCE_FIELD_KINDS: tuple[IssueKind, ...] = (
    IssueKind.FIELD_READ_ONLY,
    IssueKind.FIELD_NEVER_READ,
)

# The procedure-status check was retired: status outputs are ordinary writes,
# and reporting every unconsumed one was noise. The implicit-latch check was
# retired too: its local path analysis could not distinguish an intentional
# latch from a missing clear. Both kinds stay known so stored runs still render.
RETIRED_VARIABLE_ANALYSIS_KINDS: tuple[IssueKind, ...] = (
    IssueKind.PROCEDURE_STATUS,
    IssueKind.IMPLICIT_LATCH,
)

ALL_VARIABLE_ANALYSIS_KINDS: tuple[IssueKind, ...] = (
    *DEFAULT_VARIABLE_ANALYSIS_KINDS,
    *DATATYPE_FIELD_ANALYSIS_KINDS,
    *RETIRED_PER_INSTANCE_FIELD_KINDS,
    *RETIRED_VARIABLE_ANALYSIS_KINDS,
)

SUMMARY_SECTION_ORDER: tuple[IssueKind, ...] = (*ALL_VARIABLE_ANALYSIS_KINDS,)

AccessesByDefinitionKey = dict[CanonicalPathKey, tuple[AccessEvent, ...]]
EffectFlowEdges = dict[CanonicalPathKey, tuple[CanonicalPathKey, ...]]
EffectFlowDisplayNames = dict[CanonicalPathKey, str]


def _accesses_by_definition_key_factory() -> AccessesByDefinitionKey:
    return {}


def _effect_flow_edges_factory() -> EffectFlowEdges:
    return {}


def _effect_flow_display_names_factory() -> EffectFlowDisplayNames:
    return {}


def _phase_timings_factory() -> list[PhaseTiming]:
    return []


SECTION_TITLES: dict[IssueKind, str] = {
    IssueKind.UNUSED: "Unused variables",
    IssueKind.UNUSED_DATATYPE: "Unused datatypes",
    IssueKind.UNUSED_DATATYPE_FIELD: "Unused fields in datatypes",
    IssueKind.FIELD_READ_ONLY: "Read-only fields",
    IssueKind.READ_ONLY_NON_CONST: "Read-only but not Const variables",
    IssueKind.PROCEDURE_STATUS: "Procedure status handling",
    IssueKind.FIELD_NEVER_READ: "Written but never read fields",
    IssueKind.NEVER_READ: "Written but never read variables",
    IssueKind.RECORD_COMPONENT_ORDER_DEPENDENCE: "Sorting-sensitive datatypes",
    IssueKind.WRITE_WITHOUT_EFFECT: "Write-without-effect variables",
    IssueKind.GLOBAL_SCOPE_MINIMIZATION: "Global scope minimization candidates",
    IssueKind.HIDDEN_GLOBAL_COUPLING: "Hidden global coupling",
    IssueKind.HIGH_FAN_IN_OUT: "High fan-in or fan-out variables",
    IssueKind.UNKNOWN_PARAMETER_TARGET: "Unknown parameter mapping targets",
    IssueKind.STRING_MAPPING_MISMATCH: "String mapping type mismatches",
    IssueKind.DATATYPE_DUPLICATION: "Extractable nested record candidates",
    IssueKind.MIN_MAX_MAPPING_MISMATCH: "Min/Max mapping name mismatches",
    IssueKind.MAGIC_NUMBER: "Magic numbers in code",
    IssueKind.SHADOWING: "Variable shadowing",
    IssueKind.UNSAFE_BOOLEAN_DEFAULT: "Unsafe boolean defaults",
    IssueKind.READ_BEFORE_WRITE: "Read before write",
    IssueKind.RESET_CONTAMINATION: "Reset contamination (missing reset writes)",
    IssueKind.IMPLICIT_LATCH: "Implicit latching (missing matching False writes)",
    IssueKind.SECURE_CANDIDATE: "Secure candidates (values used by transitions)",
}

VariableSectionRenderer = Callable[[list[str], str, list[VariableIssue]], None]

# Every issue kind has exactly one section renderer. A kind missing here is a
# report defect, so ``_append_section`` indexes this table directly instead of
# falling through to a silently empty section.
_SECTION_RENDERERS: dict[IssueKind, VariableSectionRenderer] = {
    IssueKind.UNUSED: append_variable_issue_list,
    IssueKind.UNUSED_DATATYPE: append_unused_datatypes,
    IssueKind.UNUSED_DATATYPE_FIELD: append_unused_datatype_fields,
    IssueKind.FIELD_READ_ONLY: append_variable_issue_list,
    IssueKind.READ_ONLY_NON_CONST: append_variable_issue_list,
    IssueKind.PROCEDURE_STATUS: append_variable_issue_list,
    IssueKind.FIELD_NEVER_READ: append_variable_issue_list,
    IssueKind.NEVER_READ: append_variable_issue_list,
    IssueKind.RECORD_COMPONENT_ORDER_DEPENDENCE: append_record_component_order_dependence,
    IssueKind.WRITE_WITHOUT_EFFECT: append_variable_issue_list,
    IssueKind.GLOBAL_SCOPE_MINIMIZATION: append_variable_issue_list,
    IssueKind.HIDDEN_GLOBAL_COUPLING: append_variable_issue_list,
    IssueKind.HIGH_FAN_IN_OUT: append_variable_issue_list,
    IssueKind.UNKNOWN_PARAMETER_TARGET: append_variable_issue_list,
    IssueKind.STRING_MAPPING_MISMATCH: append_string_mapping_mismatch,
    IssueKind.DATATYPE_DUPLICATION: append_datatype_duplication,
    IssueKind.MIN_MAX_MAPPING_MISMATCH: append_min_max_mapping_mismatch,
    IssueKind.MAGIC_NUMBER: append_magic_numbers,
    IssueKind.SHADOWING: append_variable_issue_list,
    IssueKind.UNSAFE_BOOLEAN_DEFAULT: append_variable_issue_list,
    IssueKind.READ_BEFORE_WRITE: append_variable_issue_list,
    IssueKind.RESET_CONTAMINATION: append_variable_issue_list,
    IssueKind.IMPLICIT_LATCH: append_variable_issue_list,
    IssueKind.SECURE_CANDIDATE: append_variable_issue_list,
}


@dataclass
class VariablesReport:
    basepicture_name: str
    issues: Findings[VariableIssue]
    accesses_by_definition_key: AccessesByDefinitionKey = field(default_factory=_accesses_by_definition_key_factory)
    effect_flow_edges: EffectFlowEdges = field(default_factory=_effect_flow_edges_factory)
    effect_flow_display_names: EffectFlowDisplayNames = field(default_factory=_effect_flow_display_names_factory)
    visible_kinds: frozenset[IssueKind] | set[IssueKind] | tuple[IssueKind, ...] | list[IssueKind] | None = None
    selected_issue_kinds: frozenset[IssueKind] | set[IssueKind] | tuple[IssueKind, ...] | list[IssueKind] | None = None
    include_empty_sections: bool = False
    analyzed_version: str | None = None
    last_changed: str | None = None
    phase_timings: list[PhaseTiming] = field(default_factory=_phase_timings_factory)

    def __post_init__(self) -> None:
        if self.visible_kinds is not None and not isinstance(self.visible_kinds, frozenset):
            self.visible_kinds = frozenset(self.visible_kinds)
        if self.selected_issue_kinds is not None and not isinstance(self.selected_issue_kinds, frozenset):
            self.selected_issue_kinds = frozenset(self.selected_issue_kinds)

    def cache_payload(self) -> VariablesReport:
        """The durable form of this report: its findings, not its access evidence.

        ``accesses_by_definition_key`` and the effect-flow maps are derived from the
        parsed ASTs of the run that produced them. They are two orders of magnitude
        larger than the findings, they are regenerated by the analyzers that consume
        them, and no reader restores them from a cache entry. Persisting them made a
        cache hit cost seconds of unpickling for data nothing asked for.
        """
        if not (self.accesses_by_definition_key or self.effect_flow_edges or self.effect_flow_display_names):
            return self
        return replace(
            self,
            accesses_by_definition_key=_accesses_by_definition_key_factory(),
            effect_flow_edges=_effect_flow_edges_factory(),
            effect_flow_display_names=_effect_flow_display_names_factory(),
        )

    @property
    def name(self) -> str:
        return self.basepicture_name

    @property
    def unused(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.UNUSED]

    @property
    def unused_datatypes(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.UNUSED_DATATYPE]

    @property
    def unused_datatype_fields(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.UNUSED_DATATYPE_FIELD]

    @property
    def field_read_only(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.FIELD_READ_ONLY]

    @property
    def read_only_non_const(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.READ_ONLY_NON_CONST]

    @property
    def procedure_status(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.PROCEDURE_STATUS]

    @property
    def field_never_read(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.FIELD_NEVER_READ]

    @property
    def never_read(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.NEVER_READ]

    @property
    def record_component_order_dependence(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.RECORD_COMPONENT_ORDER_DEPENDENCE]

    @property
    def write_without_effect(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.WRITE_WITHOUT_EFFECT]

    @property
    def global_scope_minimization(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.GLOBAL_SCOPE_MINIMIZATION]

    @property
    def hidden_global_coupling(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.HIDDEN_GLOBAL_COUPLING]

    @property
    def high_fan_in_out(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.HIGH_FAN_IN_OUT]

    @property
    def unknown_parameter_targets(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.UNKNOWN_PARAMETER_TARGET]

    @property
    def string_mapping_mismatch(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.STRING_MAPPING_MISMATCH]

    @property
    def datatype_duplication(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.DATATYPE_DUPLICATION]

    @property
    def min_max_mapping_mismatch(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.MIN_MAX_MAPPING_MISMATCH]

    @property
    def magic_numbers(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.MAGIC_NUMBER]

    @property
    def shadowing(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.SHADOWING]

    @property
    def unsafe_boolean_defaults(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.UNSAFE_BOOLEAN_DEFAULT]

    @property
    def read_before_write(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.READ_BEFORE_WRITE]

    @property
    def reset_contamination(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.RESET_CONTAMINATION]

    @property
    def implicit_latches(self) -> list[VariableIssue]:
        return [i for i in self.issues if i.kind is IssueKind.IMPLICIT_LATCH]

    def _summary_kinds(self) -> tuple[IssueKind, ...]:
        if self.visible_kinds is not None:
            return tuple(kind for kind in SUMMARY_SECTION_ORDER if kind in self.visible_kinds)
        return tuple(kind for kind in SUMMARY_SECTION_ORDER if kind in {issue.kind for issue in self.issues})

    def _ordered_selected_issue_kinds(self) -> tuple[IssueKind, ...]:
        if not self.selected_issue_kinds:
            return ()
        return tuple(kind for kind in SUMMARY_SECTION_ORDER if kind in self.selected_issue_kinds)

    def _selected_issue_kinds_line(self) -> str | None:
        selected_kinds = self._ordered_selected_issue_kinds()
        if not selected_kinds:
            return None
        return f"Selected issue kinds: {', '.join(SECTION_TITLES[kind] for kind in selected_kinds)}"

    def _selected_no_issues_message(self) -> str:
        selected_kinds = self._ordered_selected_issue_kinds()
        if len(selected_kinds) == 1:
            return f"No {SECTION_TITLES[selected_kinds[0]].lower()} found."
        if selected_kinds:
            joined = ", ".join(SECTION_TITLES[kind] for kind in selected_kinds)
            return f"No issues found for selected issue kinds: {joined}."
        return "No issues found."

    def _issues_for_kind(self, kind: IssueKind) -> list[VariableIssue]:
        if kind is IssueKind.UNUSED:
            return self.unused
        if kind is IssueKind.UNUSED_DATATYPE:
            return self.unused_datatypes
        if kind is IssueKind.UNUSED_DATATYPE_FIELD:
            return self.unused_datatype_fields
        if kind is IssueKind.FIELD_READ_ONLY:
            return self.field_read_only
        if kind is IssueKind.READ_ONLY_NON_CONST:
            return self.read_only_non_const
        if kind is IssueKind.PROCEDURE_STATUS:
            return self.procedure_status
        if kind is IssueKind.FIELD_NEVER_READ:
            return self.field_never_read
        if kind is IssueKind.NEVER_READ:
            return self.never_read
        if kind is IssueKind.RECORD_COMPONENT_ORDER_DEPENDENCE:
            return self.record_component_order_dependence
        if kind is IssueKind.WRITE_WITHOUT_EFFECT:
            return self.write_without_effect
        if kind is IssueKind.GLOBAL_SCOPE_MINIMIZATION:
            return self.global_scope_minimization
        if kind is IssueKind.HIDDEN_GLOBAL_COUPLING:
            return self.hidden_global_coupling
        if kind is IssueKind.HIGH_FAN_IN_OUT:
            return self.high_fan_in_out
        if kind is IssueKind.UNKNOWN_PARAMETER_TARGET:  # pragma: no cover - retired kind is not in summary order
            return self.unknown_parameter_targets
        if kind is IssueKind.STRING_MAPPING_MISMATCH:
            return self.string_mapping_mismatch
        if kind is IssueKind.DATATYPE_DUPLICATION:
            return self.datatype_duplication
        if kind is IssueKind.MIN_MAX_MAPPING_MISMATCH:
            return self.min_max_mapping_mismatch
        if kind is IssueKind.MAGIC_NUMBER:
            return self.magic_numbers
        if kind is IssueKind.SHADOWING:
            return self.shadowing
        if kind is IssueKind.UNSAFE_BOOLEAN_DEFAULT:
            return self.unsafe_boolean_defaults
        if kind is IssueKind.READ_BEFORE_WRITE:
            return self.read_before_write
        if kind is IssueKind.RESET_CONTAMINATION:
            return self.reset_contamination
        if kind is IssueKind.IMPLICIT_LATCH:
            return self.implicit_latches
        return []

    def _append_section(self, lines: list[str], kind: IssueKind) -> None:
        # Direct indexing is deliberate: a new issue kind without a renderer is
        # a report defect, not a section that silently disappears.
        renderer = _SECTION_RENDERERS[kind]
        renderer(lines, SECTION_TITLES[kind], self._issues_for_kind(kind))

    def _display_issue_count(self, kind: IssueKind) -> int:
        issues = self._issues_for_kind(kind)
        if kind is IssueKind.STRING_MAPPING_MISMATCH:
            return count_string_mapping_mismatch_rows(issues)
        return len(issues)

    def _display_total_issue_count(self, summary_kinds: tuple[IssueKind, ...]) -> int:
        if summary_kinds:
            return sum(self._display_issue_count(kind) for kind in summary_kinds)
        return len(self.issues)

    def summary(self) -> str:
        summary_kinds = self._summary_kinds()
        selected_issue_kinds_line = self._selected_issue_kinds_line()
        if not self.issues and not summary_kinds:
            lines = [
                "Report: Variable issues",
                f"Target: {self.basepicture_name}",
            ]
            if self.analyzed_version is not None:
                lines.append(f"Version: {self.analyzed_version}")
            if self.last_changed is not None:
                lines.append(f"Last changed: {self.last_changed}")
            if selected_issue_kinds_line is not None:
                lines.append(selected_issue_kinds_line)
            lines.extend(
                [
                    "Status: ok",
                ]
            )
            lines.append(
                self._selected_no_issues_message() if self.selected_issue_kinds is not None else "No issues found."
            )
            return "\n".join(lines)

        status = "issues" if self._display_total_issue_count(summary_kinds) else "ok"
        lines = [
            "Report: Variable issues",
            f"Target: {self.basepicture_name}",
        ]
        if self.analyzed_version is not None:
            lines.append(f"Version: {self.analyzed_version}")
        if self.last_changed is not None:
            lines.append(f"Last changed: {self.last_changed}")
        if selected_issue_kinds_line is not None:
            lines.append(selected_issue_kinds_line)
        lines.append(f"Status: {status}")
        lines.append(f"Issues: {self._display_total_issue_count(summary_kinds)}")
        show_sections_overview = len(summary_kinds) > 1 or (self.visible_kinds is None and bool(summary_kinds))
        if show_sections_overview:
            lines.append("Sections:")
            lines.extend(f"  - {SECTION_TITLES[kind]}: {self._display_issue_count(kind)}" for kind in summary_kinds)
        for kind in summary_kinds:
            lines.append("")
            self._append_section(lines, kind)
        return "\n".join(lines)

"""Declarative analyzer spec templates for the registry builder."""

from __future__ import annotations

from dataclasses import dataclass

from ..models.severity import Severity
from .framework import (
    AnalyzerCategory,
    AnalyzerInputArtifact,
    AnalyzerInputScope,
    AnalyzerOutputGranularity,
    AnalyzerScope,
)


@dataclass(frozen=True)
class AnalyzerSpecTemplate:
    """One analyzer entry: its public metadata and its lazy run entrypoint.

    ``module`` is imported only when the analyzer is actually run, so importing
    the registry does not import every analyzer module. ``entrypoint`` names a
    ``run(context) -> Report`` function in that module.
    """

    key: str
    name: str
    description: str
    module: str
    entrypoint: str
    #: The report cache version marker for this analyzer.
    version: str
    category: AnalyzerCategory = "correctness"
    scope: AnalyzerScope = "per-target"
    enabled: bool = True
    #: Whether the analyzer is expected to take noticeably longer than a plain check.
    slow: bool = False
    #: Delivery fallback for kinds the per-kind table does not name.
    default_severity: Severity = "warning"
    #: The kind keys this analyzer can emit.
    kinds: tuple[str, ...] = ()
    #: How much of the project this analyzer reads. Built-ins must declare this
    #: explicitly; there is no conservative default for built-ins.
    input_scope: AnalyzerInputScope = AnalyzerInputScope.PROJECT
    #: Whether findings are attributable to one unit or aggregated per target.
    output_granularity: AnalyzerOutputGranularity = AnalyzerOutputGranularity.PER_TARGET
    #: External artifacts this analyzer reads beyond the unit's own AST.
    input_artifacts: tuple[AnalyzerInputArtifact, ...] = ()
    #: Per-unit result cache version marker, separate from ``version``.
    result_cache_version: str = ""
    #: Minimum analyzer runtime in milliseconds below which the per-unit result
    #: cache is bypassed. When 0.0 (default), the cache is always used for
    #: eligible analyzers. When positive, the analyzer declares that its
    #: typical runtime is below this threshold and cache key computation
    #: overhead would exceed the analyzer runtime, so the cache is skipped.
    min_cache_runtime_ms: float = 0.0


def default_spec_templates() -> tuple[AnalyzerSpecTemplate, ...]:
    return (
        AnalyzerSpecTemplate(
            key="variables",
            name="Variable issues",
            description=(
                "Checks every variable, datatype field, and input/output mapping "
                "in the project.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Unused variable - declared but never read or written.\n"
                "\n"
                "- Read-only but not CONST - only read, never written, and not "
                "marked CONST.\n"
                "\n"
                "- Written but never read - written but never read.\n"
                "\n"
                "- Write without effect - written and read, but the value never "
                "reaches an output.\n"
                "  Example: 'Scaled = RawInput * 2;' then 'Temp = Scaled + 1;' - "
                "Scaled only feeds another local value.\n"
                "\n"
                "- Reset contamination - a value written during normal operation "
                "is not reset on reset paths, or an OpSave value is reset when it "
                "should survive.\n"
                "  Example: a step writes 'Output', but no step clears it when "
                "ResetCmd arrives, or a reset path clears an OpSave setpoint.\n"
                "\n"
                "- Secure candidate - a local value is written in a step and read by "
                "a transition guard, so a restart before the transition would lose it.\n"
                "  Example: a calculated target volume used by the next transition.\n"
                "\n"
                "- Read before write - a variable is read before it is written "
                "or initialized in the same scope. Reads in cyclic equation "
                "blocks are not reported, because the block runs every scan.\n"
                "  Example: 'Output = InputSignal;' when InputSignal has no init "
                "value and is never written first.\n"
                "\n"
                "- Shadowing - a local variable hides a variable with the same "
                "name in an outer scope.\n"
                "  Example: a child module declares local 'Level' while a global "
                "'Level' already exists.\n"
                "\n"
                "- Unsafe default - a bypass or enable flag starts as True.\n"
                "  Example: 'SafetyBypass: boolean := True;'\n"
                "\n"
                "- Global can be localized - a global is only used in one module.\n"
                "  Example: 'SharedCount' is only touched inside PumpModule.\n"
                "\n"
                "- Hidden global coupling - modules share a global without an "
                "interface.\n"
                "  Example: 'EngineOil' is written in EngineModule and read in "
                "DisplayModule.\n"
                "\n"
                "- High fan-in/out - too many modules read or write the same "
                "root-level variable or module-type parameter/local.\n"
                "  Example: 'RunningState' is read or written by at least the "
                "configured number of modules (default 3).\n"
                "\n"
                "- Extractable nested record - the same field group appears in "
                "several records.\n"
                "  Example: two RECORDs both declare Raw, Min, and Max.\n"
                "\n"
                "- Min/Max mapping mismatch - Min_/Max_ mappings do not match by "
                "name.\n"
                "  Example: 'MaxValue => MaxValue' is fine, but 'MinValue => "
                "MinLimit' points to a different name.\n"
                "\n"
                "- Contract mismatch - connected parameters have different "
                "types.\n"
                "  Example: 'SetPoint => RawCounter' where RawCounter is integer "
                "but SetPoint expects real.\n"
                "\n"
                "- String mapping mismatch - two string-like types do not match.\n"
                "  Example: 'BatchName => RawString' where RawString is string "
                "but BatchName expects identstring.\n"
                "\n"
                "- Magic number - a number is used without a name.\n"
                "  Example: 'Scaled = RawInput * 0.95 + 100.0;' - 0.95 and 100.0 "
                "have no meaning. Small integers and configured constants are "
                "exempt.\n"
                "\n"
                "- Record order dependence - the meaning of a record read depends "
                "on the declared field order.\n"
                "\n"
                "Datatype-field findings move to the dedicated opt-in 'datatype-fields' analyzer."
            ),
            module="sattlint.analyzers.variables",
            entrypoint="run",
            version="2026-12-31-per-context-summaries-1",
            input_scope=AnalyzerInputScope.CLOSURE,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            input_artifacts=(
                AnalyzerInputArtifact.SIDECAR,
                AnalyzerInputArtifact.GRAPHICS,
                AnalyzerInputArtifact.INVOCATION_PATHS,
            ),
            result_cache_version="1",
            kinds=(
                "unused",
                "unused_datatype",
                "unused_datatype_field",
                "field_read_only",
                "read_only_non_const",
                "field_never_read",
                "never_read",
                "record_component_order_dependence",
                "write_without_effect",
                "global_scope_minimization",
                "hidden_global_coupling",
                "high_fan_in_out",
                "unknown_parameter_target",
                "string_mapping_mismatch",
                "datatype_duplication",
                "min_max_mapping_mismatch",
                "magic_number",
                "shadowing",
                "unsafe_boolean_default",
                "read_before_write",
                "reset_contamination",
                "secure_candidate",
            ),
        ),
        AnalyzerSpecTemplate(
            key="datatype-fields",
            name="Datatype field usage",
            description=(
                "Finds datatypes and RECORD fields that have no consumer in the "
                "scanned workspace.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Unused datatype - no loaded unit reads or writes any field.\n"
                "  Example: a RECORD declared but never instantiated.\n"
                "\n"
                "- Unused field - no loaded unit reads or writes the field. A "
                "field used by any instance, including a whole-record copy, is "
                "not reported.\n"
                "  Example: 'UnusedField' with no code path.\n"
                "\n"
                "A field is never reported just because one module holding the "
                "datatype leaves it untouched. Findings say 'no consumer in the "
                "scanned workspace'; they do not claim the field is dead outside "
                "the analyzed set.\n"
                "\n"
                "This analyzer loads the files that use the datatype, so it is "
                "opt-in."
            ),
            module="sattlint.analyzers.datatype_fields",
            entrypoint="run",
            version="2026-12-31-per-context-summaries-1",
            input_scope=AnalyzerInputScope.PROJECT,
            output_granularity=AnalyzerOutputGranularity.PER_TARGET,
            input_artifacts=(
                AnalyzerInputArtifact.ROOT_LISTING,
                AnalyzerInputArtifact.SIDECAR,
            ),
            kinds=(
                "unused_datatype",
                "unused_datatype_field",
            ),
        ),
        AnalyzerSpecTemplate(
            key="moduletype-usage",
            name="Module-type usage",
            description=(
                "Finds module types that have no consumer.\n"
                "\n"
                "For a library target, builds the reverse consumer closure: every "
                "unit that imports the declaring unit, plus its consumers, "
                "transitively, across the program, library, and ABB roots. One "
                "consumer is enough to suppress the finding.\n"
                "\n"
                "A type is reported only when no loaded unit invokes it outside "
                "its declaring unit and the declaring unit has no consumer. "
                "Definitions already marked PRIVATE_ are never reported. The "
                "message names the declaring unit.\n"
                "\n"
                "This workspace-wide check is opt-in, like datatype-field usage."
            ),
            module="sattlint.analyzers.moduletype_usage",
            entrypoint="run",
            version="2026-12-25-analyzer-metadata-1",
            input_scope=AnalyzerInputScope.PROJECT,
            output_granularity=AnalyzerOutputGranularity.PER_TARGET,
            input_artifacts=(
                AnalyzerInputArtifact.ROOT_LISTING,
                AnalyzerInputArtifact.SIDECAR,
            ),
            kinds=("module.unused_type",),
        ),
        AnalyzerSpecTemplate(
            key="module-layout",
            name="Module layout",
            description=(
                "Checks that each module's clipping rectangle and placement follow the "
                "drawing grid, and that drawn objects stay inside the visible area.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Invalid clipping bounds - the rectangle has no area.\n"
                "  Example: both corners are written at the same point.\n"
                "\n"
                "- Origin not centered or at the bottom-left - the module's local origin "
                "is somewhere else in its clipping rectangle.\n"
                "  Example: clipping bounds (-1.0, -1.0) to (1.0, 1.66) place the origin "
                "neither in the middle nor in a corner.\n"
                "\n"
                "- Size off grid - a clipping width, height, or placed module size is not "
                "a multiple of the drawing grid.\n"
                "  Example: a module placed 0.27 wide on a 0.02 grid.\n"
                "\n"
                "- Placement off grid - a module's position is not aligned to the grid of "
                "the module that contains it.\n"
                "  Example: a module placed at x = 0.05 on a 0.02 grid.\n"
                "\n"
                "- Object outside clipping bounds - a graphics or interactor object lies "
                "entirely outside its module's clipping rectangle.\n"
                "  Example: a text object drawn below the visible area.\n"
                "\n"
                "A module uses its own written Grid clause when it has one; otherwise the "
                "configured default applies. Geometry driven by variables is skipped, "
                "because its written numbers are not the drawn values."
            ),
            module="sattlint.analyzers.module_layout",
            entrypoint="run",
            version="2026-12-25-analyzer-metadata-1",
            input_scope=AnalyzerInputScope.UNIT,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            input_artifacts=(AnalyzerInputArtifact.GRAPHICS,),
            result_cache_version="1",
            min_cache_runtime_ms=500.0,
            kinds=(
                "module_layout.invalid_clipping",
                "module_layout.origo_not_centered_or_corner",
                "module_layout.size_off_grid",
                "module_layout.position_off_grid",
                "module_layout.object_outside_clipping",
            ),
            category="heuristic",
        ),
        AnalyzerSpecTemplate(
            key="picture-display-paths",
            name="PictureDisplay paths",
            description=(
                "Checks that the paths used by PictureDisplay buttons point to a "
                "real screen or module.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Unresolved display path - a path points to a screen or module "
                "that cannot be found in the project.\n"
                "  Example: a button that opens '+MissingPanel' when no module "
                "with that name exists.\n"
                "\n"
                "External .wmf and .emf assets are skipped silently: their content "
                "cannot be inspected, so they are never reported as unresolved."
            ),
            module="sattlint.analyzers.picture_display_paths",
            entrypoint="run",
            version="2026-12-25-analyzer-metadata-1",
            input_scope=AnalyzerInputScope.CLOSURE,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            input_artifacts=(AnalyzerInputArtifact.SIDECAR,),
            kinds=(
                "picture_display_paths.unresolved",
                "picture_display_paths.above_base",
            ),
        ),
        AnalyzerSpecTemplate(
            key="string-capacity",
            name="String capacity",
            description=(
                "Checks string values against the capacity of the datatype that stores them.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Literal overflow - an initializer or assignment is longer than the "
                "declared string capacity.\n"
                "  Example: a 16-character literal assigned to an identstring with a "
                "15-character capacity.\n"
                "\n"
                "- Assignment overflow - an assignment copies a longer known string "
                "into a smaller target.\n"
                "\n"
                "- Procedure overflow - InsertString, Concatenate, CopyString, "
                "CopyStringNoSort, CopyVariable, CopyVarNoSort, ExtractString, "
                "PutBlanks, or an integer conversion writes more characters into a "
                "string than it can hold.\n"
                "  Example: two identstrings joined into another identstring whose "
                "combined length exceeds 15.\n"
                "\n"
                "Only values that are known from literals, initializers, parameter "
                "mappings, or modelled string procedures are reported, so an unknown "
                "input is never guessed."
            ),
            module="sattlint.analyzers.string_usage",
            entrypoint="run_string_capacity",
            version="2026-12-25-analyzer-metadata-1",
            input_scope=AnalyzerInputScope.CLOSURE,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            input_artifacts=(AnalyzerInputArtifact.SIDECAR,),
            kinds=(
                "string_capacity.literal_overflow",
                "string_capacity.assignment_overflow",
                "string_capacity.procedure_overflow",
            ),
        ),
        AnalyzerSpecTemplate(
            key="string-style",
            name="String style",
            description=(
                "Suggests a more precise string datatype or procedure when every "
                "observed value is known.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Narrower datatype - a local string variable is declared wider than "
                "its values need.\n"
                "  Example: a string variable that only ever holds values of at most "
                "10 characters could be an identstring.\n"
                "\n"
                "- Generic copy - CopyVariable or CopyVarNoSort copies between two "
                "string variables.\n"
                "  Example: 'CopyVariable(Source, Target, Status)' when both sides are "
                "strings. CopyString is the string-specific copy; its last argument is "
                "a Boolean case-sensitivity choice rather than the status output that "
                "CopyVariable takes. CopyStringNoSort is the no-sort counterpart of "
                "CopyVarNoSort.\n"
                "\n"
                "This analyzer is a suggestion set and is selected separately from the "
                "capacity checks."
            ),
            module="sattlint.analyzers.string_usage",
            entrypoint="run_string_style",
            version="2026-12-25-analyzer-metadata-1",
            input_scope=AnalyzerInputScope.CLOSURE,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            input_artifacts=(AnalyzerInputArtifact.SIDECAR,),
            default_severity="info",
            kinds=(
                "string_style.narrower_datatype",
                "string_style.generic_copy",
            ),
            category="heuristic",
        ),
        AnalyzerSpecTemplate(
            key="icf",
            name="ICF configuration",
            description=(
                "Checks every .icf connection file in the project. Each entry links "
                "an external value to a path inside a program.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- ICF program mismatch - the entry points to the wrong program.\n"
                "  Example: in UnitA.icf an entry references 'Program:UnitB'.\n"
                "\n"
                "- ICF unresolved path - the path does not exist in the program.\n"
                "  Example: an entry points to 'OpStart.MissingSignal.STATE_NO' "
                "which does not exist.\n"
                "\n"
                "- ICF invalid field path - the field path does not exist.\n"
                "  Example: 'Record.Nested.Nope' where 'Nope' is not a field of "
                "Record.\n"
                "\n"
                "- ICF reference case mismatch - the name uses the wrong letter "
                "case.\n"
                "  Example: a reference 'logValue' but the declared name is "
                "'LogValue'.\n"
                "\n"
                "- ICF unit tag mismatch - the unit tag does not match the "
                "unit.\n"
                "  Example: in [Unit UnitB] an entry points at 'Program:UnitA'.\n"
                "\n"
                "- ICF group tag mismatch - the group suffix is wrong.\n"
                "  Example: a group tag uses 'JournalData_Wrong' instead of "
                "'JournalData_DCStoMES'.\n"
                "\n"
                "- ICF missing journal field - a required identity field is "
                "missing from a DCStoMES or MEStoDCS group.\n"
                "  Example: a journal entry has CR_ID but no OPR_ID.\n"
                "\n"
                "- ICF unit structure drift - the unit layout has changed.\n"
                "  Example: a unit changed from SingleUnit to MultiUnit layout.\n"
                "\n"
                "- ICF value prefix inconsistency - the file uses different single-letter "
                "prefixes on different lines.\n"
                "  Example: one line uses 'A::Program:...' and another uses "
                "'B::Program:...'.\n"
                "\n"
                "- ICF program load failed - the referenced program could not be "
                "loaded.\n"
                "  Example: an .icf file references a program that cannot be "
                "read."
            ),
            module="sattlint.analyzers.icf.analyzer",
            entrypoint="run",
            version="2026-12-25-analyzer-metadata-1",
            input_scope=AnalyzerInputScope.PROJECT,
            output_granularity=AnalyzerOutputGranularity.PER_TARGET,
            input_artifacts=(
                AnalyzerInputArtifact.ICF,
                AnalyzerInputArtifact.ROOT_LISTING,
            ),
            kinds=(
                "icf.program_mismatch",
                "icf.unresolved_path",
                "icf.invalid_field_path",
                "icf.reference_case_mismatch",
                "icf.unit_tag_mismatch",
                "icf.group_tag_mismatch",
                "icf.missing_journal_field",
                "icf.unit_structure_drift",
                "icf.value_prefix_inconsistency",
                "icf.file_too_large",
                "icf.program_load_failed",
                "icf.issue",
            ),
            category="correctness",
            scope="per-run",
        ),
        AnalyzerSpecTemplate(
            key="sfc",
            name="SFC checks",
            description=(
                "Checks all SFC sequences (step diagrams).\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Missing initial step at sequence start - each sequence must "
                "begin with SEQINITSTEP.\n"
                "  Example: a sequence starts with SEQSTEP or SEQTRANSITION "
                "instead of SEQINITSTEP.\n"
                "\n"
                "- Unreachable sequence node - a step can never run.\n"
                "  Example: a step placed after a step that already ended the "
                "branch.\n"
                "\n"
                "- Unreachable transition - a transition can never fire.\n"
                "  Example: a transition placed after a step that already ended "
                "the branch.\n"
                "\n"
                "- Duplicate transition guard - two transitions have the same "
                "condition.\n"
                "  Example: TrA and TrB both wait for 'Ready == True'.\n"
                "\n"
                "- Self fork - a step or transition forks back to itself or to the "
                "step it belongs to.\n"
                "  Example: 'SEQTRANSITION Gate WAIT_FOR Ready SEQFORK Loop' where "
                "Loop is the transition's own step.\n"
                "\n"
                "- Cross-sequence fork - a fork targets an element in a different "
                "sequence.\n"
                "  Example: a transition in sequence 'Startup' forks to a step in "
                "sequence 'Running'."
            ),
            module="sattlint.analyzers.sfc",
            entrypoint="run",
            version="2026-12-25-analyzer-metadata-1",
            input_scope=AnalyzerInputScope.UNIT,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            kinds=(
                "sfc_missing_initial_step",
                "sfc_unreachable_sequence_node",
                "sfc_unreachable_transition",
                "sfc_duplicate_transition_guard",
                "sfc_self_fork",
                "sfc_cross_sequence_fork",
            ),
        ),
        AnalyzerSpecTemplate(
            key="comment-code",
            name="Commented-out code",
            description=(
                "Reads the source files and looks for SattLine code hidden inside "
                "comments.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Commented-out code - a comment contains real code.\n"
                "  Example: '(* IF Running THEN Running = False; ENDIF; *)'."
            ),
            module="sattlint.analyzers.comment_code",
            entrypoint="analyze_comment_code",
            version="2026-12-26-comment-code-ast-1",
            input_scope=AnalyzerInputScope.UNIT,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            result_cache_version="1",
            min_cache_runtime_ms=500.0,
            default_severity="info",
            kinds=("comment_code",),
            category="correctness",
        ),
        AnalyzerSpecTemplate(
            key="alarm-integrity",
            name="Alarm integrity",
            description=(
                "Checks the alarm blocks and the alarm flag writes.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Duplicate alarm tag - the same alarm tag is used by two "
                "alarms.\n"
                "  Example: Alarm1 and Alarm2 both use tag 'TEMP_HIGH'.\n"
                "\n"
                "- Duplicate message tag - two message sources compose the same "
                "tag from their parts.\n"
                "  Example: two OpMessage instances both compose 'AREA_PUMP1'.\n"
                "\n"
                "- Duplicate event tag - two event sources compose the same tag "
                "from their parts.\n"
                "  Example: two EventP2 instances both compose 'Area.Alarm1'.\n"
                "\n"
                "- Duplicate alarm condition - two alarms use the same "
                "condition.\n"
                "  Example: Alarm2 reuses the exact condition of Alarm1.\n"
                "\n"
                "- Alarm never cleared - an alarm flag is set but never reset.\n"
                "  Example: 'TempHigh = True;' with no later 'TempHigh = "
                "False;'."
            ),
            module="sattlint.analyzers.alarm_integrity",
            entrypoint="run",
            version="2026-12-26-contract-scope-batch-1",
            input_scope=AnalyzerInputScope.CLOSURE,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            input_artifacts=(AnalyzerInputArtifact.SIDECAR,),
            kinds=(
                "alarm.duplicate_tag",
                "alarm.duplicate_message_tag",
                "alarm.duplicate_event_tag",
                "alarm.duplicate_condition",
                "alarm.never_cleared",
            ),
        ),
        AnalyzerSpecTemplate(
            key="library-contracts",
            name="Library contracts",
            description=(
                "Checks the configured parameters of library module types against "
                "the contracts those types require.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- I/O module name mismatch: a hardware I/O module instance is "
                "configured with a Name parameter that does not match the instance "
                "name, so the rack will not find it under that name.\n"
                "  Example: a dim16 instance named 'Slot3' whose Name parameter is "
                "'Slot4'.\n"
                "\n"
                "- Invalid DispHeader usage: an operator display header is configured "
                "with a Usage value other than Control or Master.\n"
                "  Example: Usage set to 'Status'.\n"
                "\n"
                "Values that come from variables are skipped, because only written "
                "literals are checked."
            ),
            module="sattlint.analyzers.library_contracts",
            entrypoint="run",
            version="2026-12-26-contract-scope-batch-1",
            input_scope=AnalyzerInputScope.CLOSURE,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            input_artifacts=(AnalyzerInputArtifact.SIDECAR,),
            kinds=(
                "library.io_name_mismatch",
                "library.usage_value_invalid",
            ),
        ),
        AnalyzerSpecTemplate(
            key="cyclomatic-complexity",
            name="Cyclomatic complexity",
            description=(
                "Counts how many different paths the logic can take.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- High module complexity - a program or module has a scope with "
                "too many paths. The figure is the worst equation block or step, "
                "not the sum of all nested scopes.\n"
                "  Example: a program whose worst equation block has 11 paths "
                "when the limit is 10.\n"
                "\n"
                "- High step complexity - an SFC step has too many paths.\n"
                "  Example: a step with many nested IF branches.\n"
                "\n"
                "- High equation block complexity - an equation block has too "
                "many paths.\n"
                "  Example: an equation block with 12 paths when the limit is 10."
            ),
            module="sattlint.analyzers.cyclomatic_complexity",
            entrypoint="run",
            version="2026-12-25-analyzer-metadata-1",
            input_scope=AnalyzerInputScope.UNIT,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            result_cache_version="1",
            min_cache_runtime_ms=500.0,
            default_severity="info",
            kinds=(
                "module.cyclomatic_complexity",
                "step.cyclomatic_complexity",
                "equation.cyclomatic_complexity",
            ),
            category="style",
        ),
        AnalyzerSpecTemplate(
            key="same-cycle",
            name="Same-cycle hazards",
            description=(
                "Checks for conflicting accesses to the same variable in "
                "explicit parallel sequence branches. Shared access by ordinary "
                "modules alone is not reported.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Parallel read/write hazard - one parallel branch reads and "
                "another writes the same variable.\n"
                "  Example: a Writer branch does 'Shared = 1;' while a Reader "
                "branch does 'Temp = Shared;'.\n"
                "\n"
                "- Parallel write race - two parallel branches write the same "
                "variable.\n"
                "  Example: two PARALLELSEQ branches both write 'SharedOutput'."
            ),
            module="sattlint.analyzers.same_cycle",
            entrypoint="run",
            version="2026-12-25-analyzer-metadata-1",
            input_scope=AnalyzerInputScope.UNIT,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            kinds=(
                "same_cycle_parallel_read_write_hazard",
                "sfc_parallel_write_race",
            ),
        ),
        AnalyzerSpecTemplate(
            key="dataflow",
            name="Dataflow",
            description=(
                "Follows the values of variables through the code step by step.\n"
                "\n"
                "Finds:\n"
                "\n"
                "- Dead overwrite - a write is replaced before its value is ever "
                "read.\n"
                "  Example: 'Flag = True; Flag = Condition;'.\n"
                "\n"
                "- Conflicting constants - the same variable gets two different "
                "constant values in one path.\n"
                "  Example: 'Setpoint = 10;' then 'Setpoint = 20;'.\n"
                "\n"
                "- Condition always true - a condition is always true.\n"
                "  Example: 'IF RawInput >= 0 OR RawInput < 0'.\n"
                "\n"
                "- Condition always false - a condition is always false.\n"
                "  Example: 'IF RawInput < RawInput'.\n"
                "\n"
                "- Unreachable branch - a branch can never run.\n"
                "  Example: 'IF Level > 100 AND Level < 50'.\n"
                "\n"
                "- Self-compare condition - a variable is compared with itself.\n"
                "  Example: 'IF RawInput == RawInput'.\n"
                "\n"
                "- Stale :OLD read - :OLD is read after the value was written in "
                "this scan, so it still means the previous scan.\n"
                "  Example: 'Counter = Counter + 1; IF Counter:Old == 0'.\n"
                "\n"
                "- Implicit :NEW read - a State value is read after a write, but "
                ":NEW is missing.\n"
                "  Example: a transition waits for 'Level == 5' after an "
                "ENTERCODE wrote 'Level = 5;'.\n"
            ),
            module="sattlint.analyzers.dataflow",
            entrypoint="run",
            version="2026-12-26-dataflow-partition-1",
            input_scope=AnalyzerInputScope.UNIT,
            output_granularity=AnalyzerOutputGranularity.PER_UNIT,
            result_cache_version="1",
            kinds=(
                "dataflow.dead_overwrite",
                "dataflow.conflicting_constants",
                "dataflow.condition_always_true",
                "dataflow.condition_always_false",
                "dataflow.unreachable_branch",
                "dataflow.self_compare_condition",
                "dataflow.scan_cycle_stale_read",
                "dataflow.scan_cycle_implicit_new",
            ),
        ),
    )


__all__ = ["AnalyzerSpecTemplate", "default_spec_templates"]

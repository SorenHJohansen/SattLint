"""Synthetic parser-backed equivalence harness for analyzer and index behavior.

The harness writes a small draft/official project from inline synthetic sources
only. It captures normalized findings, parser index facts, and review changes
as typed immutable values so optimization phases can prove that behavior stayed
equivalent without depending on an external corpus baseline.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from sattlint.analyzers.framework import AnalysisContext
from sattlint.analyzers.shared.instance_paths import rewrite_typedef_paths
from sattlint.analyzers.variables import IssueKind, analyze_variables
from sattlint.application.checks import collect_run_checks_result
from sattlint.application.findings import build_source_index, extract_report_findings, locate_findings
from sattlint.application.inspect import definition_canonical_path, load_inspect_target
from sattlint.change_review import ChangeReviewResult
from sattlint.config.types import ConfigDict
from sattlint.findings.analysis import AnalysisFinding
from sattlint.parser_api import (
    BuiltinFunction,
    ProjectIndex,
    ResolvedCall,
    ResolvedDefinition,
    ResolvedReference,
    SattLineProject,
    SourceSpan,
)
from sattlint.project import loading as project_loading
from sattlint.project.io import load_project as load_project_file

__all__ = [
    "CountEntry",
    "FindingDiff",
    "FindingInventory",
    "FindingSignature",
    "IndexCallRecord",
    "IndexDefinitionRecord",
    "IndexReferenceRecord",
    "IndexSnapshot",
    "ReviewChangeSnapshot",
    "SyntheticProject",
    "assert_findings_equivalent",
    "capture_findings",
    "capture_index_snapshot",
    "capture_inspect_index_snapshot",
    "capture_production_findings",
    "capture_review_changes",
    "capture_review_index_snapshot",
    "capture_variables_for_issue_kinds",
    "compare_findings",
    "config_for_project",
    "filter_findings",
    "write_equivalence_project",
]

_HEADER = """\
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"
"""

_SHARED_TYPES = """\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Pair = RECORD DateCode_ 1
      Left: integer := 0;
      Right: integer := 0;
      StaleField: boolean := False;
   ENDDEF (*Pair*);

   Nested = RECORD DateCode_ 2
      Inner: Pair;
      Count: integer := 0;
   ENDDEF (*Nested*);

   RecNode = RECORD DateCode_ 3
      Value: integer := 0;
      Child: RecNode;
   ENDDEF (*RecNode*);

   UnusedRecord = RECORD DateCode_ 4
      Spare: integer := 0;
   ENDDEF (*UnusedRecord*);

LOCALVARIABLES
   SharedValue: integer := 0;
   SharedFlag: boolean := False;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

_ALPHA = """\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 2

TYPEDEFINITIONS
   InnerType = MODULEDEFINITION DateCode_ 20
   MODULEPARAMETERS
      InnerInput: integer;
   LOCALVARIABLES
      InnerOutput: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK InnerEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      InnerOutput = InnerInput;
   ENDDEF (*InnerType*);

LOCALVARIABLES
   CommonFlag: boolean := False;
   CommonValue: integer := 0;

SUBMODULES
   InnerSelf Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : InnerType (
      InnerInput => CommonValue);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

_BETA = """\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 3

TYPEDEFINITIONS
   OuterType = MODULEDEFINITION DateCode_ 30
   MODULEPARAMETERS
      OuterInput: integer;
   LOCALVARIABLES
      LocalOut: integer := 0;
      LocalRecord: Nested;
   SUBMODULES
      FirstInner Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : InnerType (
         InnerInput => OuterInput);
      SecondInner Invocation
         ( 0.5 , 0.0 , 0.0 , 0.4 , 0.4
          ) : InnerType (
         InnerInput => LocalRecord.Inner.Count);
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK OuterEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      LocalOut = OuterInput;
      LocalRecord.Inner.Left = LocalOut;
   ENDDEF (*OuterType*);

LOCALVARIABLES
   CommonFlag: boolean := True;
   CommonValue: integer := 1;

SUBMODULES
   OuterSelf Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : OuterType (
      OuterInput => CommonValue);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

_LIBRARY = """\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 4

TYPEDEFINITIONS
   LibraryWorker = MODULEDEFINITION DateCode_ 40
   MODULEPARAMETERS
      WorkerInput: integer;
   LOCALVARIABLES
      WorkerOutput: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK WorkerEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      WorkerOutput = WorkerInput;
   ENDDEF (*LibraryWorker*);

LOCALVARIABLES
   LibrarySignal: integer := 0;
   LibraryResult: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK LibEq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      LibraryResult = LibrarySignal;
ENDDEF (*BasePicture*);
"""

_MAIN_TEMPLATE = """\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 5

TYPEDEFINITIONS
   LocalRecord = RECORD DateCode_ 50
      Used: integer := 0;
      Written: boolean := False;
      Stale: boolean := False;
   ENDDEF (*LocalRecord*);

LOCALVARIABLES
   LocalData: LocalRecord;
   CommonFlag: boolean := False;
   SharedValue: integer := 0;
   NestedData: Nested;
   RecRoot: RecNode;
   UnusedValue: integer := 0;
   WriteOnly: integer := 0;
   ResetCounter: integer := 0;
   ResetOther: integer := 0;
   ResetValue: integer := 1;
   SeqResetOld: boolean := False;
   SharedOutput: integer := 0;
   StartCmd: boolean := False;
   DataOut: integer := 0;

SUBMODULES
   FirstOuter Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : OuterType (
      OuterInput => SharedValue);
   SecondOuter Invocation
      ( 0.5 , 0.0 , 0.0 , 0.4 , 0.4
       ) : OuterType (
      OuterInput => NestedData.Inner.Count);
   InstalledWorker Invocation
      ( 0.0 , 0.5 , 0.0 , 0.4 , 0.4
       ) : LibraryWorker (
      WorkerInput => RecRoot.Value);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      WriteOnly = 5;
      LocalData.Used = SharedValue;
      LocalData.Written = True;
      NestedData.Inner.Left = SharedValue;
      RecRoot.Value = SharedValue;
      DataOut = NestedData.Inner.Left + RecRoot.Child.Value;
      IF 1 == 2 THEN
         DataOut = 3;
      ENDIF;
      DataOut = 7;
      DataOut = {data_out};
      DataOut = ABS(DataOut);
      IF 1 == 1 THEN
         SharedValue = SharedValue + 1;
      ENDIF;

   EQUATIONBLOCK Reset COORD 0.0, 0.5 OBJSIZE 1.0, 0.25 :
      IF NOT OpSeq.Reset THEN
         ResetCounter = ResetValue;
      ELSIF NOT SeqResetOld THEN
         ResetOther = ResetValue;
      ENDIF;
      SeqResetOld = OpSeq.Reset;

   SEQUENCE OpSeq (SeqControl, SeqTimer) COORD 0.0, 0.5 OBJSIZE 1.0, 0.5
      SEQINITSTEP Init
      SEQTRANSITION TrDone WAIT_FOR False
   ENDSEQUENCE

   SEQUENCE StepFirstSeq (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQSTEP Early
      SEQTRANSITION StepDone WAIT_FOR True
      SEQSTEP Late
      SEQTRANSITION StepBack WAIT_FOR False
   ENDSEQUENCE

   SEQUENCE RaceSeq (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP RaceInit
         ENTERCODE
            SharedOutput = 0;
      SEQTRANSITION RaceStart WAIT_FOR StartCmd
      SEQSTEP RaceFork
         ENTERCODE
            SharedOutput = 0;
      SEQTRANSITION RaceForkNext WAIT_FOR True
      PARALLELSEQ
         SEQSTEP BranchRead
            ACTIVECODE
               DataOut = SharedOutput;
         SEQTRANSITION BranchReadDone WAIT_FOR True
         SEQSTEP ReadDone
      PARALLELBRANCH
         SEQSTEP BranchWrite
            ACTIVECODE
               SharedOutput = 1;
         SEQTRANSITION BranchWriteDone WAIT_FOR True
         SEQSTEP WriteDone
      ENDPARALLEL
      SEQTRANSITION RaceMerge WAIT_FOR True
      SEQSTEP RaceEnd
         ENTERCODE
            StartCmd = False;
      SEQTRANSITION RaceReset WAIT_FOR NOT StartCmd
   ENDSEQUENCE

ENDDEF (*BasePicture*);
"""


@dataclass(frozen=True, slots=True)
class SyntheticProject:
    """Paths and target names of the inline parser-backed fixture."""

    root: Path
    project_file: Path
    program_dir: Path
    library_dir: Path
    program_target: str = "MainUnit"
    library_target: str = "LibraryUnit"
    targets: tuple[str, ...] = ("MainUnit", "LibraryUnit")


@dataclass(frozen=True, slots=True)
class FindingSignature:
    """Comparable identity of one normalized finding."""

    analyzer: str
    kind: str
    module_path: tuple[str, ...]
    variable: str | None
    field_path: str | None
    role: str | None
    site: str | None
    file: str | None
    line: int | None
    column: int | None
    message: str
    data_key: str

    def sort_key(self) -> tuple[object, ...]:
        return (
            self.analyzer,
            self.kind,
            self.module_path,
            self.variable or "",
            self.field_path or "",
            self.role or "",
            self.site or "",
            self.file or "",
            self.line or 0,
            self.column or 0,
            self.message,
            self.data_key,
        )


@dataclass(frozen=True, slots=True)
class CountEntry:
    """A count grouped by analyzer or finding kind."""

    key: str
    count: int


@dataclass(frozen=True, slots=True)
class FindingInventory:
    """Ordered findings and their counts."""

    findings: tuple[FindingSignature, ...]
    counts: tuple[CountEntry, ...]

    @property
    def total(self) -> int:
        return len(self.findings)

    def count_for(self, key: str) -> int:
        for entry in self.counts:
            if entry.key == key:
                return entry.count
        return 0


@dataclass(frozen=True, slots=True)
class FindingDiff:
    """Differences between two finding inventories."""

    only_in_first: tuple[FindingSignature, ...]
    only_in_second: tuple[FindingSignature, ...]
    count_mismatches: tuple[tuple[str, int, int], ...]

    @property
    def equivalent(self) -> bool:
        return not (self.only_in_first or self.only_in_second or self.count_mismatches)


@dataclass(frozen=True, slots=True)
class IndexDefinitionRecord:
    order: int
    key: str
    canonical_path: str
    display_path: str
    kind: str
    module_path: tuple[str, ...]
    field_path: tuple[str, ...]
    name: str
    datatype: str | None
    file: str | None
    library: str | None
    line: int | None
    column: int | None
    start: int | None
    end: int | None


@dataclass(frozen=True, slots=True)
class IndexReferenceRecord:
    order: int
    text: str
    kind: str
    role: str
    mode: str
    module_path: tuple[str, ...]
    file: str | None
    library: str | None
    line: int
    column: int
    length: int
    target_key: str | None
    unresolved_reason: str | None
    origin: str


@dataclass(frozen=True, slots=True)
class IndexCallParameterRecord:
    name: str
    datatype: str
    direction: str


@dataclass(frozen=True, slots=True)
class IndexCallRecord:
    order: int
    name: str
    target: str | None
    call_kind: str
    module_path: tuple[str, ...]
    instance_path: tuple[str, ...]
    file: str | None
    library: str | None
    line: int
    column: int
    length: int
    unresolved_reason: str | None
    signature: tuple[IndexCallParameterRecord, ...] | None


@dataclass(frozen=True, slots=True)
class IndexSnapshot:
    """Canonical parser index facts for inspect and review parity checks."""

    root_name: str
    definitions: tuple[IndexDefinitionRecord, ...]
    references: tuple[IndexReferenceRecord, ...]
    calls: tuple[IndexCallRecord, ...]


@dataclass(frozen=True, slots=True)
class ReviewChangeSnapshot:
    symbol: str
    module_path: tuple[str, ...]
    kind: str
    detail: str
    official: str | None
    draft: str | None
    file: str | None
    line: int | None
    column: int | None


def _write_unit(
    directory: Path,
    name: str,
    draft_text: str,
    *,
    official_text: str | None = None,
    dependencies: Sequence[str] = (),
) -> None:
    draft_source = _HEADER.format(name=name) + draft_text
    official_source = _HEADER.format(name=name) + (official_text if official_text is not None else draft_text)
    (directory / f"{name}.s").write_text(draft_source, encoding="utf-8", newline="\n")
    (directory / f"{name}.x").write_text(official_source, encoding="utf-8", newline="\n")
    if dependencies:
        listing = "\n".join(dependencies) + "\n"
        (directory / f"{name}.l").write_text(listing, encoding="utf-8", newline="\n")
        (directory / f"{name}.z").write_text(listing, encoding="utf-8", newline="\n")


def write_equivalence_project(root: Path) -> SyntheticProject:
    """Write the inline synthetic project under *root* and return its layout."""
    program_dir = root / "programs"
    library_dir = root / "libs"
    program_dir.mkdir(parents=True)
    library_dir.mkdir(parents=True)
    _write_unit(library_dir, "SharedTypes", _SHARED_TYPES)
    _write_unit(library_dir, "AlphaLib", _ALPHA, dependencies=("SharedTypes",))
    _write_unit(library_dir, "BetaLib", _BETA, dependencies=("SharedTypes", "AlphaLib"))
    _write_unit(library_dir, "LibraryUnit", _LIBRARY, dependencies=("SharedTypes",))
    draft_main = _MAIN_TEMPLATE.format(data_out="9").replace("DateCode_ 5", "DateCode_ 6", 1)
    official_main = _MAIN_TEMPLATE.format(data_out="8")
    _write_unit(
        program_dir,
        "MainUnit",
        draft_main,
        official_text=official_main,
        dependencies=("SharedTypes", "AlphaLib", "BetaLib", "LibraryUnit"),
    )
    project_file = root / "equivalence.slproj"
    project_file.write_text(
        "\n".join(
            [
                "slproj_version = 2",
                'analyzed_programs_and_libraries = ["MainUnit", "LibraryUnit"]',
                'analyzers = ["variables", "datatype-fields", "dataflow", "same-cycle", "sfc"]',
                'mode = "draft"',
                f"program_dir = {json.dumps(program_dir.resolve().as_posix())}",
                f"ABB_lib_dir = {json.dumps(library_dir.resolve().as_posix())}",
                'icf_dir = ""',
                "other_lib_dirs = []",
                "",
                "[string_capacities]",
                "identstring = 15",
                "tagstring = 30",
                "string = 40",
                "linestring = 80",
                "maxstring = 140",
                "",
                "[analysis]",
                "",
            ]
        ),
        encoding="utf-8",
        newline="\n",
    )
    return SyntheticProject(root=root, project_file=project_file, program_dir=program_dir, library_dir=library_dir)


def config_for_project(project: SyntheticProject) -> ConfigDict:
    """The effective configuration for the synthetic project file."""
    return load_project_file(project.project_file).to_default_merged_config_dict()


def _data_text(finding: AnalysisFinding, key: str) -> str | None:
    value = finding.data.get(key)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    if value is None:
        return None
    return str(value)


def _canonical_data(finding: AnalysisFinding) -> str:
    return json.dumps(finding.data, sort_keys=True, default=str)


def _finding_signature(finding: AnalysisFinding, *, analyzer: str) -> FindingSignature:
    variable = _data_text(finding, "variable_name") or _data_text(finding, "variable")
    field_path = _data_text(finding, "field_path")
    role = _data_text(finding, "declaration_role") or _data_text(finding, "role")
    data_site = _data_text(finding, "site")
    location_site = None
    if finding.file is not None and finding.line is not None:
        location_site = f"{finding.file}:{finding.line}"
        if finding.column is not None:
            location_site = f"{location_site}:{finding.column}"
    site = data_site if data_site is not None else location_site
    return FindingSignature(
        analyzer=analyzer,
        kind=finding.kind,
        module_path=finding.module_path,
        variable=variable,
        field_path=field_path,
        role=role,
        site=site,
        file=finding.file,
        line=finding.line,
        column=finding.column,
        message=finding.message,
        data_key=_canonical_data(finding),
    )


def _inventory(signatures: Sequence[FindingSignature]) -> FindingInventory:
    ordered = tuple(sorted(signatures, key=lambda item: item.sort_key()))
    by_analyzer = Counter(item.analyzer for item in ordered)
    by_kind = Counter(item.kind for item in ordered)
    counts = tuple(
        sorted(
            [*(CountEntry(key=key, count=value) for key, value in by_analyzer.items())],
            key=lambda entry: entry.key,
        )
    )
    kind_counts = tuple(CountEntry(key=key, count=value) for key, value in sorted(by_kind.items()))
    return FindingInventory(findings=ordered, counts=(*counts, *kind_counts))


def capture_findings(
    grouped_findings: Sequence[tuple[str, Sequence[AnalysisFinding]]],
    *,
    issue_kinds: Collection[str] | None = None,
) -> FindingInventory:
    """Normalize findings from analyzer-keyed groups into an inventory."""
    selected_kinds = None if issue_kinds is None else {kind.casefold() for kind in issue_kinds}
    signatures: list[FindingSignature] = []
    for analyzer, findings in grouped_findings:
        for finding in findings:
            if selected_kinds is not None and finding.kind.casefold() not in selected_kinds:
                continue
            signatures.append(_finding_signature(finding, analyzer=analyzer))
    return _inventory(signatures)


def capture_production_findings(
    project: SyntheticProject,
    *,
    analyzer_keys: Sequence[str] | None = None,
) -> FindingInventory:
    """Run the production checks pipeline and capture normalized findings."""
    cfg = config_for_project(project)
    keys = (
        list(analyzer_keys)
        if analyzer_keys is not None
        else ["variables", "datatype-fields", "dataflow", "same-cycle", "sfc"]
    )
    result = collect_run_checks_result(
        cfg,
        keys,
        use_cache=False,
        refresh_ast=False,
        persist_run=False,
        self_check_fn=lambda _cfg: True,
        emit_output=None,
        report_detail="none",
    )
    grouped: list[tuple[str, Sequence[AnalysisFinding]]] = []
    for target in result.targets:
        if target.is_pseudo:
            continue
        for analyzer in target.analyzers:
            grouped.append((analyzer.key, analyzer.findings))
    return capture_findings(grouped)


def capture_variables_for_issue_kinds(
    project: SyntheticProject,
    *,
    issue_kinds: Collection[IssueKind | str] | None,
    target_name: str | None = None,
) -> FindingInventory:
    """Run variables directly with a selected issue-kind subset."""
    cfg = config_for_project(project)
    selected_targets = (target_name,) if target_name is not None else project.targets
    findings: list[AnalysisFinding] = []
    for selected in selected_targets:
        target = load_inspect_target(cfg, selected)
        is_library = selected == project.library_target
        context = AnalysisContext(
            base_picture=target.base_picture,
            graph=target.graph,
            target_is_library=is_library,
        )
        report = analyze_variables(
            target.base_picture,
            analysis_context=context,
            analyzed_target_is_library=is_library,
            selected_issue_kinds=None if issue_kinds is None else set(issue_kinds),
        )
        rewritten = rewrite_typedef_paths(list(report.issues), target.base_picture)
        report = replace(report, issues=rewritten)
        extracted = extract_report_findings(report, default_name=target.target_name)
        source_index = build_source_index(unit_file=target.entry_file, source_files=target.graph.view.source_files())
        findings.extend(locate_findings(extracted, source_index))
    return capture_findings([("variables", findings)])


def filter_findings(inventory: FindingInventory, *, issue_kinds: Collection[str]) -> FindingInventory:
    """Keep only findings whose kind is in *issue_kinds*, rebuilding counts."""
    selected = {kind.casefold() for kind in issue_kinds}
    return _inventory([finding for finding in inventory.findings if finding.kind.casefold() in selected])


def compare_findings(first: FindingInventory, second: FindingInventory) -> FindingDiff:
    """Return signature and count differences between two inventories."""
    first_counts = Counter(first.findings)
    second_counts = Counter(second.findings)
    only_first = tuple(sorted((first_counts - second_counts).elements(), key=lambda item: item.sort_key()))
    only_second = tuple(sorted((second_counts - first_counts).elements(), key=lambda item: item.sort_key()))
    mismatches: list[tuple[str, int, int]] = []
    keys = sorted({entry.key for entry in (*first.counts, *second.counts)})
    for key in keys:
        first_value = first.count_for(key)
        second_value = second.count_for(key)
        if first_value != second_value:
            mismatches.append((key, first_value, second_value))
    return FindingDiff(only_in_first=only_first, only_in_second=only_second, count_mismatches=tuple(mismatches))


def assert_findings_equivalent(first: FindingInventory, second: FindingInventory) -> None:
    """Raise when two finding inventories differ."""
    diff = compare_findings(first, second)
    if diff.equivalent:
        return
    details = [
        f"first={len(first.findings)} second={len(second.findings)}",
        f"only-first={len(diff.only_in_first)}",
        f"only-second={len(diff.only_in_second)}",
        f"count-mismatches={diff.count_mismatches}",
    ]
    raise AssertionError("finding inventories differ: " + ", ".join(details))


def _span_values(span: SourceSpan | None) -> tuple[int | None, int | None, int | None, int | None]:
    if span is None:
        return None, None, None, None
    return span.line, span.column, span.start, span.end


def _call_signature(signature: BuiltinFunction | None) -> tuple[IndexCallParameterRecord, ...] | None:
    if signature is None:
        return None
    return tuple(
        IndexCallParameterRecord(
            name=parameter.name,
            datatype=parameter.datatype,
            direction=str(parameter.direction),
        )
        for parameter in signature.parameters
    )


def _definition_record(order: int, definition: ResolvedDefinition) -> IndexDefinitionRecord:
    line, column, start, end = _span_values(definition.span)
    return IndexDefinitionRecord(
        order=order,
        key=definition.key,
        canonical_path=definition_canonical_path(definition),
        display_path=definition.display_path,
        kind=definition.kind.value,
        module_path=definition.module_path,
        field_path=definition.field_path,
        name=definition.name,
        datatype=definition.datatype,
        file=definition.file,
        library=definition.library,
        line=line,
        column=column,
        start=start,
        end=end,
    )


def _reference_record(order: int, reference: ResolvedReference) -> IndexReferenceRecord:
    return IndexReferenceRecord(
        order=order,
        text=reference.text,
        kind=reference.kind.value,
        role=reference.role.value,
        mode=reference.mode.value,
        module_path=reference.module_path,
        file=reference.file,
        library=reference.library,
        line=reference.line,
        column=reference.column,
        length=reference.length,
        target_key=reference.target_key,
        unresolved_reason=None if reference.unresolved_reason is None else reference.unresolved_reason.value,
        origin=reference.origin.value,
    )


def _call_record(order: int, call: ResolvedCall) -> IndexCallRecord:
    return IndexCallRecord(
        order=order,
        name=call.name,
        target=call.target,
        call_kind=call.call_kind.value,
        module_path=call.module_path,
        instance_path=call.instance_path,
        file=call.file,
        library=call.library,
        line=call.line,
        column=call.column,
        length=call.length,
        unresolved_reason=None if call.unresolved_reason is None else call.unresolved_reason.value,
        signature=_call_signature(call.signature),
    )


def capture_index_snapshot(project: SattLineProject, root_name: str) -> IndexSnapshot:
    """Capture ordering, definitions, locations, references, and call signatures."""
    index: ProjectIndex = project.index
    definitions = tuple(_definition_record(order, item) for order, item in enumerate(index.definitions))
    references = tuple(_reference_record(order, item) for order, item in enumerate(index.references))
    calls = tuple(_call_record(order, item) for order, item in enumerate(index.calls))
    return IndexSnapshot(root_name=root_name, definitions=definitions, references=references, calls=calls)


def capture_inspect_index_snapshot(project: SyntheticProject, *, target_name: str | None = None) -> IndexSnapshot:
    """Load through the inspect read-only path and capture the index."""
    cfg = config_for_project(project)
    selected = target_name or project.program_target
    target = load_inspect_target(cfg, selected)
    return capture_index_snapshot(target.project, selected)


def capture_review_index_snapshot(project: SyntheticProject, *, target_name: str | None = None) -> IndexSnapshot:
    """Load through the Change Review loader path and capture the index."""
    cfg = config_for_project(project)
    selected = target_name or project.program_target
    review_cfg = cfg.copy()
    review_cfg["mode"] = "draft"
    _root_bp, graph = project_loading.load_program_ast(review_cfg, selected)
    parser_project = graph.project
    if not parser_project.programs():
        raise RuntimeError(f"review load did not retain a parser project for {selected!r}")
    return capture_index_snapshot(parser_project, selected)


def capture_review_changes(result: ChangeReviewResult) -> tuple[ReviewChangeSnapshot, ...]:
    """Capture the semantic review changes in review order."""
    changes: list[ReviewChangeSnapshot] = []
    for change in result.review.changes:
        location = change.location
        changes.append(
            ReviewChangeSnapshot(
                symbol=change.symbol,
                module_path=change.module_path,
                kind=change.kind.value,
                detail=change.detail,
                official=None if change.official is None else str(change.official),
                draft=None if change.draft is None else str(change.draft),
                file=None if location is None else location.file,
                line=None if location is None else location.line,
                column=None if location is None else location.column,
            )
        )
    return tuple(changes)

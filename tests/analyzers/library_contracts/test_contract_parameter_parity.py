# pyright: reportPrivateUsage=false
"""Parser-backed parity checks for analyzer parameter contracts.

Each test loads a small synthetic project through the production loader so the
library contract check and alarm integrity analyzer read the parser's module
contracts and parameter bindings over a real loaded project graph.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from sattlint.analyzers.alarm_integrity import (
    AlarmIntegrityAnalyzer,
)
from sattlint.analyzers.alarm_integrity import (
    analyze_alarm_integrity as analyze_alarm_integrity_report,
)
from sattlint.analyzers.alarm_integrity import (
    run as run_alarm_integrity,
)
from sattlint.analyzers.framework import AnalysisContext
from sattlint.analyzers.library_contracts import (
    analyze_library_contracts,
)
from sattlint.analyzers.library_contracts import (
    run as run_library_contracts,
)
from sattlint.analyzers.library_contracts._mappings import ContractResolver
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture, ModuleTypeDef, ModuleTypeInstance
from sattlint.utils.casefolding import identifier_key
from tests.helpers.project_loading import load_target_project

_HEADER = """\
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"
"""

_LIBRARY_SOURCE = """\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
TYPEDEFINITIONS
   DispHeader = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      Usage: identstring := "Control";
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*DispHeader*);

   EventDetector1 = MODULEDEFINITION DateCode_ 3
   MODULEPARAMETERS
      Tag: tagstring;
      Severity: integer := 2;
      Condition: boolean;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*EventDetector1*);
SUBMODULES
   LocalHeader Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : DispHeader (
      Usage => "Master");
   LocalDetector Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : EventDetector1 (
      Tag => "Lib.Tag",
      Condition => LibCond);

LOCALVARIABLES
   LibCond: boolean := False;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""

_ROOT_SOURCE = """\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   ConfiguredUsage: identstring := "Control";
   GlobalName: GLOBAL identstring := "Global";
   LocalCond: boolean := True;
   GlobalCond: GLOBAL boolean := False;
SUBMODULES
   HeaderDefault Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : DispHeader;
   HeaderBad Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : DispHeader (
      Usage => "Status");
   HeaderVar Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : DispHeader (
      Usage => ConfiguredUsage);
   HeaderGlobal Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : DispHeader (
      Usage => GLOBAL GlobalName);
   AlarmDupA Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : EventDetector1 (
      Tag => "Unit.Temp.High",
      Condition => LocalCond);
   AlarmDupB Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : EventDetector1 (
      Tag => "Unit.Temp.High",
      Condition => GLOBAL GlobalCond);
   AlarmDefault Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : EventDetector1 (
      Tag => "Unit.Temp.Low",
      Condition => LocalCond);
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""


@dataclass(frozen=True, slots=True)
class ContractProject:
    """A loaded synthetic project with library-owned module types."""

    base_picture: BasePicture
    graph: ProjectGraph

    def instance(self, name: str) -> ModuleTypeInstance:
        return next(
            item
            for item in self.base_picture.submodules or ()
            if isinstance(item, ModuleTypeInstance) and identifier_key(item.header.name) == identifier_key(name)
        )

    def moduletype(self, name: str) -> ModuleTypeDef:
        return next(
            item
            for item in self.base_picture.moduletype_defs or ()
            if identifier_key(item.name) == identifier_key(name)
        )

    @property
    def root_name(self) -> str:
        return self.base_picture.header.name


def _write_unit(directory: Path, name: str, source: str, *, dependencies: tuple[str, ...] = ()) -> Path:
    path = directory / f"{name}.s"
    path.write_text(_HEADER.format(name=name) + source, encoding="utf-8", newline="\n")
    if dependencies:
        (directory / f"{name}.l").write_text("\n".join(dependencies) + "\n", encoding="utf-8", newline="\n")
    return path


@pytest.fixture
def project(tmp_path: Path) -> ContractProject:
    _write_unit(tmp_path, "Lib", _LIBRARY_SOURCE)
    root_path = _write_unit(tmp_path, "Root", _ROOT_SOURCE, dependencies=("Lib",))
    base_picture, graph = load_target_project(root_path)
    return ContractProject(base_picture=base_picture, graph=graph)


def test_library_contract_parameter_values_follow_parser_facts(project: ContractProject) -> None:
    resolver = ContractResolver(project.base_picture, project.graph)
    header = project.moduletype("DispHeader")
    root = project.root_name

    default = resolver.parameter_value(
        project.instance("HeaderDefault"),
        header,
        "Usage",
        module_path=[root, "HeaderDefault"],
    )
    assert (default.kind, default.value, default.display) == ("default", "control", "'Control'")

    literal = resolver.parameter_value(
        project.instance("HeaderBad"),
        header,
        "Usage",
        module_path=[root, "HeaderBad"],
    )
    assert (literal.kind, literal.value, literal.display) == ("literal", "status", "Status")

    reference = resolver.parameter_value(
        project.instance("HeaderVar"),
        header,
        "Usage",
        module_path=[root, "HeaderVar"],
    )
    assert (reference.kind, reference.value, reference.display) == (
        "reference",
        identifier_key("ConfiguredUsage"),
        "ConfiguredUsage",
    )

    global_reference = resolver.parameter_value(
        project.instance("HeaderGlobal"),
        header,
        "Usage",
        module_path=[root, "HeaderGlobal"],
    )
    assert (global_reference.kind, global_reference.value, global_reference.display) == (
        "reference",
        identifier_key("GlobalName"),
        "GLOBAL GlobalName",
    )

    unresolved = resolver.parameter_value(
        project.instance("HeaderDefault"),
        header,
        "Usage",
        module_path=[root, "Missing"],
    )
    assert (unresolved.kind, unresolved.value, unresolved.display) == ("unknown", None, "Usage is not configured")

    non_parameter = resolver.parameter_value(
        project.instance("HeaderDefault"),
        header,
        "ConfiguredUsage",
        module_path=[root, "HeaderDefault"],
    )
    assert (non_parameter.kind, non_parameter.value, non_parameter.display) == (
        "unknown",
        None,
        "ConfiguredUsage is not configured",
    )

    unresolved_typedef = resolver.parameter_value(
        project.instance("HeaderDefault"),
        header,
        "Usage",
        module_path=[root, "TypeDef:Missing", "Header1"],
    )
    assert (unresolved_typedef.kind, unresolved_typedef.value, unresolved_typedef.display) == (
        "unknown",
        None,
        "Usage is not configured",
    )


def test_library_contracts_cover_library_owned_types_from_the_loaded_graph(project: ContractProject) -> None:
    report = analyze_library_contracts(project.base_picture, graph=project.graph)
    expected = (
        "library.usage_value_invalid",
        [project.root_name, "HeaderBad"],
        "DispHeader Usage 'Status' is not one of the documented values 'Control' or 'Master'.",
    )
    assert [(issue.kind, issue.module_path, issue.message) for issue in report.issues] == [expected]

    context_report = run_library_contracts(AnalysisContext(project.base_picture, graph=project.graph))
    assert [(issue.kind, issue.module_path, issue.message) for issue in context_report.issues] == [expected]


def test_alarm_integrity_parameter_values_follow_parser_facts(project: ContractProject) -> None:
    analyzer = AlarmIntegrityAnalyzer(project.base_picture, graph=project.graph)
    env = analyzer._merge_env({}, project.base_picture.localvariables)
    detector = project.moduletype("EventDetector1")
    root = project.root_name

    tag = analyzer._get_parameter_value(
        project.instance("AlarmDupA"),
        detector,
        env,
        "tag",
        module_path=[root, "AlarmDupA"],
    )
    assert (tag.status, tag.value, tag.source, tag.signature) == (
        "resolved",
        "Unit.Temp.High",
        "literal parameter mapping",
        "literal:unit.temp.high",
    )

    severity = analyzer._get_parameter_value(
        project.instance("AlarmDupA"),
        detector,
        env,
        "severity",
        module_path=[root, "AlarmDupA"],
    )
    assert (severity.status, severity.value, severity.signature) == ("resolved", 2, "literal:2")
    assert severity.source is not None
    assert severity.source.startswith("default parameter value on ")
    assert severity.source.endswith("EventDetector1 (Lib.s)")

    local_condition = analyzer._get_parameter_value(
        project.instance("AlarmDupA"),
        detector,
        env,
        "condition",
        module_path=[root, "AlarmDupA"],
    )
    assert (local_condition.status, local_condition.value, local_condition.source, local_condition.reference_kind) == (
        "resolved",
        True,
        "init value of variable LocalCond",
        "local",
    )

    global_condition = analyzer._get_parameter_value(
        project.instance("AlarmDupB"),
        detector,
        env,
        "condition",
        module_path=[root, "AlarmDupB"],
    )
    assert (
        global_condition.status,
        global_condition.source,
        global_condition.signature,
        global_condition.reference_kind,
    ) == ("reference", "GLOBAL GlobalCond", identifier_key("GlobalCond"), "global")

    unresolved = analyzer._get_parameter_value(
        project.instance("AlarmDupA"),
        detector,
        env,
        "tag",
        module_path=[root, "Missing"],
    )
    assert unresolved.status == "unknown"


def test_alarm_integrity_reads_library_owned_types_and_forwards_context_graph(project: ContractProject) -> None:
    report = analyze_alarm_integrity_report(project.base_picture, graph=project.graph)
    tag_issues = [issue for issue in report.issues if issue.kind == "alarm.duplicate_tag"]
    assert {tuple(issue.module_path or ()) for issue in tag_issues} == {
        (project.root_name, "AlarmDupA"),
        (project.root_name, "AlarmDupB"),
    }
    assert all("Unit.Temp.High" in issue.message for issue in tag_issues)
    condition_issues = [issue for issue in report.issues if issue.kind == "alarm.duplicate_condition"]
    assert {tuple(issue.module_path or ()) for issue in condition_issues} == {
        (project.root_name, "AlarmDefault"),
        (project.root_name, "AlarmDupA"),
    }

    context_report = run_alarm_integrity(AnalysisContext(project.base_picture, graph=project.graph))
    assert [(issue.kind, issue.module_path, issue.message) for issue in context_report.issues] == [
        (issue.kind, issue.module_path, issue.message) for issue in report.issues
    ]

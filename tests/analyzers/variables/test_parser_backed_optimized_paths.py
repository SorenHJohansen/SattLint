"""Parser-backed regression evidence for the optimized variable analysis paths.

The generated source exercises repeated module-type instances, a three-hop
parameter alias chain, and nested record field mappings in one parse. The
assertions cover the shared result of those paths rather than the private
bookkeeping that implements the optimizations.
"""

from __future__ import annotations

from sattlint.analyzers.variables import IssueKind, VariablesAnalyzer
from sattlint.parser_api import parse_source_text
from sattlint.reporting.variables_report import NeverReadIssue

SOURCE = """
"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: OptimizedPaths"
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   ConfigPair = RECORD DateCode_ 1
      Count: integer := 0;
      Active: boolean := False;
      Spare: boolean := False;
   ENDDEF (*ConfigPair*);

   ConfigState = RECORD DateCode_ 2
      Group: ConfigPair;
      Other: integer := 0;
   ENDDEF (*ConfigState*);

TYPEDEFINITIONS
   LeafType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      LeafInput: integer;
   LOCALVARIABLES
      LeafSink: integer;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      LeafSink = LeafInput;
   ENDDEF (*LeafType*);

   MiddleType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      MiddleInput: integer;
   SUBMODULES
      FirstLeaf Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : LeafType (LeafInput => MiddleInput);
      SecondLeaf Invocation
         ( 0.5 , 0.0 , 0.0 , 0.4 , 0.4
          ) : LeafType (LeafInput => MiddleInput);
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*MiddleType*);

   OuterType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      OuterInput: integer;
   SUBMODULES
      FirstMiddle Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : MiddleType (MiddleInput => OuterInput);
      SecondMiddle Invocation
         ( 0.5 , 0.0 , 0.0 , 0.4 , 0.4
          ) : MiddleType (MiddleInput => OuterInput);
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*OuterType*);

   PanelType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Enabled: boolean;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Enabled = Enabled;
   ENDDEF (*PanelType*);

LOCALVARIABLES
   RootSignal: integer := 0;
   UnusedSignal: integer := 0;
   Config: ConfigState;

SUBMODULES
   OuterA Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : OuterType (OuterInput => RootSignal);
   OuterB Invocation
      ( 0.5 , 0.0 , 0.0 , 0.4 , 0.4
       ) : OuterType (OuterInput => RootSignal);
   OuterC Invocation
      ( 0.0 , 0.5 , 0.0 , 0.4 , 0.4
       ) : OuterType (OuterInput => Config.Group.Count);
   PanelA Invocation
      ( 0.5 , 0.5 , 0.0 , 0.4 , 0.4
       ) : PanelType (Enabled => Config.Group.Active);
   PanelB Invocation
      ( 0.8 , 0.5 , 0.0 , 0.4 , 0.4
       ) : PanelType (Enabled => Config.Group.Active);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BasePicture*);
"""


def test_repeated_instances_alias_chains_and_nested_mappings_reach_the_root() -> None:
    base_picture = parse_source_text(SOURCE)
    analyzer = VariablesAnalyzer(base_picture)
    issues = analyzer.run()
    variables = {variable.name: variable for variable in base_picture.localvariables}

    root_usage = analyzer.get_usage(variables["RootSignal"])
    unused_usage = analyzer.get_usage(variables["UnusedSignal"])
    config_usage = analyzer.get_usage(variables["Config"])

    assert root_usage.read is True
    assert unused_usage.read is False
    assert config_usage.read is True
    assert "Group.Count" in config_usage.field_reads
    assert "Group.Active" in config_usage.field_reads
    assert "Group.Spare" not in config_usage.field_reads
    assert "Other" not in config_usage.field_reads

    never_read = {issue.variable.name for issue in issues if isinstance(issue, NeverReadIssue)}
    assert never_read == {"LeafSink"}
    unused = {issue.variable.name for issue in issues if issue.kind is IssueKind.UNUSED}
    assert "UnusedSignal" in unused
    assert "RootSignal" not in unused
    assert sum(1 for issue in issues if issue.kind is IssueKind.NEVER_READ and issue.variable.name == "LeafSink") == 1

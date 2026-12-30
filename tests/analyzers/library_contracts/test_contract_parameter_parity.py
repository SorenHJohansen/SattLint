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
from sattlint.analyzers.library_contracts._identity import LibraryContractIdentityChecker
from sattlint.analyzers.library_contracts._mappings import ContractResolver
from sattlint.analyzers.shared._contract_parameters import ContractParameterLookup
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    BasePicture,
    ConcreteInstanceScopes,
    ModuleTypeDef,
    ModuleTypeInstance,
    OutcomeReason,
    StorageBudget,
    StorageExpansionScope,
)
from sattlint.resolution import SemanticSession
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


_SCOPED_PARITY_SOURCE = """\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   LeafType = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      Usage: identstring := "Control";
      Name: identstring;
      Level: integer := 2;
   LOCALVARIABLES
      Sink: integer;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Leaf COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Sink = 0;
   ENDDEF (*LeafType*);

   MiddleType = MODULEDEFINITION DateCode_ 3
   MODULEPARAMETERS
      MiddleUsage: identstring;
   SUBMODULES
      LeafInMiddle Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : LeafType (
         Usage => MiddleUsage,
         Name => "MiddleName");
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*MiddleType*);

   OuterType = MODULEDEFINITION DateCode_ 4
   MODULEPARAMETERS
      OuterUsage: identstring := "OuterDefault";
   SUBMODULES
      MiddleInOuter Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : MiddleType (
         MiddleUsage => OuterUsage);
      LeafInOuter Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : LeafType (
         Usage => GLOBAL RootGlobal,
         Name => "OuterName");
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*OuterType*);

LOCALVARIABLES
   RootGlobal: GLOBAL identstring := "Global";
   ConfiguredUsage: identstring := "Configured";
SUBMODULES
   Standalone Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : LeafType (
      Usage => "Status",
      Name => "Standalone");
   RefHeader Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : LeafType (
      Usage => ConfiguredUsage);
   GlobalHeader Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : LeafType (
      Usage => GLOBAL RootGlobal);
   DefaultHeader Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : LeafType;
   UnsetHeader Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : LeafType (
      Usage => "Master");
   NestedGroup Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : OuterType (
      OuterUsage => "OuterMapped");

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*ScopedParity*);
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


def _scoped_parity_session(tmp_path: Path) -> tuple[BasePicture, SemanticSession]:
    parity_path = _write_unit(tmp_path, "ScopedParity", _SCOPED_PARITY_SOURCE)
    base_picture, graph = load_target_project(parity_path)
    return base_picture, SemanticSession(base_picture, graph=graph)


def _scoped_parity_cases(root: str) -> list[tuple[str, list[str], str | None]]:
    return [
        ("Usage", [root, "Standalone"], "mapping"),
        ("Name", [root, "Standalone"], "mapping"),
        ("Usage", [root, "RefHeader"], "mapping"),
        ("Usage", [root, "GlobalHeader"], "mapping"),
        ("Usage", [root, "DefaultHeader"], "default"),
        ("Level", [root, "DefaultHeader"], "default"),
        ("Missing", [root, "DefaultHeader"], "missing"),
        ("Name", [root, "UnsetHeader"], "not_configured"),
        ("Usage", [root, "MissingScope"], None),
        ("Usage", [root, "TypeDef:Missing", "Leaf"], None),
        ("Usage", [root, "NestedGroup", "LeafInOuter"], "mapping"),
        ("Name", [root, "NestedGroup", "LeafInOuter"], "mapping"),
        ("Usage", [root, "NestedGroup", "MiddleInOuter", "LeafInMiddle"], "mapping"),
        ("Usage", [root, "TypeDef:OuterType", "LeafInOuter"], "mapping"),
        (
            "Usage",
            [root, "TypeDef:OuterType", "MiddleInOuter", "LeafInMiddle"],
            "mapping",
        ),
        ("Usage", [root, "NestedGroup", "MissingChild"], None),
    ]


def test_targeted_parameter_scopes_match_full_unit_expansion(tmp_path: Path) -> None:
    base_picture, session = _scoped_parity_session(tmp_path)
    lookup = ContractParameterLookup(base_picture, session)
    full_scopes = session.instance_scopes()
    root = base_picture.header.name

    for parameter_name, module_path, expected_kind in _scoped_parity_cases(root):
        targeted = lookup.parameter(parameter_name, module_path=module_path)
        instance_path = lookup._instance_path(module_path)
        if instance_path is None:
            assert targeted is None, (parameter_name, module_path)
            assert expected_kind is None
            continue
        full = lookup._parameter_from_resolution(full_scopes.resolve_mapping(instance_path, parameter_name))
        assert targeted == full, (parameter_name, module_path)
        assert (None if targeted is None else targeted.kind) == expected_kind, (
            parameter_name,
            module_path,
        )


def _budget_truncated_source(filler_count: int) -> str:
    fillers = "\n".join(
        f"   Filler{index:05d} Invocation ( 0.0 , 0.0 , 0.0 , 0.1 , 0.1 ) : Filler;" for index in range(filler_count)
    )
    return f"""\
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   DispHeader = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      Usage: identstring := "Status";
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*DispHeader*);

   Filler = MODULEDEFINITION DateCode_ 3
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*Filler*);

SUBMODULES
{fillers}
   HeaderDeep Invocation ( 0.0 , 0.0 , 0.0 , 0.1 , 0.1 ) : DispHeader ( Usage => "Status" );

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ENDDEF (*BudgetParity*);
"""


def test_prefetched_parameter_scope_matches_full_unit_expansion(tmp_path: Path) -> None:
    base_picture, session = _scoped_parity_session(tmp_path)
    lookup = ContractParameterLookup(base_picture, session)
    batched = ContractParameterLookup(base_picture, session)
    full_scopes = session.instance_scopes()
    root = base_picture.header.name
    cases = _scoped_parity_cases(root)
    module_paths = [module_path for _, module_path, _ in cases]
    expected_scope = StorageExpansionScope(
        paths=tuple(
            sorted({path for module_path in module_paths if (path := lookup._instance_path(module_path)) is not None})
        )
    )

    batched.prefetch(module_paths)
    prefetched_scope = batched._prefetched_scopes
    assert prefetched_scope is not None
    assert session.instance_scopes(scope=expected_scope) is prefetched_scope
    batched.prefetch(module_paths)
    assert batched._prefetched_scopes is prefetched_scope

    for parameter_name, module_path, _ in cases:
        instance_path = lookup._instance_path(module_path)
        if instance_path is None:
            assert batched.parameter(parameter_name, module_path=module_path) is None
            continue
        full = lookup._parameter_from_resolution(full_scopes.resolve_mapping(instance_path, parameter_name))
        assert batched.parameter(parameter_name, module_path=module_path) == full, (
            parameter_name,
            module_path,
        )

    no_index_session = object.__new__(SemanticSession)
    no_index_session._index = None
    no_index = ContractParameterLookup(base_picture, no_index_session)
    no_index.prefetch([[root, "Standalone"]])
    assert no_index._prefetched_scopes is None


def test_incomplete_batch_falls_back_to_single_path_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_picture, session = _scoped_parity_session(tmp_path)
    index = session.index
    assert index is not None
    root = base_picture.header.name
    lookup = ContractParameterLookup(base_picture, session)
    ref_path = lookup._instance_path([root, "RefHeader"])
    standalone_path = lookup._instance_path([root, "Standalone"])
    assert ref_path is not None
    assert standalone_path is not None
    scope_paths = tuple(sorted((ref_path, standalone_path)))
    truncated = index.instance_scopes(
        session.unit_name,
        budget=StorageBudget(max_instances=1),
        scope=StorageExpansionScope(paths=scope_paths),
    )
    missing_path = next(path for path in scope_paths if not truncated.scope_at(path).resolved)
    missing_name = missing_path[-1]
    calls: list[StorageExpansionScope | None] = []
    original = session.instance_scopes

    def instance_scopes(
        *,
        scope: StorageExpansionScope | None = None,
    ) -> ConcreteInstanceScopes:
        calls.append(scope)
        if scope is not None and scope.paths == scope_paths:
            return truncated
        return original(scope=scope)

    monkeypatch.setattr(session, "instance_scopes", instance_scopes)
    lookup.prefetch([[root, "RefHeader"], [root, "Standalone"]])
    result = lookup.parameter("Usage", module_path=[root, missing_name])
    assert result is not None
    assert result.kind == "mapping"
    assert calls[0] == StorageExpansionScope(paths=scope_paths)
    assert StorageExpansionScope(paths=(missing_path,)) in calls[1:]


def test_budget_truncated_full_expansion_reports_targeted_finding(tmp_path: Path) -> None:
    # Disable parser disk caches: this test uses a fresh tmp_path and generates
    # 10,000 filler modules to exceed MAX_STORAGE_INSTANCES. The fragment cache
    # would save one entry per module, adding significant overhead without
    # affecting what this test verifies.
    parity_path = _write_unit(tmp_path, "BudgetParity", _budget_truncated_source(10_000))
    base_picture, graph = load_target_project(parity_path, get_cache_dir_fn=lambda: None)
    root = base_picture.header.name
    deep_path = [root, "HeaderDeep"]
    session = SemanticSession(base_picture, graph=graph)
    lookup = ContractParameterLookup(base_picture, session)
    instance_path = lookup._instance_path(deep_path)
    assert instance_path is not None
    lookup.prefetch([deep_path])
    targeted = lookup.parameter("Usage", module_path=deep_path)
    assert targeted is not None
    assert targeted.kind == "mapping"
    assert targeted.mapping is not None
    assert targeted.mapping.source_literal == "Status"

    full_resolution = session.instance_scopes().resolve_mapping(instance_path, "Usage")
    assert full_resolution.mapping is None
    assert full_resolution.formal is None
    assert full_resolution.outcome.reason is OutcomeReason.SCOPE_MISSING

    report = analyze_library_contracts(base_picture, graph=graph)
    assert [(issue.kind, issue.module_path, issue.message) for issue in report.issues] == [
        (
            "library.usage_value_invalid",
            [root, "HeaderDeep"],
            "DispHeader Usage 'Status' is not one of the documented values 'Control' or 'Master'.",
        )
    ]


def test_library_contracts_collects_typed_candidates_and_one_prefetch_batch(
    project: ContractProject,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = project.root_name
    session = SemanticSession(project.base_picture, graph=project.graph)
    lookup = ContractParameterLookup(project.base_picture, session)
    expected_paths = tuple(
        sorted(
            path
            for name in ("HeaderDefault", "HeaderBad", "HeaderVar", "HeaderGlobal")
            if (path := lookup._instance_path([root, name])) is not None
        )
    )
    checker = LibraryContractIdentityChecker(
        project.base_picture,
        ContractResolver(project.base_picture, project.graph),
    )
    candidates = checker._collect_candidates([root])
    assert [(candidate.instance.header.name, candidate.module_path) for candidate in candidates] == [
        ("HeaderDefault", (root, "HeaderDefault")),
        ("HeaderBad", (root, "HeaderBad")),
        ("HeaderVar", (root, "HeaderVar")),
        ("HeaderGlobal", (root, "HeaderGlobal")),
    ]
    assert all(candidate.current_library == project.base_picture.origin_lib for candidate in candidates)
    assert all(candidate.instance.moduletype_name == "DispHeader" for candidate in candidates)

    calls: list[StorageExpansionScope | None] = []
    original = SemanticSession.instance_scopes

    def spy(
        self: SemanticSession,
        *,
        scope: StorageExpansionScope | None = None,
    ) -> ConcreteInstanceScopes:
        calls.append(scope)
        return original(self, scope=scope)

    monkeypatch.setattr(SemanticSession, "instance_scopes", spy)
    report = analyze_library_contracts(project.base_picture, graph=project.graph)
    assert len(report.issues) == 1
    assert len(calls) == 1
    assert calls[0] == StorageExpansionScope(paths=expected_paths)


def test_alarm_integrity_prefetches_one_batch_for_contract_instances(
    project: ContractProject,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = project.root_name
    session = SemanticSession(project.base_picture, graph=project.graph)
    lookup = ContractParameterLookup(project.base_picture, session)
    expected_paths = tuple(
        sorted(
            path
            for name in ("AlarmDupA", "AlarmDupB", "AlarmDefault")
            if (path := lookup._instance_path([root, name])) is not None
        )
    )
    calls: list[StorageExpansionScope | None] = []
    original = SemanticSession.instance_scopes

    def spy(
        self: SemanticSession,
        *,
        scope: StorageExpansionScope | None = None,
    ) -> ConcreteInstanceScopes:
        calls.append(scope)
        return original(self, scope=scope)

    monkeypatch.setattr(SemanticSession, "instance_scopes", spy)
    report = analyze_alarm_integrity_report(project.base_picture, graph=project.graph)
    assert report.issues
    assert len(calls) == 1
    assert calls[0] == StorageExpansionScope(paths=expected_paths)


def test_prefetch_extension_fallback_and_empty_paths(tmp_path: Path) -> None:
    base_picture, session = _scoped_parity_session(tmp_path)
    root = base_picture.header.name
    lookup = ContractParameterLookup(base_picture, session)
    lookup.prefetch([[root, "Standalone"]])
    lookup.prefetch([[root, "DefaultHeader"]])
    standalone_path = lookup._instance_path([root, "Standalone"])
    default_path = lookup._instance_path([root, "DefaultHeader"])
    assert standalone_path is not None and standalone_path in lookup._prefetched_paths
    assert default_path is not None and default_path in lookup._prefetched_paths
    subset_scope = lookup._prefetched_scopes
    assert subset_scope is not None
    lookup.prefetch([])
    assert lookup._prefetched_scopes is subset_scope

    other = ContractParameterLookup(base_picture, session)
    other.prefetch([[root, "Standalone"]])
    fallback = other.parameter("Usage", module_path=[root, "DefaultHeader"])
    assert fallback is not None
    assert fallback.kind == "default"

    empty = ContractParameterLookup(base_picture, session)
    empty.prefetch([])
    assert empty._prefetched_scopes is None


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

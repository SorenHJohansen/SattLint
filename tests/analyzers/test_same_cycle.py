# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

from typing import cast

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
    Equation,
    FrameModule,
    FuncCall,
    FuncCallStmt,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    Sequence,
    SFCAlternative,
    SFCBodyItem,
    SFCCodeBlocks,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import Assignment, SLExpression, VarRef
from sattline_parser.models.tails import VarTail

from sattlint.analyzers.framework import AnalysisContext, build_analysis_context
from sattlint.analyzers.registry import get_default_analyzers, get_selectable_analyzer_keys
from sattlint.analyzers.same_cycle import SameCycleAnalyzer, analyze_same_cycle
from sattlint.analyzers.same_cycle import run as run_same_cycle
from sattlint.analyzers.shared import dependency_moduletype_usage as dependency_usage_module
from sattlint.analyzers.variables import analyze_variables
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import ModuleContract, ProjectIndex, SattLineProgram, SattLineProject


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _eq(name: str, code: list[CodeItem]) -> Equation:
    return Equation(name=name, position=(0.0, 0.0), size=(1.0, 1.0), code=code)


def _malformed_code(*items: object) -> list[CodeItem]:
    """Build a deliberately malformed statement list for defensive-walk tests."""
    return cast("list[CodeItem]", list(items))


def _malformed_body(*items: object) -> list[SFCBodyItem]:
    """Build a deliberately malformed sequence body for defensive-walk tests."""
    return cast("list[SFCBodyItem]", list(items))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _assign(name: str, value: SLExpression) -> Assignment:
    return Assignment(target=_varref(name), value=value)


def _step(name: str, active_stmts: list[CodeItem]) -> SFCStep:
    return SFCStep(kind="step", name=name, code=SFCCodeBlocks(active=active_stmts))


def _sequence(nodes: list[SFCBodyItem], name: str = "SeqMain") -> Sequence:
    return Sequence(
        name=name,
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=nodes,
    )


def test_same_cycle_analyzer_is_registered_and_selectable() -> None:
    specs = {spec.key: spec for spec in get_default_analyzers()}

    assert "same-cycle" in specs
    assert specs["same-cycle"].enabled is True
    assert "same-cycle" in get_selectable_analyzer_keys()
    assert "explicit parallel sequence branches" in specs["same-cycle"].description


def test_same_cycle_reports_parallel_read_write_hazard() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER),
            Variable(name="Output", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [_step("Left", [_assign("Output", _varref("SharedValue"))])],
                                [_step("Right", [_assign("SharedValue", 2)])],
                            ]
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )

    report = analyze_same_cycle(bp)

    issue = next(issue for issue in report.issues if issue.kind == "same_cycle_parallel_read_write_hazard")
    assert "SeqMain" in issue.message
    assert issue.data == {
        "sequence": "SeqMain",
        "parallel_id": 1,
        "conflicts": ["Root.SharedValue"],
        "site": "SQ:SeqMain > PAR:BLOCK:1",
        "context": "Root.SharedValue",
    }


@pytest.mark.parametrize(
    ("state_access", "expected_hazards"),
    [(None, 1), ("new", 1), ("old", 0)],
)
def test_parallel_read_hazard_depends_on_the_state_qualifier(
    state_access: str | None,
    expected_hazards: int,
) -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER, state=True),
            Variable(name="Output", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [
                                    _step(
                                        "Left",
                                        [
                                            Assignment(
                                                target=_varref("Output"),
                                                value=VarRef(name="SharedValue", state=state_access),
                                            )
                                        ],
                                    )
                                ],
                                [_step("Right", [_assign("SharedValue", 2)])],
                            ]
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )

    report = analyze_same_cycle(bp)

    hazards = [issue for issue in report.issues if issue.kind == "same_cycle_parallel_read_write_hazard"]
    assert len(hazards) == expected_hazards


def _parallel_worker_typedef() -> ModuleTypeDef:
    return ModuleTypeDef(
        name="Worker",
        moduleparameters=[],
        localvariables=[Variable(name="Shared", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [_step("Left", [_assign("Shared", 1)])],
                                [_step("Right", [_assign("Shared", 2)])],
                            ]
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )


def _parallel_typedef(name: str, *, partner: str | None = None) -> ModuleTypeDef:
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = (
        []
        if partner is None
        else [ModuleTypeInstance(header=_hdr(f"{partner}Instance"), moduletype_name=partner, parametermappings=[])]
    )
    return ModuleTypeDef(
        name=name,
        moduleparameters=[],
        localvariables=[Variable(name="Shared", datatype=ScalarDatatype.INTEGER)],
        submodules=submodules,
        moduledef=None,
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [_step("Left", [_assign("Shared", 1)])],
                                [_step("Right", [_assign("Shared", 2)])],
                            ]
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )


def test_same_cycle_walks_mutually_recursive_uninstantiated_typedefs() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[
            _parallel_typedef("Alpha", partner="Beta"),
            _parallel_typedef("Beta", partner="Alpha"),
        ],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )

    report = analyze_same_cycle(bp)

    write_races = [issue for issue in report.issues if issue.kind == "sfc_parallel_write_race"]
    assert len(write_races) == 2
    assert len({tuple(issue.module_path or ()) for issue in write_races}) == 2


def test_same_cycle_reports_a_parallel_once_when_the_typedef_is_invoked() -> None:
    worker = _parallel_worker_typedef()
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[worker],
        submodules=[
            ModuleTypeInstance(header=_hdr("WorkerInst"), moduletype_name="Worker", parametermappings=[]),
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )

    report = analyze_same_cycle(bp)

    write_races = [issue for issue in report.issues if issue.kind == "sfc_parallel_write_race"]
    assert len(write_races) == 1
    assert write_races[0].module_path == ["Root", "WorkerInst"]


def test_same_cycle_still_walks_an_uninvoked_root_typedef() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[_parallel_worker_typedef()],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )

    report = analyze_same_cycle(bp)

    write_races = [issue for issue in report.issues if issue.kind == "sfc_parallel_write_race"]
    assert len(write_races) == 1
    assert write_races[0].module_path == ["Root", "TypeDef:Worker"]


def test_cross_module_read_write_overlap_is_not_a_proven_hazard() -> None:
    reader = SingleModule(
        header=_hdr("Reader"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[Variable(name="Output", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[_eq("ReadEq", [_assign("Output", _varref("SharedValue"))])],
            sequences=[],
        ),
        parametermappings=[],
    )
    writer = SingleModule(
        header=_hdr("Writer"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[_eq("WriteEq", [_assign("SharedValue", 0)])], sequences=[]),
        parametermappings=[],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER)],
        submodules=[reader, writer],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )

    report = analyze_same_cycle(bp)

    assert report.issues == []


def test_external_mapping_overlap_is_not_a_proven_hazard() -> None:
    external_reader = ModuleTypeDef(
        name="ExternalReader",
        moduleparameters=[Variable(name="Input", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="Output", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[_eq("ReadEq", [_assign("Output", _varref("Input"))])],
            sequences=[],
        ),
        origin_file="ExternalDep.s",
        origin_lib="ExternalLib",
    )
    writer = SingleModule(
        header=_hdr("Writer"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[_eq("WriteEq", [_assign("SharedValue", 0)])], sequences=[]),
        parametermappings=[],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[external_reader],
        localvariables=[Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER)],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("ReaderInst"),
                moduletype_name="ExternalReader",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Input"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("SharedValue"),
                    )
                ],
            ),
            writer,
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="RootLib",
    )

    report = analyze_same_cycle(bp)

    assert report.issues == []


def test_same_cycle_summary_reports_a_clean_picture() -> None:
    bp = BasePicture(header=_hdr("Root"), modulecode=ModuleCode(equationblocks=[], sequences=[]))

    summary = analyze_same_cycle(bp).summary()

    assert summary == "\n".join(
        [
            "Report: Same-cycle hazards",
            "Target: Root",
            "Status: ok",
            "No same-cycle hazards found.",
        ]
    )


def test_same_cycle_summary_lists_findings_under_their_module_path() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER),
            Variable(name="Output", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [_step("Left", [_assign("Output", _varref("SharedValue"))])],
                                [_step("Right", [_assign("SharedValue", 2)])],
                            ]
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )

    summary = analyze_same_cycle(bp).summary()

    assert summary == "\n".join(
        [
            "Report: Same-cycle hazards",
            "Target: Root",
            "Status: issues",
            "Issues: 1",
            "",
            "Findings:",
            "  - [Root] Parallel branches in sequence 'SeqMain' both read and write the same variable(s): Root.SharedValue",
        ]
    )


def test_same_cycle_walks_frame_modules_and_reports_their_hazards() -> None:
    worker = SingleModule(
        header=_hdr("Worker"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[Variable(name="Shared", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [_step("Left", [_assign("Shared", 1)])],
                                [_step("Right", [_assign("Shared", 2)])],
                            ]
                        )
                    ],
                    name="UnitSeq",
                )
            ],
            equationblocks=[],
        ),
        parametermappings=[],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        submodules=[FrameModule(header=_hdr("Unit"), submodules=[worker], modulecode=ModuleCode())],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )

    report = analyze_same_cycle(bp)

    assert len(report.issues) == 1
    issue = report.issues[0]
    assert issue.kind == "sfc_parallel_write_race"
    assert issue.module_path == ["Root", "Unit", "Worker"]
    assert issue.data is not None
    assert issue.data["sequence"] == "UnitSeq"
    assert issue.data["site"] == "SQ:UnitSeq > PAR:BLOCK:1"


def test_same_cycle_walks_transitions_alternatives_subsequences_and_transition_subs() -> None:
    names = ("AltVar", "SubVar", "TransSubVar")
    writer = _step(
        "Writer",
        [_assign(name, 2) for name in ("Shared", *names)],
    )
    branch = _malformed_body(
        SFCTransition(name="Gate", condition=_varref("Shared")),
        FuncCallStmt(call=FuncCall(name="Observe", args=(_varref("AltVar"),))),
        SFCAlternative(branches=[[_step("AltBranch", [_assign("AltVar", 1)])]]),
        SFCSubsequence(name="Sub", body=[_step("SubStep", [_assign("SubVar", 1)])]),
        SFCTransitionSub(name="TransSub", body=[_step("TransSubStep", [_assign("TransSubVar", 1)])]),
    )
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Shared", datatype=ScalarDatatype.INTEGER),
            Variable(name="AltVar", datatype=ScalarDatatype.INTEGER),
            Variable(name="SubVar", datatype=ScalarDatatype.INTEGER),
            Variable(name="TransSubVar", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[branch, [writer]],
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )

    issues = analyze_same_cycle(bp).issues

    assert [issue.kind for issue in issues] == [
        "same_cycle_parallel_read_write_hazard",
        "sfc_parallel_write_race",
    ]
    read_write = issues[0]
    assert read_write.data is not None
    assert read_write.data["conflicts"] == ["Root.Shared"]
    write_race = issues[1]
    assert write_race.data is not None
    assert write_race.data["conflicts"] == ["Root.AltVar", "Root.SubVar", "Root.TransSubVar"]


def test_parallel_branches_that_only_read_the_same_variable_are_not_a_hazard() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER),
            Variable(name="SinkA", datatype=ScalarDatatype.INTEGER),
            Variable(name="SinkB", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [_step("Left", [_assign("SinkA", _varref("SharedValue"))])],
                                [_step("Right", [_assign("SinkB", _varref("SharedValue"))])],
                            ]
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )

    assert analyze_same_cycle(bp).issues == []


def test_same_cycle_preview_truncates_more_than_six_conflicts() -> None:
    conflict_names = [f"Value{index}" for index in range(1, 9)]
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            *(Variable(name=name, datatype=ScalarDatatype.INTEGER) for name in conflict_names),
            *(Variable(name=f"Sink{index}", datatype=ScalarDatatype.INTEGER) for index in range(1, 9)),
        ],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [
                                    _step(
                                        f"Reader{index}",
                                        [_assign(f"Sink{index}", _varref(name))],
                                    )
                                    for index, name in enumerate(conflict_names, start=1)
                                ],
                                [_step("Writer", [_assign(name, 2) for name in conflict_names])],
                            ]
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )

    issues = analyze_same_cycle(bp).issues

    assert len(issues) == 1
    assert issues[0].data is not None
    assert len(issues[0].data["conflicts"]) == 8
    assert (
        issues[0].data["context"]
        == "Root.Value1, Root.Value2, Root.Value3, Root.Value4, Root.Value5, Root.Value6, ... (+2 more)"
    )


def test_same_cycle_skips_an_instance_of_an_unknown_moduletype() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        submodules=[ModuleTypeInstance(header=_hdr("Missing"), moduletype_name="NotDeclared", parametermappings=[])],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )

    assert analyze_same_cycle(bp).issues == []


def test_unresolved_reference_in_the_root_scope_stops_at_the_unknown_variable() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="Output", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(
            equationblocks=[_eq("Main", _malformed_code(VarTail(direction="in", value="GhostValue")))],
            sequences=[],
        ),
    )

    assert analyze_same_cycle(bp).issues == []


def test_unresolved_reference_inside_a_synthetic_root_typedef_scope_is_ignored() -> None:
    typedef = ModuleTypeDef(
        name="GhostReader",
        moduleparameters=[],
        localvariables=[Variable(name="Held", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[_eq("Read", _malformed_code(VarTail(direction="in", value="GhostValue")))],
            sequences=[],
        ),
    )
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[typedef],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )

    assert analyze_same_cycle(bp).issues == []


def test_empty_reference_names_contribute_no_cycle_events() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Output", datatype=ScalarDatatype.INTEGER),
            Variable(name="Sink", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                _eq(
                    "Main",
                    _malformed_code(
                        _assign("Output", VarRef(name="")),
                        _assign("Sink", VarRef(name=".GhostValue")),
                        VarTail(direction="in", value=".GhostValue"),
                    ),
                )
            ],
            sequences=[],
        ),
    )

    assert analyze_same_cycle(bp).issues == []


def test_function_call_statements_reach_the_cycle_recorder() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="Shared", datatype=ScalarDatatype.BOOLEAN)],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [
                                    _step(
                                        "Setter",
                                        [
                                            FuncCallStmt(
                                                call=FuncCall(name="SetBooleanValue", args=(_varref("Shared"), True))
                                            )
                                        ],
                                    )
                                ],
                                [_step("Writer", [_assign("Shared", True)])],
                            ]
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )

    issues = analyze_same_cycle(bp).issues

    assert [issue.kind for issue in issues] == ["sfc_parallel_write_race"]


def test_selected_issue_kinds_narrow_the_collected_hazards() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER),
            Variable(name="Observed", datatype=ScalarDatatype.INTEGER),
            Variable(name="Output", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [
                                    _step("Left", [_assign("Output", _varref("Observed"))]),
                                    _step("LeftWrite", [_assign("SharedValue", 3)]),
                                ],
                                [
                                    _step("RightRead", [_assign("Observed", 1)]),
                                    _step("RightWrite", [_assign("SharedValue", 2)]),
                                ],
                            ]
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )

    write_only = analyze_same_cycle(bp, selected_issue_kinds={"sfc_parallel_write_race"}).issues
    read_write_only = analyze_same_cycle(bp, selected_issue_kinds={"same_cycle_parallel_read_write_hazard"}).issues
    unrelated = analyze_same_cycle(bp, selected_issue_kinds={"something-else"}).issues

    assert [issue.kind for issue in write_only] == ["sfc_parallel_write_race"]
    assert [issue.kind for issue in read_write_only] == ["same_cycle_parallel_read_write_hazard"]
    assert unrelated == []


def test_same_cycle_ignores_parallel_nodes_inside_equations() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Shared", datatype=ScalarDatatype.INTEGER),
            Variable(name="Output", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[_eq("WriteEq", [_assign("Shared", 1), _assign("Output", _varref("Shared"))])],
            sequences=[],
        ),
    )

    assert analyze_same_cycle(bp).issues == []


def test_same_cycle_skips_standalone_steps_and_transitions_outside_parallel_branches() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Shared", datatype=ScalarDatatype.INTEGER),
            Variable(name="Output", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        _step("Solo", [_assign("Shared", 1), _assign("Output", _varref("Shared"))]),
                        SFCTransition(name="Gate", condition=_varref("Shared")),
                        SFCAlternative(branches=[[_step("AltSolo", [_assign("Output", 2)])]]),
                    ]
                )
            ],
            equationblocks=[],
        ),
    )

    assert analyze_same_cycle(bp).issues == []


def test_same_cycle_ignores_empty_and_unresolved_references_inside_a_parallel_branch() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Shared", datatype=ScalarDatatype.INTEGER),
            Variable(name="Sink", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    [
                        SFCParallel(
                            branches=[
                                [
                                    _step(
                                        "Noise",
                                        [
                                            Assignment(target=_varref("Sink"), value=VarRef(name="")),
                                            _assign("Sink", _varref(".Ghost")),
                                        ],
                                    )
                                ],
                                [_step("Writer", [_assign("Shared", 1)])],
                            ]
                        )
                    ]
                )
            ],
            equationblocks=[],
        ),
    )

    assert analyze_same_cycle(bp).issues == []


def test_same_cycle_marks_basename_tails_inside_a_parallel_branch() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="Shared", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )
    analyzer = SameCycleAnalyzer(bp)
    context = analyzer.context_builder.build_for_basepicture()
    analyzer._contexts_by_module_path[("Root",)] = context
    parallel_key = (("Root",), "Seq", 1)
    analyzer._parallel_stack.append((parallel_key, 0))

    analyzer._mark_var_by_basename(None, context.env, ["Root"])
    analyzer._mark_var_by_basename("Shared", context.env, ["Root"])
    analyzer._mark_var_by_basename("Missing", context.env, ["Root"])

    events = analyzer._parallel_events[parallel_key][0]
    assert [str(event.canonical_path) for event in events] == ["Root.Shared"]


def test_same_cycle_skips_a_picture_without_module_code() -> None:
    bp = BasePicture(header=_hdr("Root"), modulecode=None)

    assert analyze_same_cycle(bp).issues == []


def test_registry_runner_returns_the_same_cycle_report() -> None:
    bp = BasePicture(header=_hdr("Root"), modulecode=ModuleCode(equationblocks=[], sequences=[]))

    report = run_same_cycle(AnalysisContext(bp))

    assert report.name == "Root"
    assert report.issues == []


def _dependency_same_cycle_picture() -> BasePicture:
    dependency = ModuleTypeDef(
        name="Dependency",
        moduleparameters=[Variable(name="Out", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=[_eq("Write", [_assign("Out", 1)])], sequences=[]),
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    return BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="Target", datatype=ScalarDatatype.INTEGER)],
        moduletype_defs=[dependency],
        submodules=[
            ModuleTypeInstance(
                header=_hdr(f"Dep{index}"),
                moduletype_name="Dependency",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Out"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("Target"),
                    )
                ],
            )
            for index in range(2)
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="RootLib",
    )


def test_same_cycle_forwards_graph_and_uses_one_parser_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bp = _dependency_same_cycle_picture()
    graph = ProjectGraph(ast_by_name={"Root": bp})
    graph.parser_project = SattLineProject.from_programs(
        {"Root": SattLineProgram(name="Root", code=bp, library=bp.origin_lib)}
    )

    def _forbidden_semantic_session(*args: object, **kwargs: object) -> object:
        raise AssertionError("same-cycle must reuse the shared parser session")

    monkeypatch.setattr(dependency_usage_module, "SemanticSession", _forbidden_semantic_session)

    analyzer = SameCycleAnalyzer(bp, graph=graph)
    assert analyzer.context_builder.session is not None
    assert analyzer.context_builder.session.graph is graph

    report = analyzer.run()

    assert report.issues == []


def test_same_cycle_caches_dependency_contract_across_instances(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bp = _dependency_same_cycle_picture()
    graph = ProjectGraph(ast_by_name={"Root": bp})
    graph.parser_project = SattLineProject.from_programs(
        {"Root": SattLineProgram(name="Root", code=bp, library=bp.origin_lib)}
    )
    calls: list[object] = []
    original_contract = dependency_usage_module.module_contract

    def spy_contract(
        project: SattLineProject | ProjectIndex,
        *,
        unit: str,
        module_path: str | None = None,
    ) -> ModuleContract:
        calls.append(module_path)
        return original_contract(project, unit=unit, module_path=module_path)

    monkeypatch.setattr(dependency_usage_module, "module_contract", spy_contract)

    analyzer = SameCycleAnalyzer(bp, graph=graph)
    report = analyzer.run()

    # Dependency instances outside a parallel branch contribute no cycle events,
    # so their parameter contracts are never built.
    assert report.issues == []
    assert calls == []

    dependency = bp.moduletype_defs[0]
    instances = cast("list[ModuleTypeInstance]", bp.submodules)
    root_context = analyzer.context_builder.build_for_basepicture()
    analyzer._record_dependency_mapping_accesses(instances[0], dependency, root_context, ["Root", "Dep0"])
    assert calls == []

    parallel_key = (("Root",), "Seq", 1)
    analyzer._parallel_stack.append((parallel_key, 0))
    analyzer._record_dependency_mapping_accesses(instances[0], dependency, root_context, ["Root", "Dep0"])
    analyzer._record_dependency_mapping_accesses(instances[1], dependency, root_context, ["Root", "Dep1"])
    assert calls == ["TypeDef:Dependency"]
    assert [str(event.canonical_path) for event in analyzer._parallel_events[parallel_key][0]] == [
        "Root.Target",
        "Root.Target",
    ]


def test_same_cycle_reuses_published_variable_usage_without_recomputing_contracts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bp = _dependency_same_cycle_picture()
    context = build_analysis_context(bp, create_shared_artifacts=True)
    analyze_variables(bp, analysis_context=context)
    shared = context.shared_artifacts
    assert shared is not None
    assert shared.counters.variable_foundation_builds == 1

    def _forbidden_contract(*args: object, **kwargs: object) -> object:
        raise AssertionError("published variable usage must replace contract extraction")

    monkeypatch.setattr(dependency_usage_module, "module_contract", _forbidden_contract)

    report = SameCycleAnalyzer(bp, shared_artifacts=shared, graph=context.graph).run()

    assert report.issues == []
    assert shared.counters.variable_foundation_builds == 1

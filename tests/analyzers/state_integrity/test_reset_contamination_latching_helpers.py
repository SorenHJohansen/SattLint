# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Sequence as Seq

from sattline_parser.models.ast_model import (
    CodeItem,
    Equation,
    ModuleCode,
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
    Variable,
)
from sattline_parser.models.expressions import Assignment, FuncCall, FuncCallStmt, IfStmt, NotOp, VarRef

from sattlint.analyzers.reset_contamination import (
    ResetContaminationAnalyzer,
)
from sattlint.analyzers.reset_contamination._reset_latching import (
    BooleanPathState,
    collect_boolean_seq_block_paths,
    collect_boolean_stmt_block_paths,
    collect_boolean_stmt_paths,
    compact_boolean_path_states,
    merge_boolean_parallel_branch_results,
    scan_seq_nodes_for_latching,
    scan_stmt_for_latching,
)
from sattlint.reporting.variables_report import ImplicitLatchIssue, IssueKind, VariableIssue
from sattlint.utils.casefolding import identifier_key


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _eq(name: str, code: Seq[CodeItem]) -> Equation:
    return Equation(name=name, position=(0.0, 0.0), size=(1.0, 1.0), code=list(code))


def _seq(name: str, code: Seq[SFCBodyItem]) -> Sequence:
    return Sequence(name=name, type="sequence", position=(0.0, 0.0), size=(1.0, 1.0), code=list(code))


def _bool_step(name: str, statements: Seq[CodeItem]) -> SFCStep:
    return SFCStep(kind="step", name=name, code=SFCCodeBlocks(active=list(statements)))


def test_reset_helpers_collect_nested_refs_and_skip_fully_reset_paths() -> None:
    env = {
        identifier_key("Counter"): Variable(name="Counter", datatype=ScalarDatatype.INTEGER),
        "resetvalue": Variable(name="ResetValue", datatype=ScalarDatatype.INTEGER),
        identifier_key("SeqResetOld"): Variable(name="SeqResetOld", datatype=ScalarDatatype.BOOLEAN),
    }
    modulecode = ModuleCode(
        equationblocks=[
            _eq(
                "CoveredReset",
                [
                    IfStmt(
                        branches=(
                            (
                                NotOp(operand=_varref("OpSeq.Reset")),
                                (Assignment(target=_varref("Counter"), value=_varref("ResetValue")),),
                            ),
                            (
                                NotOp(operand=_varref("SeqResetOld")),
                                (Assignment(target=_varref("Counter"), value=_varref("ResetValue")),),
                            ),
                        ),
                        else_block=None,
                    ),
                    Assignment(target=_varref("SeqResetOld"), value=_varref("OpSeq.Reset")),
                ],
            )
        ],
        sequences=[
            _seq(
                "OpSeq",
                [
                    SFCTransition(name="Gate", condition=_varref("OpSeq.Reset")),
                    SFCAlternative(
                        branches=[
                            [
                                SFCSubsequence(
                                    name="Sub",
                                    body=[Assignment(target=_varref("SeqResetOld"), value=_varref("OpSeq.Reset"))],  # pyright: ignore[reportArgumentType] — runtime accepts Assignment in SFCBodyItem
                                )
                            ]
                        ]
                    ),
                    SFCTransitionSub(
                        name="GateSub",
                        body=[Assignment(target=_varref("Counter"), value=_varref("ResetValue"))],  # pyright: ignore[reportArgumentType]
                    ),
                ],
            )
        ],
    )

    issues: list[VariableIssue] = []
    ResetContaminationAnalyzer._check_for_modulecode(modulecode, env, ["Root"], issues)

    assert issues == []
    assert identifier_key("opseq.reset") in ResetContaminationAnalyzer._collect_var_refs(modulecode)
    assert ResetContaminationAnalyzer._collect_reset_old_vars(modulecode, "opseq.reset") == {"SeqResetOld"}


def test_latching_helpers_cover_boolean_paths_and_sequence_recursion() -> None:
    env = {
        identifier_key("Flag"): Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN),
        identifier_key("OtherFlag"): Variable(name="OtherFlag", datatype=ScalarDatatype.BOOLEAN),
    }
    states = collect_boolean_stmt_paths(
        IfStmt(
            branches=(
                (True, (Assignment(target=_varref("Flag"), value=True),)),
                (
                    False,
                    (FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("OtherFlag"), True))),),
                ),
            ),
            else_block=(FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("Flag"), False))),),
        ),
        env,
        [BooleanPathState()],
    )
    seq_states = collect_boolean_seq_block_paths(
        [
            SFCStep(
                kind="step",
                name="StepA",
                code=SFCCodeBlocks(
                    enter=[Assignment(target=_varref("Flag"), value=True)],
                    active=[FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("OtherFlag"), True)))],
                    exit=[FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("Flag"), False)))],
                ),
            ),
            SFCTransition(name="Gate", condition=True),
            SFCAlternative(
                branches=[
                    [_bool_step("AltA", [Assignment(target=_varref("Flag"), value=True)])],
                    [_bool_step("AltB", [Assignment(target=_varref("OtherFlag"), value=True)])],
                ]
            ),
            SFCParallel(
                branches=[
                    [_bool_step("ParA", [Assignment(target=_varref("Flag"), value=True)])],
                    [
                        _bool_step(
                            "ParB",
                            [FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("OtherFlag"), False)))],
                        )
                    ],
                ]
            ),
            SFCSubsequence(name="Sub", body=[Assignment(target=_varref("Flag"), value=True)]),  # pyright: ignore[reportArgumentType]
            SFCTransitionSub(name="SubGate", body=[Assignment(target=_varref("OtherFlag"), value=False)]),  # pyright: ignore[reportArgumentType]
        ],
        env,
        [BooleanPathState()],
    )
    merged_states = merge_boolean_parallel_branch_results(
        [
            [BooleanPathState(true_writes={("FLAG", ""): (env[identifier_key("FLAG")], "")})],
            [BooleanPathState(false_writes={("OTHERFLAG", ""): (env[identifier_key("OTHERFLAG")], "")})],
        ]
    )
    assert merge_boolean_parallel_branch_results([]) == []

    issues: list[VariableIssue] = []
    scan_stmt_for_latching(
        IfStmt(
            branches=((True, (Assignment(target=_varref("Flag"), value=True),)),),
            else_block=(FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("Flag"), False))),),
        ),
        env,
        ["Root"],
        issues,
        set(),
        site="EQ:Guard",
        sequence_name="SeqA",
    )
    scan_seq_nodes_for_latching(
        [
            _bool_step("LatchStep", [Assignment(target=_varref("Flag"), value=True)]),
            SFCAlternative(
                branches=[
                    [_bool_step("Left", [Assignment(target=_varref("Flag"), value=True)])],
                    [_bool_step("Right", [Assignment(target=_varref("OtherFlag"), value=True)])],
                ]
            ),
            SFCParallel(branches=[[_bool_step("Parallel", [Assignment(target=_varref("Flag"), value=True)])]]),
            SFCSubsequence(
                name="Nested", body=[_bool_step("NestedStep", [Assignment(target=_varref("Flag"), value=True)])]
            ),
            SFCTransitionSub(
                name="NestedGate",
                body=[_bool_step("NestedGateStep", [Assignment(target=_varref("OtherFlag"), value=True)])],
            ),
        ],
        env,
        ["Root"],
        issues,
        set(),
        site="SEQ:Main",
        sequence_name="Main",
    )

    assert any(state.true_writes for state in states)
    assert any(state.false_writes for state in states)
    assert seq_states
    assert merged_states[0].true_writes == {("FLAG", ""): (env[identifier_key("FLAG")], "")}
    assert merged_states[0].false_writes == {("OTHERFLAG", ""): (env[identifier_key("OTHERFLAG")], "")}
    assert any(issue.kind is IssueKind.IMPLICIT_LATCH for issue in issues)
    assert any(isinstance(issue, ImplicitLatchIssue) and issue.sequence_name == "Main" for issue in issues)


def test_boolean_parallel_merge_caps_the_frontier() -> None:
    def _branch(prefix: str) -> list[BooleanPathState]:
        states: list[BooleanPathState] = []
        for index in range(10):
            variable = Variable(name=f"{prefix}{index}", datatype=ScalarDatatype.BOOLEAN)
            states.append(BooleanPathState(true_writes={(f"{prefix}{index}".casefold(), ""): (variable, "")}))
        return states

    merged = merge_boolean_parallel_branch_results([_branch("Left"), _branch("Right")])

    assert len(merged) == 1
    assert len(merged[0].true_writes) == 20


def test_sequential_boolean_branches_keep_the_frontier_bounded() -> None:
    """A long chain of IF/ELSE statements must not double the frontier per branch."""
    env = {
        identifier_key("Enable"): Variable(name="Enable", datatype=ScalarDatatype.BOOLEAN),
        identifier_key("Flag"): Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN),
    }
    statements: list[CodeItem] = [
        IfStmt(
            branches=((_varref("Enable"), (Assignment(target=_varref("Flag"), value=True),)),),
            else_block=(Assignment(target=_varref("Flag"), value=False),),
        )
        for _ in range(200)
    ]

    states = collect_boolean_stmt_block_paths(statements, env, [BooleanPathState()])
    issues: list[VariableIssue] = []
    scan_stmt_for_latching(statements, env, ["Root"], issues, set(), site="EQ:Many")

    assert 0 < len(states) <= 64
    assert issues == []


def test_boolean_overflow_keeps_only_false_writes_common_to_every_path() -> None:
    """Merging a frontier may keep true writes, but only must-false writes survive."""
    shared = Variable(name="Shared", datatype=ScalarDatatype.BOOLEAN)
    states: list[BooleanPathState] = []
    universal_states: list[BooleanPathState] = []
    for index in range(100):
        variable = Variable(name=f"Flag{index}", datatype=ScalarDatatype.BOOLEAN)
        true_writes = {(f"FLAG{index}", ""): (variable, "")}
        states.append(
            BooleanPathState(
                true_writes=true_writes,
                false_writes={("SHARED", ""): (shared, "")} if index % 2 == 0 else {},
            )
        )
        universal_states.append(
            BooleanPathState(
                true_writes=true_writes,
                false_writes={("SHARED", ""): (shared, "")},
            )
        )

    merged = compact_boolean_path_states(states)
    universal = compact_boolean_path_states(universal_states)

    assert len(merged) == 1
    assert len(merged[0].true_writes) == 100
    assert merged[0].false_writes == {}
    assert universal[0].false_writes == {("SHARED", ""): (shared, "")}


def test_sequential_branch_overflow_keeps_a_genuine_latch() -> None:
    """A merged frontier must not hide a latch that one path really keeps."""
    env = {identifier_key("Enable"): Variable(name="Enable", datatype=ScalarDatatype.BOOLEAN)}
    statements: list[CodeItem] = []
    for index in range(65):
        name = f"Flag{index}"
        env[identifier_key(name)] = Variable(name=name, datatype=ScalarDatatype.BOOLEAN)
        statements.append(
            IfStmt(
                branches=((_varref("Enable"), (Assignment(target=_varref(name), value=True),)),),
                else_block=(Assignment(target=_varref(name), value=False),),
            )
        )
    statements.append(
        IfStmt(
            branches=((_varref("Enable"), (Assignment(target=_varref("Flag0"), value=True),)),),
            else_block=None,
        )
    )

    issues: list[VariableIssue] = []
    scan_stmt_for_latching(statements, env, ["Root"], issues, set(), site="EQ:Overflow")

    assert any(isinstance(issue, ImplicitLatchIssue) and issue.variable.name == "Flag0" for issue in issues)


def test_sequential_sfc_parallel_nodes_keep_the_frontier_bounded() -> None:
    """Parallel nodes in one sequence must not multiply the frontier per node."""
    env = {identifier_key("Enable"): Variable(name="Enable", datatype=ScalarDatatype.BOOLEAN)}
    nodes: list[SFCParallel] = []
    for node_index in range(5):
        branches: list[list[SFCBodyItem]] = []
        for branch_index in range(2):
            name = f"Flag{node_index}{branch_index}"
            env[identifier_key(name)] = Variable(name=name, datatype=ScalarDatatype.BOOLEAN)
            branches.append(
                [
                    _bool_step(
                        name,
                        [
                            IfStmt(
                                branches=((_varref("Enable"), (Assignment(target=_varref(name), value=True),)),),
                                else_block=(Assignment(target=_varref(name), value=False),),
                            )
                        ],
                    )
                ]
            )
        nodes.append(SFCParallel(branches=branches))

    states = collect_boolean_seq_block_paths(nodes, env, [BooleanPathState()])

    assert 0 < len(states) <= 64

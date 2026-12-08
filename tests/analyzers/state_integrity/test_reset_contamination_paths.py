# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
    Equation,
    ModuleCode,
    ScalarDatatype,
    Sequence,
    SFCAlternative,
    SFCCodeBlocks,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import Assignment, BoolOp, IfStmt, NotOp

from sattlint.analyzers.reset_contamination import ResetContaminationAnalyzer
from sattlint.analyzers.reset_contamination._reset_path_collection_sequence import (
    collect_seq_node_paths,
)
from sattlint.analyzers.reset_contamination._reset_path_condition import (
    ResetConditionFlags,
    classify_reset_condition,
    clone_with_reset_state,
    infer_alternative_states,
    take_condition_branch,
)
from sattlint.analyzers.reset_contamination._reset_path_state import (
    PathState,
    merge_parallel_branch_results,
)
from sattlint.analyzers.reset_contamination._reset_path_writes import (
    path_covers_write,
    record_mode_function_call_writes,
    record_mode_write,
)
from sattlint.analyzers.variables import (
    IssueKind,
    VariablesAnalyzer,
)
from sattlint.utils.casefolding import identifier_key
from tests.helpers.variable_test_support import (
    hdr as _hdr,
)
from tests.helpers.variable_test_support import (
    varref as _varref,
)


def _code(*items: CodeItem) -> list[CodeItem]:
    return list(items)


def test_reset_contamination_detected_for_missing_reset_write():
    seq = Sequence(
        name="OperationSequence",
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[],
    )

    eq = Equation(
        name="Main",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=_code(
            IfStmt(
                branches=(
                    (
                        NotOp(operand=_varref("OperationSequence.Reset")),
                        (Assignment(target=_varref("Counter"), value=_varref("ResetValue")),),
                    ),
                    (
                        NotOp(operand=_varref("OprSeqResetOld")),
                        (Assignment(target=_varref("Other"), value=_varref("ResetValue")),),
                    ),
                ),
                else_block=(),
            ),
            Assignment(
                target=_varref("OprSeqResetOld"),
                value=_varref("OperationSequence.Reset"),
            ),
        ),
    )

    mod = SingleModule(
        header=_hdr("Unit"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[
            Variable(name="Counter", datatype=ScalarDatatype.INTEGER),
            Variable(name="Other", datatype=ScalarDatatype.INTEGER),
            Variable(name="ResetValue", datatype=ScalarDatatype.INTEGER),
            Variable(name="OprSeqResetOld", datatype=ScalarDatatype.BOOLEAN),
        ],
        submodules=[],
        modulecode=ModuleCode(sequences=[seq], equationblocks=[eq]),
        parametermappings=[],
    )

    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[mod],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp)
    analyzer.run()

    issues = [i for i in analyzer.issues if i.kind is IssueKind.RESET_CONTAMINATION]
    assert any(i.variable and i.variable.name == "Counter" for i in issues)


def test_reset_contamination_cleared_when_reset_writes_present():
    seq = Sequence(
        name="OperationSequence",
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[],
    )

    eq = Equation(
        name="Main",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=_code(
            IfStmt(
                branches=(
                    (
                        NotOp(operand=_varref("OperationSequence.Reset")),
                        (Assignment(target=_varref("Counter"), value=_varref("ResetValue")),),
                    ),
                    (
                        NotOp(operand=_varref("OprSeqResetOld")),
                        (Assignment(target=_varref("Counter"), value=_varref("ResetValue")),),
                    ),
                ),
                else_block=(),
            ),
            Assignment(
                target=_varref("OprSeqResetOld"),
                value=_varref("OperationSequence.Reset"),
            ),
        ),
    )

    mod = SingleModule(
        header=_hdr("Unit"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[
            Variable(name="Counter", datatype=ScalarDatatype.INTEGER),
            Variable(name="ResetValue", datatype=ScalarDatatype.INTEGER),
            Variable(name="OprSeqResetOld", datatype=ScalarDatatype.BOOLEAN),
        ],
        submodules=[],
        modulecode=ModuleCode(sequences=[seq], equationblocks=[eq]),
        parametermappings=[],
    )

    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[mod],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp)
    analyzer.run()

    assert not any(i.kind is IssueKind.RESET_CONTAMINATION for i in analyzer.issues)


def test_reset_contamination_helpers_collect_refs_and_reset_old_vars_from_nested_nodes():
    modulecode = ModuleCode(
        sequences=[
            Sequence(
                name="OpSeq",
                type="sequence",
                position=(0.0, 0.0),
                size=(1.0, 1.0),
                code=[
                    SFCStep(
                        kind="step",
                        name="Start",
                        code=SFCCodeBlocks(
                            enter=_code(Assignment(target=_varref("SeqResetOld"), value=_varref("OpSeq.Reset")))
                        ),
                    ),
                    SFCTransition(name="Gate", condition=NotOp(operand=_varref("OpSeq.Reset"))),
                    SFCAlternative(
                        branches=[
                            [Assignment(target=_varref("AltResetOld"), value=_varref("OpSeq.Reset"))],  # pyright: ignore[reportArgumentType]
                            [
                                SFCSubsequence(
                                    name="Nested",
                                    body=[Assignment(target=_varref("SubResetOld"), value=_varref("OpSeq.Reset"))],  # pyright: ignore[reportArgumentType]
                                )
                            ],
                        ]
                    ),
                    SFCParallel(
                        branches=[
                            [Assignment(target=_varref("ParallelResetOld"), value=_varref("OpSeq.Reset"))],  # pyright: ignore[reportArgumentType]
                            [
                                SFCTransitionSub(
                                    name="NestedTransition",
                                    body=[Assignment(target=_varref("TransResetOld"), value=_varref("OpSeq.Reset"))],  # pyright: ignore[reportArgumentType]
                                )
                            ],
                        ]
                    ),
                ],
            )
        ],
        equationblocks=[
            Equation(
                name="Main",
                position=(0.0, 0.0),
                size=(1.0, 1.0),
                code=_code(Assignment(target=_varref("EqResetOld"), value=_varref("OpSeq.Reset"))),
            )
        ],
    )

    refs = ResetContaminationAnalyzer._collect_var_refs(modulecode)
    reset_old_vars = ResetContaminationAnalyzer._collect_reset_old_vars(modulecode, "opseq.reset")

    assert identifier_key("opseq.reset") in refs
    assert reset_old_vars == {
        "AltResetOld",
        "EqResetOld",
        "ParallelResetOld",
        "SeqResetOld",
        "SubResetOld",
        "TransResetOld",
    }


def test_reset_contamination_helpers_classify_conditions_and_infer_alternatives():
    reset_ref_cf = identifier_key("opseq.reset")
    reset_old_vars_cf = {identifier_key("opseqresetold")}

    run_flags = classify_reset_condition(
        NotOp(operand=_varref("OpSeq.Reset")),
        reset_ref_cf,
        reset_old_vars_cf,
    )
    reset_flags = classify_reset_condition(
        NotOp(operand=_varref("OpSeqResetOld")),
        reset_ref_cf,
        reset_old_vars_cf,
    )

    assert run_flags == ResetConditionFlags(
        run=True,
        reset=False,
        exact_run=True,
        exact_reset=False,
    )
    assert reset_flags == ResetConditionFlags(
        run=False,
        reset=True,
        exact_run=False,
        exact_reset=True,
    )

    assert [
        state.reset_state
        for state in take_condition_branch(
            PathState(),
            run_flags,
        )
    ] == ["run"]
    assert [
        state.reset_state
        for state in infer_alternative_states(
            PathState(),
            saw_run=True,
            saw_reset=False,
            saw_exact_run=True,
            saw_exact_reset=False,
        )
    ] == ["reset"]
    assert [
        state.reset_state
        for state in infer_alternative_states(
            PathState(),
            saw_run=False,
            saw_reset=True,
            saw_exact_run=False,
            saw_exact_reset=True,
        )
    ] == ["run"]
    assert [
        state.reset_state
        for state in infer_alternative_states(
            PathState(),
            saw_run=True,
            saw_reset=False,
            saw_exact_run=False,
            saw_exact_reset=False,
        )
    ] == ["run", "reset"]
    assert (
        infer_alternative_states(
            PathState(),
            saw_run=True,
            saw_reset=True,
            saw_exact_run=True,
            saw_exact_reset=True,
        )
        == []
    )
    assert (
        clone_with_reset_state(
            PathState(reset_state="run"),
            "reset",
        )
        == []
    )


def test_reset_contamination_helpers_classify_compound_guards_conservatively():
    reset_ref_cf = identifier_key("opseq.reset")
    reset_old_vars_cf: set[str] = set()

    and_flags = classify_reset_condition(
        BoolOp(op="AND", operands=(_varref("OpSeq.Reset"), _varref("Guard"))),
        reset_ref_cf,
        reset_old_vars_cf,
    )
    or_flags = classify_reset_condition(
        BoolOp(op="OR", operands=(_varref("OpSeq.Reset"), _varref("Guard"))),
        reset_ref_cf,
        reset_old_vars_cf,
    )
    run_and_flags = classify_reset_condition(
        BoolOp(op="AND", operands=(NotOp(operand=_varref("OpSeq.Reset")), _varref("Guard"))),
        reset_ref_cf,
        reset_old_vars_cf,
    )

    # Every operand of an AND holds, so a reset operand guarantees the reset
    # state. An OR branch may be taken in either state.
    assert and_flags == ResetConditionFlags(run=False, reset=True, exact_run=False, exact_reset=False)
    assert or_flags == ResetConditionFlags(run=False, reset=False, exact_run=False, exact_reset=False)
    assert run_and_flags == ResetConditionFlags(run=True, reset=False, exact_run=False, exact_reset=False)


def test_reset_contamination_helpers_merge_parallel_paths_and_record_writes():
    counter = Variable(name="Counter", datatype=ScalarDatatype.INTEGER)
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    destination = Variable(name="Destination", datatype=ScalarDatatype.INTEGER)
    status = Variable(name="Status", datatype=ScalarDatatype.INTEGER)
    flag = Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN)
    env = {
        identifier_key("COUNTER"): counter,
        identifier_key("SOURCE"): source,
        identifier_key("DESTINATION"): destination,
        identifier_key("STATUS"): status,
        identifier_key("FLAG"): flag,
    }

    run_state = PathState(reset_state="run")
    reset_state = PathState(reset_state="reset")
    unknown_state = PathState(reset_state="unknown")
    record_mode_write(_varref("Counter.Member"), env, run_state)
    record_mode_write(_varref("Counter"), env, reset_state)
    record_mode_function_call_writes(
        "CopyVariable",
        [_varref("Source"), _varref("Destination"), _varref("Status")],
        env,
        unknown_state,
    )

    merged = merge_parallel_branch_results([[run_state], [unknown_state]])

    assert len(merged) == 1
    assert merged[0].reset_state == "run"
    assert set(merged[0].run_writes) == {
        ("COUNTER", "MEMBER"),
        ("DESTINATION", ""),
        ("STATUS", ""),
    }
    assert merge_parallel_branch_results([[run_state], [reset_state]]) == []
    assert path_covers_write(reset_state.reset_writes, ("COUNTER", "MEMBER")) is True


def test_seq_node_paths_without_debug_cover_remaining_node_kinds() -> None:
    state = PathState()
    env: dict[str, Variable] = {}

    def _collect_block(
        _nodes: object,
        _env: object,
        _reset_ref: object,
        _reset_old: object,
        states: list[PathState],
        **_kwargs: object,
    ) -> list[PathState]:
        return list(states)

    nodes = [
        SFCAlternative(branches=[[]]),
        SFCSubsequence(name="Nested", body=[]),
        SFCTransitionSub(name="NestedTransition", body=[]),
        object(),
    ]

    for node in nodes:
        result = collect_seq_node_paths(
            node,
            env,
            "OpSeq.Reset",
            set(),
            [state],
            collect_stmt_block_paths=_collect_block,
        )
        assert result == [state]

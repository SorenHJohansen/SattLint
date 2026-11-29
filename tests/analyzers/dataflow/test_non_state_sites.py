"""Regression tests for non-STATE cross-site write conflicts."""

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
    DataType,
    Equation,
    FrameModule,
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
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import (
    Assignment,
    BoolOp,
    Compare,
    FuncCall,
    IfStmt,
    NotOp,
    SLExpression,
    VarRef,
)

from sattlint.analyzers.dataflow import analyze_dataflow
from sattlint.analyzers.framework import Issue
from sattlint.analyzers.variables import analyze_variables
from sattlint.reporting.variables_report import IssueKind

_MULTI_SITE_KIND = "dataflow.non_state_multi_site"


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _eq(name: str, code: list[CodeItem]) -> Equation:
    return Equation(name=name, position=(0.0, 0.0), size=(1.0, 1.0), code=code)


def _varref(name: str, state: str | None = None) -> VarRef:
    return VarRef(name=name, state=state)


def _assign(name: str, value: SLExpression) -> Assignment:
    return Assignment(target=_varref(name), value=value)


def _step(name: str, statements: list[CodeItem]) -> SFCStep:
    return SFCStep(kind="step", name=name, code=SFCCodeBlocks(active=statements))


def _sequence(nodes: list[SFCBodyItem]) -> Sequence:
    return Sequence(
        name="SeqMain",
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=nodes,
    )


def _sequence_bp(branches: list[list[CodeItem]], *, parallel: bool) -> BasePicture:
    steps: list[list[SFCBodyItem]] = [[_step(f"Step{index}", statements)] for index, statements in enumerate(branches)]
    block = SFCParallel(branches=steps) if parallel else SFCAlternative(branches=steps)
    return BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="Shared", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(sequences=[_sequence([block])], equationblocks=[]),
    )


def _frame(name: str, *, local: str, writes: int = 1) -> FrameModule:
    return FrameModule(
        header=_hdr(name),
        moduleparameters=[],
        localvariables=[Variable(name=local, datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[_eq(f"Write{index}", [_assign(local, index)]) for index in range(1, writes + 1)],
            sequences=[],
        ),
    )


def _multi_site_issues(bp: BasePicture) -> list[Issue]:
    return [issue for issue in analyze_dataflow(bp).issues if issue.kind == _MULTI_SITE_KIND]


def _root(
    *,
    localvariables: list[Variable],
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance],
) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        localvariables=localvariables,
        submodules=submodules,
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )


def _record_picture(*, state: bool, declare_record: bool = True) -> BasePicture:
    payload = DataType(
        name="Payload",
        description=None,
        datecode=None,
        var_list=[
            Variable(name="Left", datatype=ScalarDatatype.INTEGER),
            Variable(name="Right", datatype=ScalarDatatype.INTEGER),
        ],
    )
    return BasePicture(
        header=_hdr("Root"),
        datatype_defs=[payload] if declare_record else [],
        localvariables=[Variable(name="Shared", datatype="Payload", state=state)],
        modulecode=ModuleCode(
            equationblocks=[
                _eq("One", [_assign("Shared.Left", 1)]),
                _eq("Two", [_assign("Shared.Left", 2)]),
            ],
            sequences=[],
        ),
    )


@pytest.mark.parametrize("declare_record", [True, False])
def test_a_state_record_keeps_its_flag_through_a_field_write(declare_record: bool) -> None:
    """The declaration's STATE flag covers a field, resolved layout or not."""
    assert _multi_site_issues(_record_picture(state=True, declare_record=declare_record)) == []


def test_a_non_state_record_with_field_writes_reports_one_conflict() -> None:
    issues = _multi_site_issues(_record_picture(state=False))

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["symbol"] == "Root.Shared.Left"


def _record_writer_picture(*children: SingleModule) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        datatype_defs=[
            DataType(
                name="Payload",
                description=None,
                datecode=None,
                var_list=[
                    Variable(name="Left", datatype=ScalarDatatype.INTEGER),
                    Variable(name="Right", datatype=ScalarDatatype.INTEGER),
                ],
            )
        ],
        localvariables=[Variable(name="Shared", datatype="Payload")],
        submodules=list(children),
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )


def _mapped_record_child(
    name: str,
    code: list[CodeItem],
    *,
    localvariables: list[Variable] | None = None,
) -> SingleModule:
    return SingleModule(
        header=_hdr(name),
        moduledef=None,
        moduleparameters=[Variable(name="Target", datatype="Payload")],
        localvariables=localvariables or [],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[_eq("Work", code)], sequences=[]),
        parametermappings=[
            ParameterMapping(
                target=_varref("Target"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("Shared"),
                source_literal=None,
            )
        ],
    )


def test_a_whole_record_write_conflicts_with_a_sibling_field_write() -> None:
    """Two children reach one parent record, so the sites share a symbol."""
    bp = _record_writer_picture(
        _mapped_record_child("Whole", [_assign("Target", 1)]),
        _mapped_record_child("Field", [_assign("Target.Left", 1)]),
    )

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["symbol"] == "Root.Shared"


def test_two_siblings_writing_disjoint_fields_do_not_conflict() -> None:
    bp = _record_writer_picture(
        _mapped_record_child("Left", [_assign("Target.Left", 1)]),
        _mapped_record_child("Right", [_assign("Target.Right", 2)]),
    )

    assert _multi_site_issues(bp) == []


def test_a_whole_record_read_does_not_group_disjoint_field_writes() -> None:
    """A read holds the group together, but only overlapping writes conflict."""
    bp = _record_writer_picture(
        _mapped_record_child(
            "Reader",
            [_assign("Sink", _varref("Target"))],
            localvariables=[Variable(name="Sink", datatype=ScalarDatatype.INTEGER)],
        ),
        _mapped_record_child("Left", [_assign("Target.Left", 1)]),
        _mapped_record_child("Right", [_assign("Target.Right", 2)]),
    )

    assert _multi_site_issues(bp) == []


def _global_worker() -> ModuleTypeDef:
    return ModuleTypeDef(
        name="Worker",
        moduleparameters=[Variable(name="Target", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=[_eq("Write", [_assign("Target", 1)])], sequences=[]),
    )


def _global_instance(name: str, source: str) -> ModuleTypeInstance:
    return ModuleTypeInstance(
        header=_hdr(name),
        moduletype_name="Worker",
        parametermappings=[
            ParameterMapping(
                target=_varref("Target"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=True,
                source=_varref(source),
                source_literal=None,
            )
        ],
    )


def test_two_instances_writing_one_mapped_global_conflict() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[_global_worker()],
        localvariables=[Variable(name="Counter", datatype=ScalarDatatype.INTEGER)],
        submodules=[_global_instance("First", "Counter"), _global_instance("Second", "Counter")],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["symbol"] == "Root.Counter"


def test_two_instances_writing_distinct_mapped_globals_do_not_conflict() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[_global_worker()],
        localvariables=[
            Variable(name="Counter", datatype=ScalarDatatype.INTEGER),
            Variable(name="Other", datatype=ScalarDatatype.INTEGER),
        ],
        submodules=[_global_instance("First", "Counter"), _global_instance("Second", "Other")],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )

    assert _multi_site_issues(bp) == []


def _writing_typedef(name: str, shared: str, *, partner: str | None = None) -> ModuleTypeDef:
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = (
        []
        if partner is None
        else [ModuleTypeInstance(header=_hdr(f"{partner}Instance"), moduletype_name=partner, parametermappings=[])]
    )
    return ModuleTypeDef(
        name=name,
        moduleparameters=[],
        localvariables=[Variable(name=shared, datatype=ScalarDatatype.INTEGER)],
        submodules=submodules,
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[
                _eq("One", [_assign(shared, 1)]),
                _eq("Two", [_assign(shared, 2)]),
            ],
            sequences=[],
        ),
    )


def _typedef_picture(
    moduletypes: list[ModuleTypeDef],
    *,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        moduletype_defs=moduletypes,
        localvariables=[],
        submodules=submodules or [],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )


def test_mutually_recursive_uninstantiated_typedefs_are_walked() -> None:
    """Neither member has an invocation, so one root walk reaches both bodies."""
    bp = _typedef_picture(
        [
            _writing_typedef("Alpha", "AlphaShared", partner="Beta"),
            _writing_typedef("Beta", "BetaShared", partner="Alpha"),
        ]
    )

    issues = _multi_site_issues(bp)

    symbols = sorted(str(issue.data["symbol"]) for issue in issues if issue.data is not None)
    assert len(symbols) == 2
    assert any("AlphaShared" in symbol for symbol in symbols)
    assert any("BetaShared" in symbol for symbol in symbols)


def test_a_single_uninstantiated_typedef_keeps_its_finding() -> None:
    bp = _typedef_picture([_writing_typedef("Solo", "SoloShared")])

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].data is not None
    assert "SoloShared" in str(issues[0].data["symbol"])


def test_an_invoked_typedef_is_walked_once_at_its_instance() -> None:
    bp = _typedef_picture(
        [_writing_typedef("Worker", "Shared")],
        submodules=[ModuleTypeInstance(header=_hdr("WorkerInst"), moduletype_name="Worker", parametermappings=[])],
    )

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].module_path == ["Root", "WorkerInst"]


def test_frame_local_written_by_two_equations_reports_one_conflict() -> None:
    bp = _root(localvariables=[], submodules=[_frame("Frame", local="Inner", writes=2)])

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].module_path == ["Root", "Frame"]
    assert issues[0].data is not None
    assert issues[0].data["symbol"] == "Root.Frame.Inner"


def test_frame_local_shadowing_a_root_global_keeps_the_symbols_apart() -> None:
    root_write = _eq("RootWrite", [_assign("Inner", 0)])
    frame = _frame("Frame", local="Inner")
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="Inner", datatype=ScalarDatatype.INTEGER)],
        submodules=[frame],
        modulecode=ModuleCode(equationblocks=[root_write], sequences=[]),
    )

    assert _multi_site_issues(bp) == []
    shadowing = [
        issue
        for issue in analyze_variables(bp, selected_issue_kinds=frozenset({IssueKind.SHADOWING})).issues
        if issue.kind is IssueKind.SHADOWING
    ]
    assert len(shadowing) == 1


def test_two_frames_writing_their_own_locals_do_not_conflict() -> None:
    bp = _root(localvariables=[], submodules=[_frame("FrameA", local="Inner"), _frame("FrameB", local="Inner")])

    assert _multi_site_issues(bp) == []


def test_frame_and_single_module_locals_resolve_independently() -> None:
    single = SingleModule(
        header=_hdr("Single"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[Variable(name="Inner", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[_eq("WriteSingle", [_assign("Inner", 2)])], sequences=[]),
        parametermappings=[],
    )
    bp = _root(localvariables=[], submodules=[_frame("Frame", local="Inner"), single])

    assert _multi_site_issues(bp) == []


def test_parallel_branches_are_concurrent_write_sites() -> None:
    bp = _sequence_bp([[_assign("Shared", 1)], [_assign("Shared", 2)]], parallel=True)

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["continuous_sites"] == [
        {
            "module_path": ["Root"],
            "site": "STEP:Step0:ACTIVE",
            "kinds": ["write"],
            "evidence_sites": ["STEP:Step0:ACTIVE"],
        },
        {
            "module_path": ["Root"],
            "site": "STEP:Step1:ACTIVE",
            "kinds": ["write"],
            "evidence_sites": ["STEP:Step1:ACTIVE"],
        },
    ]


def test_alternative_branches_remain_mutually_exclusive() -> None:
    bp = _sequence_bp([[_assign("Shared", 1)], [_assign("Shared", 2)]], parallel=False)

    assert _multi_site_issues(bp) == []


def test_two_parallel_blocks_at_the_same_level_keep_separate_branches() -> None:
    first = SFCParallel(
        branches=[
            [_step("Work", [_assign("Shared", 1)])],
            [_step("Idle", [_assign("Other", 1)])],
        ]
    )
    second = SFCParallel(branches=[[_step("Work", [_assign("Shared", 2)])]])
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Shared", datatype=ScalarDatatype.INTEGER),
            Variable(name="Other", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(sequences=[_sequence([first, second])], equationblocks=[]),
    )

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].data is not None


def _reset_guard(sequence: str) -> NotOp:
    return NotOp(operand=_varref(f"{sequence}.Reset"))


def _if(condition: SLExpression, statements: list[CodeItem]) -> IfStmt:
    return IfStmt(branches=((condition, tuple(statements)),), else_block=None)


def _guarded_module(name: str, statements: list[CodeItem]) -> SingleModule:
    return SingleModule(
        header=_hdr(name),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[_eq("Calculations", statements)], sequences=[]),
        parametermappings=[],
    )


def test_two_nested_reset_guards_in_one_equation_do_not_hide_a_third_writer() -> None:
    nested = _if(
        _reset_guard("PhaseSequence"),
        [_if(_reset_guard("OtherSequence"), [_assign("Shared", 1)])],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="Shared", datatype=ScalarDatatype.INTEGER)],
        submodules=[
            _guarded_module("Fyld", [nested]),
            _guarded_module("Toem", [_if(_reset_guard("ThirdSequence"), [_assign("Shared", 2)])]),
        ],
        modulecode=None,
    )

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["symbol"] == "Root.Shared"


def _compare(name: str, operator: str, value: int) -> Compare:
    return Compare(left=_varref(name), op=operator, right=value)


def _guarded_equations(first: SLExpression, second: SLExpression) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Shared", datatype=ScalarDatatype.INTEGER),
            Variable(name="Mode", datatype=ScalarDatatype.INTEGER),
            Variable(name="Other", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                _eq("One", [_if(first, [_assign("Shared", 1)])]),
                _eq("Two", [_if(second, [_assign("Shared", 2)])]),
            ],
            sequences=[],
        ),
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (_compare("Mode", "==", 1), _compare("Mode", "==", 2)),
        (_compare("Mode", "==", 1), _compare("Mode", "<>", 1)),
        (_compare("Mode", "<", 1), _compare("Mode", ">=", 1)),
        (_compare("Mode", "<=", 1), _compare("Mode", ">", 1)),
        (
            BoolOp(op="AND", operands=(_compare("Mode", "==", 1), _compare("Other", "==", 2))),
            NotOp(operand=_compare("Mode", "==", 1)),
        ),
    ],
)
def test_exclusive_guards_in_separate_equations_do_not_report_a_conflict(
    first: SLExpression,
    second: SLExpression,
) -> None:
    """Only one of two provably disjoint guards can hold in one scan."""
    assert _multi_site_issues(_guarded_equations(first, second)) == []


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (_compare("Mode", "==", 1), _compare("Mode", "==", 1)),
        (_compare("Mode", "==", 1), _compare("Other", "==", 2)),
        (_compare("Mode", "<>", 1), _compare("Mode", "<>", 2)),
        (_compare("Mode", "<", 1), _compare("Mode", "<=", 1)),
        (
            BoolOp(op="OR", operands=(_compare("Mode", "==", 1), _compare("Other", "==", 2))),
            NotOp(operand=_compare("Mode", "==", 1)),
        ),
        (FuncCall(name="UnknownCheck", args=()), _compare("Mode", "==", 1)),
    ],
)
def test_overlapping_or_unknown_guards_still_report_a_conflict(
    first: SLExpression,
    second: SLExpression,
) -> None:
    """A guard that is not proven disjoint never hides a lost write."""
    issues = _multi_site_issues(_guarded_equations(first, second))

    assert len(issues) == 1


def test_an_unguarded_equation_write_conflicts_with_a_guarded_one() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Shared", datatype=ScalarDatatype.INTEGER),
            Variable(name="Mode", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                _eq("One", [_assign("Shared", 1)]),
                _eq("Two", [_if(_compare("Mode", "==", 2), [_assign("Shared", 2)])]),
            ],
            sequences=[],
        ),
    )

    issues = _multi_site_issues(bp)

    assert len(issues) == 1


def test_an_else_branch_is_guarded_by_the_negated_condition() -> None:
    else_branch = IfStmt(
        branches=((_compare("Mode", "==", 1), (_assign("Scratch", 0),)),),
        else_block=(_assign("Shared", 2),),
    )
    one_block: list[CodeItem] = [else_branch]
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Shared", datatype=ScalarDatatype.INTEGER),
            Variable(name="Scratch", datatype=ScalarDatatype.INTEGER),
            Variable(name="Mode", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                _eq("One", one_block),
                _eq("Two", [_if(_compare("Mode", "==", 1), [_assign("Shared", 1)])]),
            ],
            sequences=[],
        ),
    )

    assert _multi_site_issues(bp) == []


def test_complementary_guards_in_separate_equations_are_not_reported() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Shared", datatype=ScalarDatatype.INTEGER),
            Variable(name="Mode", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                _eq("One", [_if(_compare("Mode", "==", 1), [_assign("Shared", 1)])]),
                _eq("Two", [_if(_compare("Mode", "==", 2), [_assign("Shared", 2)])]),
            ],
            sequences=[],
        ),
    )

    assert _multi_site_issues(bp) == []


def test_two_writing_equations_report_an_overwrite_and_a_multi_site_warning() -> None:
    """Both findings describe the same site pair from different angles.

    The dead overwrite is an error about the order inside one scan; the
    multi-site warning is about sites that run independently. Neither is
    suppressed, and the pair counts as one defect, not two.
    """
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="Shared", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(
            equationblocks=[
                _eq("First", [_assign("Shared", 1)]),
                _eq("Second", [_assign("Shared", 2)]),
            ],
            sequences=[],
        ),
    )

    kinds = sorted(issue.kind for issue in analyze_dataflow(bp).issues)

    assert kinds == ["dataflow.dead_overwrite", "dataflow.non_state_multi_site"]

"""Regression tests for non-STATE cross-site write conflicts."""

from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
    Equation,
    FrameModule,
    ModuleCode,
    ModuleHeader,
    ModuleTypeInstance,
    ScalarDatatype,
    Sequence,
    SFCAlternative,
    SFCCodeBlocks,
    SFCParallel,
    SFCStep,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import Assignment, BinOp, SLExpression, VarRef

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


def _increment(name: str) -> Assignment:
    return Assignment(target=_varref(name), value=BinOp(left=_varref(name), op="+", right=1))


def _step(name: str, statements: list[CodeItem]) -> SFCStep:
    return SFCStep(kind="step", name=name, code=SFCCodeBlocks(active=statements))


def _sequence(nodes: list[object]) -> Sequence:
    return Sequence(
        name="SeqMain",
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=nodes,
    )


def _sequence_bp(branches: list[list[CodeItem]], *, parallel: bool) -> BasePicture:
    steps = [[_step(f"Step{index}", statements)] for index, statements in enumerate(branches)]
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

from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    Equation,
    ModuleCode,
    ScalarDatatype,
    Sequence,
    SFCCodeBlocks,
    SFCParallel,
    SFCStep,
    Variable,
)
from sattline_parser.models.expressions import FuncCall, FuncCallStmt

from sattlint.analyzers.dataflow import analyze_dataflow
from sattlint.analyzers.same_cycle import analyze_same_cycle
from sattlint.analyzers.variables import IssueKind, VariablesAnalyzer
from tests.helpers.variable_test_support import (
    hdr as _hdr,
)
from tests.helpers.variable_test_support import (
    state_ref as _state_ref,
)
from tests.helpers.variable_test_support import (
    varref as _varref,
)


def test_sfc_parallel_write_race_detected_for_same_variable():
    sequence = Sequence(
        name="SeqMain",
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[
            SFCParallel(
                branches=[
                    [
                        SFCStep(
                            kind="step",
                            name="Left",
                            code=SFCCodeBlocks(active=[Assignment(target=_varref("Output"), value=1)]),
                        )
                    ],
                    [
                        SFCStep(
                            kind="step",
                            name="Right",
                            code=SFCCodeBlocks(active=[Assignment(target=_varref("Output"), value=2)]),
                        )
                    ],
                ]
            )
        ],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="Output", datatype=ScalarDatatype.INTEGER)],
        modulecode=ModuleCode(sequences=[sequence], equationblocks=[]),
    )

    report = analyze_same_cycle(bp)

    issues = [issue for issue in report.issues if issue.kind == "sfc_parallel_write_race"]
    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["conflicts"] == ["Root.Output"]


def test_dataflow_flags_implicit_same_scan_state_read_in_sequence_step():
    sequence = Sequence(
        name="SeqMain",
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[
            SFCStep(
                kind="step",
                name="Drive",
                code=SFCCodeBlocks(
                    active=[
                        Assignment(target=_state_ref("Flag", "new"), value=True),
                        Assignment(target=_varref("Output"), value=_varref("Flag")),
                    ]
                ),
            )
        ],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN, state=True),
            Variable(name="Output", datatype=ScalarDatatype.BOOLEAN),
        ],
        modulecode=ModuleCode(sequences=[sequence], equationblocks=[]),
    )

    report = analyze_dataflow(bp)

    assert any(
        issue.kind == "dataflow.scan_cycle_implicit_new"
        and issue.data is not None
        and issue.data.get("symbol") == "Flag"
        for issue in report.issues
    )


def test_procedure_status_sinks_are_not_reported_as_procedure_status():
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[
            Variable(name="Source", datatype=ScalarDatatype.INTEGER),
            Variable(name="Destination", datatype=ScalarDatatype.INTEGER),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[
                        FuncCallStmt(
                            call=FuncCall(
                                name="CopyVariable",
                                args=(_varref("Source"), _varref("Destination"), _varref("Status")),
                            )
                        )
                    ],
                )
            ]
        ),
    )

    issues = VariablesAnalyzer(bp).run()

    assert not any(issue.kind is IssueKind.PROCEDURE_STATUS for issue in issues)
    assert not any(issue.kind is IssueKind.NEVER_READ and issue.variable.name == "Status" for issue in issues)
    assert not any(issue.kind is IssueKind.WRITE_WITHOUT_EFFECT and issue.variable.name == "Status" for issue in issues)

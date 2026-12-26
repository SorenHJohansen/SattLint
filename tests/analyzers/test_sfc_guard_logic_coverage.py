"""Behavior tests for SFC guard normalization and transition-logic analysis.

The guard normal form is the contract behind duplicate-transition detection, so
these tests pin both the produced signature records and the findings the SFC
analyzer builds from them.
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from pathlib import Path

import pytest
from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    BinOp,
    BoolOp,
    CodeComment,
    CodeItem,
    Compare,
    IntLiteral,
    ModuleCode,
    NotOp,
    Sequence,
    SFCAlternative,
    SFCBodyItem,
    SFCCodeBlocks,
    SFCFork,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SLExpression,
    VarRef,
)

from sattlint.analyzers import sfc as sfc_module
from sattlint.analyzers.framework import AnalysisContext, Issue
from sattlint.analyzers.sfc import analyze_sfc
from sattlint.analyzers.sfc._sfc_guard_logic import (
    _compare_literal_values,
    _complement_signature,
    _invert_compare_operator,
    _iter_values,
    _leading_transition,
    _normalize_compare_guard,
    _normalize_guard_signature,
    _normalize_logical_guard,
    _signature_literal_value,
    _tuple_parts,
)
from sattlint.analyzers.shared.canonical_conflicts import conflict_rep, paths_conflict
from sattlint.parser_api import parse_source_text
from sattlint.resolution.paths import CanonicalPath
from tests.helpers.variable_test_support import hdr as _hdr
from tests.helpers.variable_test_support import state_ref as _state_ref
from tests.helpers.variable_test_support import varref as _varref

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "semantic" / "analyzer"
DUPLICATE_GUARD_FIXTURE = FIXTURES / "DuplicateGuard.s"


def _step(name: str | None, stmts: list[CodeItem] | None = None) -> SFCStep:
    return SFCStep(kind="step", name=name, code=SFCCodeBlocks(active=list(stmts or [])))


def _transition(name: str | None, condition: SLExpression | None) -> SFCTransition:
    return SFCTransition(name=name, condition=condition)


def _sequence(name: str | None, nodes: list[SFCBodyItem]) -> Sequence:
    return Sequence(name=name, type="sequence", position=(0.0, 0.0), size=(1.0, 1.0), code=list(nodes))


def _guard_issues(nodes: list[SFCBodyItem], *, sequence_name: str | None = "SeqMain") -> list[Issue]:
    bp = BasePicture(
        header=_hdr("Root"),
        modulecode=ModuleCode(sequences=[_sequence(sequence_name, nodes)], equationblocks=[]),
    )
    return [issue for issue in analyze_sfc(bp).issues if issue.kind == "sfc_duplicate_transition_guard"]


def _duplicate_pair(
    first: SLExpression,
    second: SLExpression,
    *,
    first_name: str | None = "OpenPrimary",
    second_name: str | None = "OpenBackup",
) -> SFCAlternative:
    return SFCAlternative(
        branches=[
            [_transition(first_name, first)],
            [_transition(second_name, second)],
        ]
    )


# --- Canonical path conflict helpers ---------------------------------------


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (("Root", "Rec"), ("Root", "Rec"), True),
        (("Root", "Rec"), ("Root", "Rec", "Field"), True),
        (("Root", "Rec", "Field"), ("Root", "Rec"), True),
        (("Root", "Rec"), ("Root", "Other"), False),
        (("Root", "Rec", "Left"), ("Root", "Rec", "Right"), False),
        (("Root", "rec"), ("Root", "REC", "Field"), True),
    ],
)
def test_paths_conflict_matches_prefix_overlap_in_either_direction(
    left: tuple[str, ...],
    right: tuple[str, ...],
    expected: bool,
) -> None:
    assert paths_conflict(CanonicalPath(left), CanonicalPath(right)) is expected
    assert paths_conflict(CanonicalPath(right), CanonicalPath(left)) is expected


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        (("Root", "Rec"), ("Root", "Rec", "Field"), ("Root", "Rec")),
        (("Root", "Rec", "Field"), ("Root", "Rec"), ("Root", "Rec")),
        (("Root", "Left"), ("Root", "Right"), ("Root", "Left")),
        (("Root",), ("Root", "Right"), ("Root",)),
    ],
)
def test_conflict_rep_returns_the_shorter_path(
    left: tuple[str, ...],
    right: tuple[str, ...],
    expected: tuple[str, ...],
) -> None:
    assert conflict_rep(CanonicalPath(left), CanonicalPath(right)).segments == expected


# --- Signature primitives --------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ((1, 2), (1, 2)),
        ((), ()),
        (1, None),
        ([1, 2], None),
        ("ab", None),
    ],
)
def test_tuple_parts_accepts_only_tuples(value: object, expected: tuple[object, ...] | None) -> None:
    assert _tuple_parts(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([1, 2], [1, 2]),
        ((1, 2), [1, 2]),
        ((), []),
        (None, []),
        ("ab", []),
    ],
)
def test_iter_values_returns_a_list_for_sequences_only(value: object, expected: list[object]) -> None:
    assert _iter_values(value) == expected


@pytest.mark.parametrize(
    ("signature", "expected"),
    [
        (("bool", True), True),
        (("int", 3), 3),
        (("float", 2.5), 2.5),
        (("str", "Tag"), "Tag"),
        (("text", "Tag"), None),
        (("int", None), None),
        (("int",), None),
        (3, None),
    ],
)
def test_signature_literal_value_reads_tagged_scalar_leaves(
    signature: object,
    expected: object,
) -> None:
    assert _signature_literal_value(signature) is expected


@pytest.mark.parametrize(
    ("left", "operator", "right", "expected"),
    [
        (1, "==", 1, True),
        (1, "<>", 2, True),
        (1, "<", 2, True),
        (2, ">", 1, True),
        (1, "<=", 1, True),
        (2, ">=", 1, True),
        (1, ">=", 2, False),
        (1, "AND", 2, None),
        ("Text", "<", 1, None),
    ],
)
def test_compare_literal_values_folds_matching_operators_and_rejects_mixed_types(
    left: bool | int | float | str,
    operator: str,
    right: bool | int | float | str,
    expected: bool | None,
) -> None:
    assert _compare_literal_values(left, operator, right) is expected


@pytest.mark.parametrize(
    ("operator", "expected"),
    [
        ("<", ">"),
        (">", "<"),
        ("<=", ">="),
        (">=", "<="),
        ("==", "=="),
        ("<>", "<>"),
    ],
)
def test_invert_compare_operator_flips_only_ordered_operators(operator: str, expected: str) -> None:
    assert _invert_compare_operator(operator) == expected


@pytest.mark.parametrize(
    ("signature", "expected"),
    [
        (("bool", True), ("bool", False)),
        (("bool", False), ("bool", True)),
        (("not", ("var", "A")), ("var", "A")),
        (("var", "A"), ("not", ("var", "A"))),
        ("raw", ("not", "raw")),
        ((), ("not", ())),
        (("compare", "==", 1, 2), ("compare", "<>", 1, 2)),
        (("compare", "<>", 1, 2), ("compare", "==", 1, 2)),
        (("compare", "<", 1, 2), ("compare", ">=", 1, 2)),
        (("compare", ">", 1, 2), ("compare", "<=", 1, 2)),
        (("compare", "<=", 1, 2), ("compare", ">", 1, 2)),
        (("compare", ">=", 1, 2), ("compare", "<", 1, 2)),
        (("compare", 7, 1, 2), ("not", ("compare", 7, 1, 2))),
        (("compare", "AND", 1, 2), ("not", ("compare", "AND", 1, 2))),
        (("compare", "==", 1), ("not", ("compare", "==", 1))),
    ],
)
def test_complement_signature_inverts_booleans_negations_and_comparisons(
    signature: object,
    expected: object,
) -> None:
    assert _complement_signature(signature) == expected


@pytest.mark.parametrize(
    ("kind", "parts", "expected"),
    [
        ("and", [], ("bool", True)),
        ("or", [], ("bool", False)),
        ("and", [("bool", True), ("var", "A")], ("var", "A")),
        ("or", [("bool", False), ("var", "A")], ("var", "A")),
        ("and", [("var", "A"), ("bool", False)], ("bool", False)),
        ("or", [("var", "A"), ("bool", True)], ("bool", True)),
        ("and", [("var", "A"), ("var", "A")], ("var", "A")),
        ("and", [("var", "B"), ("var", "A")], ("and", (("var", "A"), ("var", "B")))),
        ("or", [("var", "B"), ("var", "A")], ("or", (("var", "A"), ("var", "B")))),
        ("and", [("var", "A"), ("not", ("var", "A"))], ("bool", False)),
        ("or", [("var", "A"), ("not", ("var", "A"))], ("bool", True)),
        ("and", [("and", [("var", "A"), ("var", "B")]), ("var", "C")], ("and", None)),
        ("and", [("and", (("var", "A"), ("var", "B"))), ("var", "C")], ("and", None)),
    ],
)
def test_normalize_logical_guard_flattens_dedupes_and_detects_contradiction(
    kind: str,
    parts: list[object],
    expected: object,
) -> None:
    signature = _normalize_logical_guard(kind, parts)

    if expected == ("and", None):
        assert signature == ("and", (("var", "A"), ("var", "B"), ("var", "C")))
    else:
        assert signature == expected


@pytest.mark.parametrize(
    ("left", "operator", "right", "expected"),
    [
        (1, "<", 2, ("bool", True)),
        (2, ">=", 3, ("bool", False)),
        ("Tag", "==", "Tag", ("bool", True)),
        (_varref("Flag"), "==", _varref("Flag"), ("bool", True)),
        (_varref("Flag"), "<", _varref("Flag"), ("bool", False)),
        (_varref("Flag"), "AND", _varref("Flag"), ("compare", "AND", ("var", "FLAG"), ("var", "FLAG"))),
        (
            _varref("Zeta"),
            "==",
            _varref("Alpha"),
            ("compare", "==", ("var", "ALPHA"), ("var", "ZETA")),
        ),
        (
            _varref("Alpha"),
            "<=",
            _varref("Zeta"),
            ("compare", "<=", ("var", "ALPHA"), ("var", "ZETA")),
        ),
        (
            _varref("Zeta"),
            "<",
            _varref("Alpha"),
            ("compare", ">", ("var", "ALPHA"), ("var", "ZETA")),
        ),
        (
            _varref("Flag"),
            "<",
            1,
            ("compare", ">", ("int", 1), ("var", "FLAG")),
        ),
        (
            "Text",
            "<",
            1,
            ("compare", ">", ("int", 1), ("str", "Text")),
        ),
    ],
)
def test_normalize_compare_guard_folds_literals_and_orders_operands(
    left: object,
    operator: str,
    right: object,
    expected: object,
) -> None:
    assert _normalize_compare_guard(left, operator, right) == expected


# --- Guard extraction ------------------------------------------------------


@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        (True, ("bool", True)),
        (False, ("bool", False)),
        (3, ("int", 3)),
        (2.5, ("float", 2.5)),
        ("Tag", ("str", "Tag")),
        (_varref("Permit"), ("var", "PERMIT")),
        (_state_ref("Counter", "old"), ("var", "COUNTER", "old")),
        (VarRef(name=""), ("text", "")),
        (NotOp(operand=True), ("bool", False)),
        (NotOp(operand=False), ("bool", True)),
        (NotOp(operand=_varref("Permit")), ("not", ("var", "PERMIT"))),
        (NotOp(operand=NotOp(operand=_varref("Permit"))), ("var", "PERMIT")),
        (BoolOp(op="AND", operands=(True, _varref("Permit"))), ("var", "PERMIT")),
        (BoolOp(op="AND", operands=(True, True)), ("bool", True)),
        (BoolOp(op="OR", operands=(False, False)), ("bool", False)),
        (BoolOp(op="AND", operands=(_varref("Permit"), False)), ("bool", False)),
        (BoolOp(op="OR", operands=(_varref("Permit"), True)), ("bool", True)),
        (
            BoolOp(op="AND", operands=(_varref("Ready"), _varref("Permit"))),
            ("and", (("var", "PERMIT"), ("var", "READY"))),
        ),
        (
            BoolOp(op="OR", operands=(_varref("Ready"), _varref("Permit"))),
            ("or", (("var", "PERMIT"), ("var", "READY"))),
        ),
        (
            BoolOp(
                op="AND",
                operands=(_varref("Flag"), BoolOp(op="AND", operands=(_varref("Ready"), _varref("Permit")))),
            ),
            ("and", (("var", "FLAG"), ("var", "PERMIT"), ("var", "READY"))),
        ),
        (
            Compare(left=_varref("Permit"), op="==", right=True),
            ("compare", "==", ("bool", True), ("var", "PERMIT")),
        ),
        (BinOp(left=_varref("A"), op="+", right=IntLiteral(1)), ("text", "(a + 1)")),
    ],
)
def test_guard_signature_covers_every_expression_shape(expr: object, expected: object) -> None:
    assert _normalize_guard_signature(expr) == expected


@pytest.mark.parametrize(
    ("branch", "expected_name"),
    [
        ([], None),
        ([CodeComment(text="Branch notes")], None),
        ([CodeComment(text="Branch notes"), _step("Work")], None),
        ([CodeComment(text="Branch notes"), _transition("Gate", True)], "Gate"),
        ([_transition("Gate", True), _step("Work")], "Gate"),
    ],
)
def test_leading_transition_skips_comments_and_stops_at_the_first_node(
    branch: list[SFCBodyItem],
    expected_name: str | None,
) -> None:
    transition = _leading_transition(branch)

    assert (transition.name if transition is not None else None) == expected_name


# --- Transition duplicate detection ---------------------------------------


def test_duplicate_leading_guards_from_the_parsed_fixture_are_reported() -> None:
    base_picture = parse_source_text(DUPLICATE_GUARD_FIXTURE.read_text())

    report = analyze_sfc(base_picture, selected_issue_kinds={"sfc_duplicate_transition_guard"})

    assert [issue.kind for issue in report.issues] == ["sfc_duplicate_transition_guard"]
    issue = report.issues[0]
    assert issue.message == (
        "Sequence 'Alt' has sibling alternative branches with equivalent entry guards: 'TrA', 'TrB'."
    )
    assert issue.module_path == ["BasePicture"]
    assert issue.data == {
        "sequence": "Alt",
        "branch_path": [],
        "branch_indices": [1, 2],
        "transition_names": ["TrA", "TrB"],
        "conditions": ["Selector == 1", "Selector == 1"],
        "normalized_guard": "('compare', '==', ('int', 1), ('var', 'SELECTOR'))",
        "site": "SQ:Alt",
        "context": "Selector == 1 OR Selector == 1",
    }


@pytest.mark.parametrize(
    ("condition", "expected_guard"),
    [
        (1, "('int', 1)"),
        (2.5, "('float', 2.5)"),
        ("Go", "('str', 'Go')"),
        (True, "('bool', True)"),
    ],
)
def test_duplicate_guards_compare_literal_conditions_by_their_normal_form(
    condition: SLExpression,
    expected_guard: str,
) -> None:
    issues = _guard_issues([_duplicate_pair(condition, condition)])

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["normalized_guard"] == expected_guard


def test_equivalent_guards_that_differ_in_operand_order_are_reported() -> None:
    issues = _guard_issues(
        [
            _duplicate_pair(
                BoolOp(op="AND", operands=(_varref("Permit"), _varref("Ready"))),
                BoolOp(op="AND", operands=(_varref("Ready"), _varref("Permit"))),
            )
        ]
    )

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["normalized_guard"] == "('and', (('var', 'PERMIT'), ('var', 'READY')))"
    assert issues[0].data["conditions"] == ["Permit AND Ready", "Ready AND Permit"]
    assert issues[0].data["context"] == "Permit AND Ready OR Ready AND Permit"


def test_guard_and_its_complement_normalize_to_contradictory_but_distinct_guards() -> None:
    issues = _guard_issues(
        [
            _duplicate_pair(
                _varref("Permit"),
                NotOp(operand=_varref("Permit")),
            )
        ]
    )

    # Contradictory guards are not duplicates: one branch is open exactly when
    # the other is closed.
    assert issues == []


def test_three_equivalent_branches_report_one_group_with_every_branch() -> None:
    issues = _guard_issues(
        [
            SFCAlternative(
                branches=[
                    [_transition("TrA", _varref("Permit"))],
                    [_transition("TrB", _varref("Permit"))],
                    [_step("Idle"), _transition("TrC", _varref("Permit"))],
                ]
            )
        ]
    )

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["transition_names"] == ["TrA", "TrB"]
    assert issues[0].data["branch_indices"] == [1, 2]


def test_unnamed_transitions_use_positional_placeholder_names() -> None:
    issues = _guard_issues([_duplicate_pair(True, True, first_name=None, second_name=None)])

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["transition_names"] == ["<unnamed branch 1>", "<unnamed branch 2>"]
    assert issues[0].message == (
        "Sequence 'SeqMain' has sibling alternative branches with equivalent entry guards: "
        "'<unnamed branch 1>', '<unnamed branch 2>'."
    )


@pytest.mark.parametrize(
    ("leading_node", "expected_names"),
    [
        (_step("Idle"), []),
        (CodeComment(text="only a comment"), ["OpenPrimary", "OpenBackup"]),
    ],
)
def test_only_the_first_real_node_decides_the_branch_entry(
    leading_node: SFCBodyItem,
    expected_names: list[str],
) -> None:
    nodes: list[SFCBodyItem] = [
        SFCAlternative(
            branches=[
                [leading_node, _transition("OpenPrimary", _varref("Go"))],
                [leading_node, _transition("OpenBackup", _varref("Go"))],
            ]
        )
    ]

    issues = _guard_issues(nodes)

    assert [issue.data["transition_names"] for issue in issues if issue.data is not None] == (
        [expected_names] if expected_names else []
    )


def test_empty_branch_produces_no_leading_transition() -> None:
    assert _guard_issues([SFCAlternative(branches=[[], [_transition("Gate", True)]])]) == []


def test_nested_alternative_branches_report_the_nested_branch_path() -> None:
    outer = SFCAlternative(
        branches=[
            [_duplicate_pair(_varref("Go"), _varref("Go"), first_name="InnerA", second_name="InnerB")],
            [_step("Other")],
        ]
    )

    issues = _guard_issues([outer])

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["branch_path"] == [0]
    assert issues[0].data["site"] == "SQ:SeqMain branch 1"
    assert issues[0].message == (
        "Sequence 'SeqMain' branch 1 has sibling alternative branches with equivalent entry guards: 'InnerA', 'InnerB'."
    )


@pytest.mark.parametrize("container", ["parallel", "subsequence", "transition_sub"])
def test_guard_checks_reach_branches_nested_in_sequence_structure(container: str) -> None:
    duplicate = _duplicate_pair(_varref("Go"), _varref("Go"))

    if container == "parallel":
        nodes: list[SFCBodyItem] = [SFCParallel(branches=[[duplicate], [_step("Other")]])]
        expected_branch_path: list[int] = [0]
    elif container == "subsequence":
        nodes = [SFCSubsequence(name="Nested", body=[duplicate])]
        expected_branch_path = []
    else:
        nodes = [SFCTransitionSub(name="GateSub", body=[duplicate])]
        expected_branch_path = []

    issues = _guard_issues(nodes)

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["branch_path"] == expected_branch_path
    assert issues[0].data["transition_names"] == ["OpenPrimary", "OpenBackup"]


def test_each_sequence_reports_its_own_duplicate_group() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        modulecode=ModuleCode(
            sequences=[
                _sequence("First", [_duplicate_pair(_varref("Go"), _varref("Go"))]),
                _sequence(None, [_duplicate_pair(_varref("Stop"), _varref("Stop"))]),
            ],
            equationblocks=[],
        ),
    )

    issues = [issue for issue in analyze_sfc(bp).issues if issue.kind == "sfc_duplicate_transition_guard"]

    assert [issue.data["sequence"] if issue.data is not None else None for issue in issues] == ["First", ""]
    assert issues[1].message == (
        "Sequence '' has sibling alternative branches with equivalent entry guards: 'OpenPrimary', 'OpenBackup'."
    )
    assert issues[1].data is not None
    assert issues[1].data["site"] == "SQ:"


# --- Fork classification entrypoints --------------------------------------


@pytest.mark.parametrize(
    ("node", "terminator", "expected"),
    [
        (_step("Later"), sfc_module.SfcTerminator(kind="SFCBreak"), False),
        (_step("Later"), sfc_module.SfcTerminator(kind="SFCFork"), False),
        (_step(None), sfc_module.SfcTerminator(kind="SFCFork", targets=("Later",)), False),
        (_step("Later"), sfc_module.SfcTerminator(kind="SFCFork", targets=("later",)), True),
        (_step("Later"), sfc_module.SfcTerminator(kind="SFCFork", targets=("Other",)), False),
    ],
)
def test_forward_fork_target_requires_a_named_fork_target(
    node: object,
    terminator: sfc_module.SfcTerminator,
    expected: bool,
) -> None:
    assert sfc_module._is_forward_fork_target(node, terminator) is expected


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        (SFCStep(kind="step", name="Idle", code=SFCCodeBlocks()), True),
        (
            SFCStep(
                kind="step",
                name="Work",
                code=SFCCodeBlocks(active=[Assignment(target=_varref("Out"), value=1)]),
            ),
            False,
        ),
        (SFCStep(kind="step", name="Break", code=SFCCodeBlocks(), fork=SFCFork(targets=("Done",))), False),
        (SFCTransition(name="Gate", condition=True), False),
    ],
)
def test_empty_step_classifier_requires_a_code_free_step_without_a_fork(
    node: object,
    expected: bool,
) -> None:
    assert sfc_module._is_empty_step(node) is expected


def test_substep_name_is_a_legal_cross_sequence_fork_target() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    "Startup",
                    [
                        _step("Start"),
                        SFCTransition(name="Jump", condition=True, fork=SFCFork(targets=("NestedStep",))),
                    ],
                ),
                _sequence(
                    "Worker",
                    [SFCSubsequence(name="NestedStep", kind="substep", body=[_step("Inner")])],
                ),
            ],
            equationblocks=[],
        ),
    )

    report = analyze_sfc(bp, selected_issue_kinds={"sfc_cross_sequence_fork"})

    assert [issue.kind for issue in report.issues] == ["sfc_cross_sequence_fork"]
    assert report.issues[0].data is not None
    assert report.issues[0].data["target"] == "NestedStep"
    assert report.issues[0].data["target_sequence"] == "Worker"


def test_fork_target_naming_only_a_plain_subsequence_is_not_classified() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    "Main",
                    [
                        _step("Spin"),
                        SFCTransition(name="Gate", condition=True, fork=SFCFork(targets=("Nested",))),
                        SFCSubsequence(name="Nested", kind="sequence", body=[_step("Inner")]),
                    ],
                )
            ],
            equationblocks=[],
        ),
    )

    report = analyze_sfc(bp, selected_issue_kinds={"sfc_self_fork", "sfc_cross_sequence_fork"})

    assert report.issues == []


# --- Analyzer entrypoints --------------------------------------------------


def test_run_entrypoint_returns_a_report_for_the_picture() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    "Main",
                    [
                        SFCStep(kind="init", name="Start", code=SFCCodeBlocks()),
                        _duplicate_pair(_varref("Go"), _varref("Go")),
                    ],
                )
            ],
            equationblocks=[],
        ),
    )

    report = sfc_module.run(AnalysisContext(base_picture=bp))

    assert report.name == "Root"
    assert [issue.kind for issue in report.issues] == ["sfc_duplicate_transition_guard"]


def test_empty_issue_selection_collects_nothing() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        modulecode=ModuleCode(
            sequences=[_sequence("Main", [_duplicate_pair(_varref("Go"), _varref("Go"))])],
            equationblocks=[],
        ),
    )

    assert analyze_sfc(bp, selected_issue_kinds=frozenset()).issues == []


def test_reordered_equivalent_compare_guards_are_reported() -> None:
    """`Mode < 2` and `2 > Mode` are the same guard in a different order."""
    issues = _guard_issues(
        [
            _duplicate_pair(
                Compare(left=_varref("Mode"), op="<", right=IntLiteral(2)),
                Compare(left=IntLiteral(2), op=">", right=_varref("Mode")),
            )
        ]
    )

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["normalized_guard"] == "('compare', '>', ('int', 2), ('var', 'MODE'))"

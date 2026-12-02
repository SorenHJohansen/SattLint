# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

"""Focused tests for shared dependency-usage fact collection."""

from __future__ import annotations

from sattlint.analyzers.shared._dependency_usage_facts import (
    DependencyUsageFactCollector,
    collect_statement_facts,
)
from sattlint.analyzers.shared.statement_sites import BlockKind
from sattlint.parser_api import (
    Assignment,
    BasePicture,
    BinOp,
    Equation,
    FuncCall,
    IfStmt,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    Sequence,
    SFCCodeBlocks,
    SFCStep,
    SFCTransition,
    Variable,
    VarRef,
)
from sattlint.utils.casefolding import identifier_key


def test_output_argument_inside_expression_is_a_write_not_a_read() -> None:
    bp = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        localvariables=[
            Variable(name="Text", datatype=ScalarDatatype.STRING),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
            Variable(name="Value", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[
                        Assignment(
                            target=VarRef(name="Value"),
                            value=BinOp(
                                left=1,
                                op="+",
                                right=FuncCall(
                                    name="StringToInteger",
                                    args=(VarRef(name="Text"), VarRef(name="Status")),
                                ),
                            ),
                        )
                    ],
                )
            ],
            sequences=[],
        ),
    )

    facts = collect_statement_facts(bp)

    assignment = next(fact for fact in facts if any(write.key[-1] == identifier_key("value") for write in fact.writes))
    read_names = {read.key[-1] for read in assignment.reads}
    write_names = {write.key[-1] for write in assignment.writes}

    assert identifier_key("status") in write_names
    assert identifier_key("status") not in read_names
    assert identifier_key("text") in read_names


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def test_equation_statement_facts_carry_the_equation_block_kind() -> None:
    bp = BasePicture(
        header=_header("Root"),
        localvariables=[
            Variable(name="Source", datatype=ScalarDatatype.INTEGER),
            Variable(name="Output", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[
                        Assignment(target=VarRef(name="Output"), value=VarRef(name="Source")),
                        Assignment(target=VarRef(name="Source"), value=3),
                    ],
                )
            ],
            sequences=[],
        ),
    )

    facts = collect_statement_facts(bp)

    assert [fact.block_kind for fact in facts] == [BlockKind.EQUATION, BlockKind.EQUATION]
    assert [fact.site for fact in facts] == ["equation block 'Main'", "equation block 'Main'"]


def test_sequence_statement_facts_carry_step_and_transition_kinds() -> None:
    bp = BasePicture(
        header=_header("Root"),
        localvariables=[
            Variable(name="Source", datatype=ScalarDatatype.INTEGER),
            Variable(name="Output", datatype=ScalarDatatype.INTEGER),
            Variable(name="Gate", datatype=ScalarDatatype.BOOLEAN),
        ],
        modulecode=ModuleCode(
            equationblocks=[],
            sequences=[
                Sequence(
                    name="SeqMain",
                    type="sequence",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[
                        SFCStep(
                            kind="step",
                            name="S1",
                            code=SFCCodeBlocks(
                                active=[Assignment(target=VarRef(name="Output"), value=VarRef(name="Source"))]
                            ),
                        ),
                        SFCTransition(name="Gate", condition=VarRef(name="Gate")),
                    ],
                )
            ],
        ),
    )

    facts = collect_statement_facts(bp)

    assert [fact.block_kind for fact in facts] == [BlockKind.STEP, BlockKind.TRANSITION]
    assert facts[0].site == "sequence 'SeqMain' step 'S1' ACTIVE"
    assert facts[1].site == "sequence 'SeqMain' transition 'Gate' condition"


def test_recursive_moduletype_invocation_is_walked_once() -> None:
    recursive = ModuleTypeDef(
        name="Recursive",
        moduleparameters=[],
        localvariables=[],
        submodules=[
            ModuleTypeInstance(
                header=_header("Inner"),
                moduletype_name="Recursive",
                parametermappings=[],
            )
        ],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
        origin_lib="RootLib",
    )
    bp = BasePicture(
        header=_header("Root"),
        moduletype_defs=[recursive],
        modulecode=None,
        origin_file="Root.s",
        origin_lib="RootLib",
    )

    assert collect_statement_facts(bp) == []


def test_if_without_a_condition_still_collects_its_branch_facts() -> None:
    bp = BasePicture(
        header=_header("Root"),
        localvariables=[
            Variable(name="Source", datatype=ScalarDatatype.INTEGER),
            Variable(name="Output", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[  # pyright: ignore[reportArgumentType]
                        IfStmt(
                            branches=(
                                (None, (Assignment(target=VarRef(name="Output"), value=VarRef(name="Source")),)),  # pyright: ignore[reportArgumentType]
                            ),
                            else_block=None,
                        )
                    ],
                )
            ],
            sequences=[],
        ),
    )

    facts = collect_statement_facts(bp)

    assert [write.base_display_name for fact in facts for write in fact.writes] == ["Output"]


def test_declaring_context_lookup_falls_back_to_the_querying_scope() -> None:
    bp = BasePicture(header=_header("Root"))
    collector = DependencyUsageFactCollector(bp)
    parent = collector._build_scope_context(
        [],
        moduleparameters=None,
        param_mappings={},
        module_path=["Root"],
        current_library=None,
        parent_context=None,
    )
    child = collector._build_scope_context(
        [],
        moduleparameters=None,
        param_mappings={},
        module_path=["Root", "Child"],
        current_library=None,
        parent_context=parent,
    )

    assert collector._find_declaring_context(child, ["Root"]) is parent
    assert collector._find_declaring_context(child, ["Elsewhere"]) is child

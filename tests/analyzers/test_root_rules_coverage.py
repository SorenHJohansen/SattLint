"""Behavior tests for root rule analyzers and their shared helpers.

Each test pins one concrete finding, message, or helper result: alarm boolean
write collection, module-type usage graph edges, comment span attribution,
cyclomatic node counting, and library-contract parameter values.
"""

# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    CodeComment,
    CodeItem,
    Equation,
    FrameModule,
    FuncCall,
    FuncCallStmt,
    IntLiteral,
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
    SourceSpan,
    Variable,
)
from sattline_parser.models.expressions import (
    BinOp,
    BoolOp,
    Compare,
    IfStmt,
    NotOp,
    SLExpression,
    TernaryOp,
    UnaryOp,
    VarRef,
)

from sattlint.analyzers._alarm_path_traversal import (
    AlarmBooleanWriteSummary,
    as_bool_literal,
    collect_alarm_boolean_writes,
    collect_boolean_literal_writes,
    collect_boolean_writes,
    iter_modulecode_statements,
    iter_sequence_node_statements,
    iter_sequence_statements,
    looks_like_alarm_reference,
    record_boolean_write,
)
from sattlint.analyzers.comment_code import _comment_module_paths, _comment_structure_index
from sattlint.analyzers.cyclomatic_complexity import analyze_cyclomatic_complexity
from sattlint.analyzers.framework import AnalysisContext, Issue
from sattlint.analyzers.library_contracts import LibraryContractsReport
from sattlint.analyzers.library_contracts import _mappings as mappings_module
from sattlint.analyzers.library_contracts._identity import LibraryContractIdentityChecker
from sattlint.analyzers.library_contracts._mappings import ContractResolver
from sattlint.analyzers.moduletype_usage import analyze_moduletype_usage
from sattlint.models.load_diagnostics import LoadDiagnostics
from sattlint.parser_api import ContractMapping, MappingSourceKind
from sattlint.utils.casefolding import identifier_key
from tests.helpers.parser_project_graph import project_graph_from_pictures


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _assign(name: str, value: SLExpression) -> Assignment:
    return Assignment(target=_varref(name), value=value)


def _set_boolean(name: str, value: bool) -> FuncCallStmt:
    return FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref(name), value)))


def _equation(name: str, code: list[CodeItem]) -> Equation:
    return Equation(
        name=name,
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=code,
    )


def _sequence(name: str, code: list[SFCBodyItem]) -> Sequence:
    return Sequence(
        name=name,
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=code,
    )


def _boolean_env(*names: str) -> dict[str, Variable]:
    return {identifier_key(name): Variable(name=name, datatype=ScalarDatatype.BOOLEAN) for name in names}


# ---------------------------------------------------------------------------
# Alarm boolean write collection
# ---------------------------------------------------------------------------


def _nested_alarm_modulecode() -> ModuleCode:
    return ModuleCode(
        equationblocks=[_equation("MainEq", [_set_boolean("AlarmFlag", True)])],
        sequences=[
            _sequence(
                "MainSeq",
                [
                    SFCStep(kind="step", name="Init", code=SFCCodeBlocks(enter=[_set_boolean("AlarmFlag", False)])),
                    SFCAlternative(
                        branches=[
                            [
                                SFCStep(
                                    kind="step",
                                    name="Alt",
                                    code=SFCCodeBlocks(active=[_set_boolean("AlarmFlag", True)]),
                                )
                            ]
                        ]
                    ),
                    SFCParallel(
                        branches=[
                            [
                                SFCSubsequence(
                                    name="Sub",
                                    body=[
                                        SFCStep(
                                            kind="step",
                                            name="SubStep",
                                            code=SFCCodeBlocks(exit=[_set_boolean("AlarmFlag", False)]),
                                        )
                                    ],
                                )
                            ]
                        ]
                    ),
                    SFCTransitionSub(
                        name="TransSub",
                        body=[
                            SFCStep(
                                kind="step",
                                name="TransSubStep",
                                code=SFCCodeBlocks(active=[_set_boolean("AlarmFlag", True)]),
                            )
                        ],
                    ),
                    SFCTransition(name="Gate", condition=_varref("AlarmFlag")),
                ],
            )
        ],
    )


def test_collect_alarm_boolean_writes_walks_every_nested_sequence_node() -> None:
    writes = collect_alarm_boolean_writes(_nested_alarm_modulecode(), _boolean_env("AlarmFlag"))

    assert set(writes) == {identifier_key("AlarmFlag")}
    assert writes[identifier_key("AlarmFlag")].display == "AlarmFlag"
    assert writes[identifier_key("AlarmFlag")].values == {True, False}


def test_collect_alarm_boolean_writes_returns_nothing_for_empty_module_code() -> None:
    assert collect_alarm_boolean_writes(ModuleCode(), {}) == {}


def test_iter_modulecode_statements_keeps_equations_before_sequence_statements() -> None:
    statements = iter_modulecode_statements(_nested_alarm_modulecode())

    assert len(statements) == 5
    assert isinstance(statements[0], FuncCallStmt)


def test_iter_sequence_statements_flattens_step_code_blocks() -> None:
    step = SFCStep(
        kind="step",
        name="Only",
        code=SFCCodeBlocks(
            enter=[_set_boolean("AlarmFlag", True)],
            active=[_set_boolean("AlarmFlag", True)],
            exit=[_set_boolean("AlarmFlag", False)],
        ),
    )

    assert len(iter_sequence_statements(_sequence("Seq", [step]))) == 3
    assert iter_sequence_node_statements(SFCTransition(name="Gate", condition=None)) == []


def test_collect_boolean_literal_writes_skips_absent_module_code() -> None:
    assert collect_boolean_literal_writes(None, {}) == {}


def test_collect_boolean_literal_writes_walks_present_module_code() -> None:
    writes = collect_boolean_literal_writes(_nested_alarm_modulecode(), _boolean_env("AlarmFlag"))

    assert writes[identifier_key("AlarmFlag")].values == {True, False}


def test_collect_boolean_writes_records_assignment_targets_and_values() -> None:
    writes: dict[str, AlarmBooleanWriteSummary] = {}

    collect_boolean_writes(_assign("AlarmFlag", True), _boolean_env("AlarmFlag"), writes)

    assert writes[identifier_key("AlarmFlag")].values == {True}


def test_collect_boolean_writes_ignores_a_none_node() -> None:
    writes: dict[str, AlarmBooleanWriteSummary] = {}

    collect_boolean_writes(None, {}, writes)

    assert writes == {}


def test_collect_boolean_writes_walks_if_branches_and_else_block() -> None:
    writes: dict[str, AlarmBooleanWriteSummary] = {}

    collect_boolean_writes(
        IfStmt(
            branches=((_varref("Gate"), (_set_boolean("AlarmFlag", True),)),),
            else_block=(_set_boolean("AlarmFlag", False),),
        ),
        _boolean_env("AlarmFlag"),
        writes,
    )

    assert writes[identifier_key("AlarmFlag")].values == {True, False}


def test_record_boolean_write_ignores_a_blank_target() -> None:
    writes: dict[str, AlarmBooleanWriteSummary] = {}

    record_boolean_write(_varref(""), True, _boolean_env("AlarmFlag"), writes)

    assert writes == {}


def test_record_boolean_write_requires_an_alarm_named_boolean() -> None:
    writes: dict[str, AlarmBooleanWriteSummary] = {}

    record_boolean_write(_varref("Counter"), True, _boolean_env("AlarmFlag"), writes)
    record_boolean_write(_varref("AlarmFlag"), True, {}, writes)
    record_boolean_write(
        _varref("CounterAlarm"),
        True,
        {identifier_key("CounterAlarm"): Variable(name="CounterAlarm", datatype=ScalarDatatype.INTEGER)},
        writes,
    )

    assert writes == {}


def test_record_boolean_write_ignores_a_non_boolean_expression() -> None:
    writes: dict[str, AlarmBooleanWriteSummary] = {}

    record_boolean_write(_varref("AlarmFlag"), 1, _boolean_env("AlarmFlag"), writes)

    assert writes == {}


def test_record_boolean_write_records_only_literal_booleans() -> None:
    writes: dict[str, AlarmBooleanWriteSummary] = {}

    record_boolean_write(_varref("AlarmFlag"), True, _boolean_env("AlarmFlag"), writes)
    record_boolean_write(_varref("AnyFlag"), False, _boolean_env("AlarmFlag"), writes)
    record_boolean_write(_varref("AnyFlag"), False, _boolean_env("AlarmFlag"), writes, alarm_only=False)

    assert set(writes) == {identifier_key("AlarmFlag"), identifier_key("AnyFlag")}
    assert writes[identifier_key("AnyFlag")].values == {False}


def test_set_boolean_value_without_a_value_argument_is_not_a_write() -> None:
    writes: dict[str, AlarmBooleanWriteSummary] = {}

    collect_boolean_writes(
        FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("AlarmFlag"),))),
        _boolean_env("AlarmFlag"),
        writes,
    )

    assert writes == {}


def test_looks_like_alarm_reference_requires_a_declared_boolean_alarm_name() -> None:
    assert looks_like_alarm_reference("AlarmFlag", _boolean_env("AlarmFlag")) is True
    assert looks_like_alarm_reference("AlarmFlag", {}) is False
    assert (
        looks_like_alarm_reference(
            "CounterAlarm",
            {identifier_key("CounterAlarm"): Variable(name="CounterAlarm", datatype=ScalarDatatype.INTEGER)},
        )
        is False
    )


def test_as_bool_literal_accepts_only_real_booleans() -> None:
    assert as_bool_literal(True) is True
    assert as_bool_literal(1) is None


# ---------------------------------------------------------------------------
# Module-type usage: graph edges and declaring-unit labels
# ---------------------------------------------------------------------------


def _usage_definition(
    *, origin_file: str | None = "EquipmentLib.s", origin_lib: str | None = "EquipmentLib"
) -> ModuleTypeDef:
    return ModuleTypeDef(
        name="Equipment",
        datecode=1,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def _usage_instance(name: str) -> ModuleTypeInstance:
    return ModuleTypeInstance(header=_hdr(name), moduletype_name="Equipment", parametermappings=[])


def _usage_picture(
    *,
    definitions: list[ModuleTypeDef] | None = None,
    instances: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
) -> BasePicture:
    return BasePicture(
        header=_hdr("EquipmentLib"),
        moduletype_defs=[_usage_definition()] if definitions is None else definitions,
        submodules=[_usage_instance("LibraryInstance")] if instances is None else instances,
        origin_file="EquipmentLib.s",
        origin_lib="EquipmentLib",
    )


def test_module_type_usage_closes_the_downstream_source_graph_with_cycles() -> None:
    library = _usage_picture()
    graph = project_graph_from_pictures(
        {"EquipmentLib": library},
        dependencies={"EquipmentLib": ("EquipmentLib", "StageOne", "StageTwo"), "StageOne": ("StageTwo",)},
        source_paths={"EquipmentLib": Path("EquipmentLib.s")},
        libraries={"EquipmentLib": "EquipmentLib"},
        diagnostics=LoadDiagnostics(
            unavailable_libraries={"STAGETWO"},
            missing=["A downstream source is unavailable"],
        ),
    )
    library = graph.program_for("EquipmentLib")
    assert library is not None

    report = analyze_moduletype_usage(library, AnalysisContext(library, graph, target_is_library=True))

    assert len(report.issues) == 1
    assert report.issues[0].message == (
        "Module type 'Equipment' is invoked only in its declaring unit 'EquipmentLib.s', "
        "which has no consumer in the scanned workspace."
    )


def test_module_type_usage_tolerates_a_root_origin_without_a_source_file() -> None:
    library = _usage_picture()
    graph = project_graph_from_pictures(
        {"EquipmentLib": library},
        source_paths={"EquipmentLib": None},
        libraries={"EquipmentLib": "EquipmentLib"},
    )
    library = graph.program_for("EquipmentLib")
    assert library is not None

    report = analyze_moduletype_usage(library, AnalysisContext(library, graph, target_is_library=True))

    assert len(report.issues) == 1
    assert report.issues[0].message == (
        "Module type 'Equipment' is invoked only in its declaring unit 'EquipmentLib.s', "
        "which has no consumer in the scanned workspace."
    )


def test_module_type_usage_labels_a_definition_without_a_source_file_by_its_library() -> None:
    library = _usage_picture(
        definitions=[_usage_definition(origin_file=None, origin_lib="EquipmentLib")],
        instances=[],
    )

    report = analyze_moduletype_usage(library, analyzed_target_is_library=True)

    assert len(report.issues) == 1
    assert report.issues[0].message == (
        "Module type 'Equipment' has no invocations and its declaring unit "
        "'library EquipmentLib' has no consumer in the scanned workspace."
    )
    assert report.issues[0].data is not None
    assert report.issues[0].data["origin_file"] is None


def test_module_type_usage_labels_a_definition_without_any_declaring_unit() -> None:
    library = _usage_picture(
        definitions=[_usage_definition(origin_file=None, origin_lib=None)],
        instances=[],
    )

    report = analyze_moduletype_usage(library, analyzed_target_is_library=True)

    assert len(report.issues) == 1
    assert report.issues[0].message == (
        "Module type 'Equipment' has no invocations and its declaring unit "
        "'an unknown declaring unit' has no consumer in the scanned workspace."
    )
    assert report.issues[0].module_path == ["EquipmentLib", "TypeDef:Equipment"]


# ---------------------------------------------------------------------------
# Comment attribution: spanless nodes fall back to the AST's known spans
# ---------------------------------------------------------------------------


def _comment(text: str, *, line: int | None) -> CodeComment:
    span = None if line is None else SourceSpan(start=line * 10, end=line * 10 + 5, line=line, column=1)
    return CodeComment(text=text, span=span)


def test_comment_module_paths_skip_comments_without_a_span() -> None:
    base_picture = BasePicture(
        header=_hdr("Program"),
        origin_file="Program.s",
        modulecode=ModuleCode(
            equationblocks=[
                _equation("Main", [_comment("(* Work = 1; *)", line=None), _comment("(* Brace = 2; *)", line=7)])
            ]
        ),
    )

    paths = _comment_module_paths(base_picture)

    assert paths == {(identifier_key("Program.s"), 7): ("Program",)}


def test_comment_structure_index_skips_spanless_sections_but_keeps_their_children() -> None:
    spanless_item = Assignment(target=_varref("Held"), value=IntLiteral(1))
    step = SFCStep(
        kind="step",
        name="Running",
        code=SFCCodeBlocks(active=[spanless_item]),
        span=SourceSpan(start=40, end=50, line=4, column=1),
    )
    spanless_sequence = Sequence(
        name="MainSequence",
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[step],
    )
    base_picture = BasePicture(
        header=_hdr("Program"),
        origin_file="Program.s",
        modulecode=ModuleCode(
            equationblocks=[_equation("Spanless", [])],
            sequences=[spanless_sequence],
        ),
    )

    index = _comment_structure_index(base_picture)

    structure = index.for_comment(42, 44)
    assert structure is not None
    assert structure.step_name == "Running"
    assert structure.sequence_name is None
    assert structure.equation_name is None


# ---------------------------------------------------------------------------
# Cyclomatic complexity: every node shape contributes its own decision count
# ---------------------------------------------------------------------------


def _if_statement(condition: str, index: int) -> IfStmt:
    return IfStmt(
        branches=((_varref(condition), (Assignment(target=_varref("Output"), value=IntLiteral(index)),)),),
        else_block=None,
    )


def _counted_expression_code() -> list[CodeItem]:
    # The synthetic statement list deliberately includes non-statement nodes so
    # the complexity counter's defensive handling is exercised.
    return cast(
        "list[CodeItem]",
        [
            None,
            _assign(
                "Ternary",
                TernaryOp(
                    branches=((_varref("C1"), IntLiteral(1)), (_varref("C2"), IntLiteral(2))),
                    else_expr=IntLiteral(3),
                ),
            ),
            _assign("Boolean", BoolOp(op="AND", operands=(_varref("C3"), _varref("C4"), _varref("C5")))),
            _assign("Negated", NotOp(operand=_varref("C6"))),
            _assign("Signed", UnaryOp(op="-", operand=IntLiteral(4))),
            _assign(
                "Compared",
                Compare(left=_varref("C7"), op="<", right=BinOp(left=_varref("C8"), op="+", right=IntLiteral(1))),
            ),
            (None, _varref("C9")),
            FuncCallStmt(call=FuncCall(name="Register", args=(_varref("C10"), IntLiteral(5)))),
        ],
    )


def test_cyclomatic_complexity_counts_every_expression_node_shape() -> None:
    bp = BasePicture(
        header=_hdr("Program"),
        modulecode=ModuleCode(equationblocks=[_equation("MixedEq", _counted_expression_code())]),
    )

    report = analyze_cyclomatic_complexity(bp, equation_block_threshold=0)

    issues = [issue for issue in report.issues if issue.kind == "equation.cyclomatic_complexity"]
    assert len(issues) == 1
    assert issues[0].data == {
        "scope": "equation-block",
        "equation": "MixedEq",
        "complexity": 5,
        "threshold": 0,
        "site": "EQ:MixedEq",
        "context": "complexity 5 > 0",
    }


def test_cyclomatic_complexity_surfaces_nested_step_findings_inside_fork_nodes() -> None:
    busy_step = SFCStep(
        kind="step",
        name="Busy",
        code=SFCCodeBlocks(active=[_if_statement(f"C{index}", index) for index in range(11)]),
    )
    quiet_step = SFCStep(kind="step", name="Quiet", code=SFCCodeBlocks())
    bp = BasePicture(
        header=_hdr("Program"),
        modulecode=ModuleCode(
            sequences=[
                _sequence(
                    "MainSeq",
                    [
                        SFCAlternative(branches=[[busy_step]]),
                        SFCParallel(
                            branches=[
                                [
                                    SFCSubsequence(
                                        name="Sub",
                                        body=[SFCTransitionSub(name="TransSub", body=[quiet_step])],
                                    )
                                ]
                            ]
                        ),
                    ],
                )
            ]
        ),
    )

    report = analyze_cyclomatic_complexity(bp, step_threshold=5)

    issues = [issue for issue in report.issues if issue.kind == "step.cyclomatic_complexity"]
    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["step"] == "Busy"
    assert issues[0].data["complexity"] == 12


def test_cyclomatic_complexity_skips_moduletypes_from_another_source_file() -> None:
    foreign = ModuleTypeDef(
        name="Foreign",
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        origin_file="Foreign.s",
        origin_lib="ForeignLib",
        modulecode=ModuleCode(
            equationblocks=[_equation("Busy", [_if_statement(f"C{index}", index) for index in range(20)])]
        ),
    )
    bp = BasePicture(
        header=_hdr("Program"),
        origin_file="Program.s",
        moduletype_defs=[foreign],
        modulecode=ModuleCode(),
    )

    report = analyze_cyclomatic_complexity(bp)

    assert report.issues == []


# ---------------------------------------------------------------------------
# Library contracts: parameter resolution edges
# ---------------------------------------------------------------------------


def _contract_moduletype(*, parameters: list[Variable]) -> ModuleTypeDef:
    return ModuleTypeDef(
        name="DispHeader",
        moduleparameters=parameters,
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )


def _contract_instance(name: str, mappings: list[ParameterMapping]) -> ModuleTypeInstance:
    return ModuleTypeInstance(header=_hdr(name), moduletype_name="DispHeader", parametermappings=mappings)


def _value_mapping(target: str, value: str | None) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source_type=MappingSource.VALUE,
        is_duration=False,
        is_source_global=False,
        source_literal=value,
    )


def _reference_mapping(target: str, source: str | None, *, is_global: bool = False) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=is_global,
        source=None if source is None else _varref(source),
        source_literal=None,
    )


def _contract_resolver(
    moduletype: ModuleTypeDef,
    instance: ModuleTypeInstance,
) -> ContractResolver:
    picture = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        moduletype_defs=[moduletype],
        submodules=[instance],
    )
    graph = project_graph_from_pictures({"Root": picture})
    return ContractResolver(picture, graph=graph)


def test_contract_resolver_returns_none_for_an_unresolvable_moduletype() -> None:
    picture = BasePicture(header=_hdr("Root"))
    resolver = ContractResolver(picture)

    assert resolver.resolve_moduletype(_contract_instance("Slot", []), None) is None


def test_contract_parameter_value_uses_a_parser_default() -> None:
    moduletype = _contract_moduletype(
        parameters=[Variable(name="Usage", datatype=ScalarDatatype.IDENTSTRING, init_value="  Auto  ")]
    )
    instance = _contract_instance("Header1", [])
    resolver = _contract_resolver(moduletype, instance)
    value = resolver.parameter_value(instance, moduletype, "Usage", module_path=["Root", "Header1"])

    assert (value.kind, value.value, value.display) == ("default", "auto", "'  Auto  '")
    assert value.is_literal is False


def test_contract_parameter_value_normalizes_a_numeric_default() -> None:
    moduletype = _contract_moduletype(
        parameters=[Variable(name="Severity", datatype=ScalarDatatype.INTEGER, init_value=7)]
    )
    instance = _contract_instance("Header1", [])
    # The parser contract reports the typed initializer, normalized for comparison.
    resolver = _contract_resolver(moduletype, instance)

    value = resolver.parameter_value(instance, moduletype, "Severity", module_path=["Root", "Header1"])

    assert (value.kind, value.value, value.display) == ("default", "7", "7")


def test_contract_parameter_value_ignores_mappings_for_other_parameters() -> None:
    moduletype = _contract_moduletype(
        parameters=[Variable(name="Usage", datatype=ScalarDatatype.IDENTSTRING, init_value="Control")]
    )
    instance = _contract_instance(
        "Header1",
        [
            _reference_mapping("", "Ignored"),
            _value_mapping("Other", "Elsewhere"),
            _value_mapping("Usage", "Master"),
        ],
    )
    resolver = _contract_resolver(moduletype, instance)

    value = resolver.parameter_value(instance, moduletype, "Usage", module_path=["Root", "Header1"])

    assert (value.kind, value.value, value.display) == ("literal", "master", "Master")


def test_contract_mapping_value_reports_an_empty_literal_mapping() -> None:
    mapping = cast(
        ContractMapping,
        SimpleNamespace(
            source_kind=MappingSourceKind.LITERAL,
            literal_value=None,
            source_literal=None,
            source_path=(),
            source_text=None,
        ),
    )

    value = mappings_module._contract_mapping_value(mapping)

    assert (value.kind, value.value, value.display) == ("unknown", None, "empty literal mapping")


def test_contract_mapping_value_uses_literal_and_reference_fallbacks() -> None:
    def mapping(
        *,
        source_kind: MappingSourceKind,
        literal_value: object | None = None,
        source_literal: object | None = None,
        source_path: tuple[str, ...] = (),
        source_text: str | None = None,
    ) -> ContractMapping:
        return cast(
            ContractMapping,
            SimpleNamespace(
                source_kind=source_kind,
                literal_value=literal_value,
                source_literal=source_literal,
                source_path=source_path,
                source_text=source_text,
            ),
        )

    literal = mappings_module._contract_mapping_value(
        mapping(source_kind=MappingSourceKind.LITERAL, source_literal="Master")
    )
    assert (literal.kind, literal.value, literal.display) == ("literal", "master", "Master")

    reference = mappings_module._contract_mapping_value(
        mapping(source_kind=MappingSourceKind.VARIABLE, source_text="ConfiguredUsage")
    )
    assert (reference.kind, reference.value, reference.display) == (
        "reference",
        identifier_key("ConfiguredUsage"),
        "ConfiguredUsage",
    )

    global_reference = mappings_module._contract_mapping_value(
        mapping(source_kind=MappingSourceKind.GLOBAL, source_text="GlobalUsage")
    )
    assert (global_reference.kind, global_reference.value, global_reference.display) == (
        "reference",
        identifier_key("GlobalUsage"),
        "GLOBAL GlobalUsage",
    )


def test_contract_parameter_value_rejects_an_unresolved_typedef_path() -> None:
    moduletype = _contract_moduletype(parameters=[Variable(name="Usage", datatype=ScalarDatatype.IDENTSTRING)])
    container = ModuleTypeDef(
        name="Container",
        moduleparameters=[],
        localvariables=[],
        submodules=[_contract_instance("Header1", [_value_mapping("Usage", "Master")])],
        moduledef=None,
        modulecode=None,
        origin_file="Root.s",
    )
    picture = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        moduletype_defs=[moduletype, container],
    )
    instance = _contract_instance("Header1", [_value_mapping("Usage", "Master")])
    resolver = ContractResolver(picture)

    value = resolver.parameter_value(
        instance,
        moduletype,
        "Usage",
        module_path=["Root", "TypeDef:Container", "Header1"],
    )

    assert (value.kind, value.value, value.display) == ("unknown", None, "Usage is not configured")


def test_contract_parameter_value_reports_an_unmapped_variable_reference() -> None:
    moduletype = _contract_moduletype(parameters=[Variable(name="Usage", datatype=ScalarDatatype.IDENTSTRING)])
    instance = _contract_instance("Header1", [_reference_mapping("Usage", None)])
    resolver = _contract_resolver(moduletype, instance)

    value = resolver.parameter_value(instance, moduletype, "Usage", module_path=["Root", "Header1"])

    assert (value.kind, value.value, value.display) == ("unknown", None, "unmapped variable reference")


def test_contract_parameter_value_reports_an_unconfigured_unknown_parameter() -> None:
    moduletype = _contract_moduletype(
        parameters=[
            Variable(name="Other", datatype=ScalarDatatype.IDENTSTRING),
            Variable(name="Usage", datatype=ScalarDatatype.IDENTSTRING),
        ]
    )
    instance = _contract_instance("Header1", [])
    resolver = _contract_resolver(moduletype, instance)

    value = resolver.parameter_value(instance, moduletype, "Missing", module_path=["Root", "Header1"])

    assert (value.kind, value.value, value.display) == ("unknown", None, "Missing is not configured")


def test_contract_parameter_value_keeps_a_global_reference_display() -> None:
    moduletype = _contract_moduletype(parameters=[Variable(name="Usage", datatype=ScalarDatatype.IDENTSTRING)])
    instance = _contract_instance("Header1", [_reference_mapping("Usage", " ConfiguredUsage ", is_global=True)])
    resolver = _contract_resolver(moduletype, instance)

    value = resolver.parameter_value(instance, moduletype, "Usage", module_path=["Root", "Header1"])

    assert (value.kind, value.value, value.display) == (
        "reference",
        identifier_key("ConfiguredUsage"),
        "GLOBAL  ConfiguredUsage ",
    )


def test_contract_parameter_value_keeps_a_mapped_variable_reference_display() -> None:
    moduletype = _contract_moduletype(parameters=[Variable(name="Usage", datatype=ScalarDatatype.IDENTSTRING)])
    instance = _contract_instance("Header1", [_reference_mapping("Usage", "ConfiguredUsage")])
    resolver = _contract_resolver(moduletype, instance)

    value = resolver.parameter_value(instance, moduletype, "Usage", module_path=["Root", "Header1"])

    assert (value.kind, value.value, value.display) == (
        "reference",
        identifier_key("ConfiguredUsage"),
        "ConfiguredUsage",
    )


def test_contract_parameter_value_rejects_missing_or_unset_formals() -> None:
    moduletype = _contract_moduletype(parameters=[Variable(name="Usage", datatype=ScalarDatatype.IDENTSTRING)])
    instance = _contract_instance("Header1", [])
    resolver = _contract_resolver(moduletype, instance)

    missing = resolver.parameter_value(instance, moduletype, "Missing", module_path=["Root", "Header1"])
    assert (missing.kind, missing.value, missing.display) == ("unknown", None, "Missing is not configured")

    unset = resolver.parameter_value(instance, moduletype, "Usage", module_path=["Root", "Header1"])
    assert (unset.kind, unset.value, unset.display) == ("unknown", None, "Usage is not configured")


def test_contract_parameter_value_rejects_an_unresolved_contract() -> None:
    moduletype = _contract_moduletype(parameters=[Variable(name="Usage", datatype=ScalarDatatype.IDENTSTRING)])
    instance = _contract_instance("Header1", [_value_mapping("Usage", "Master")])
    resolver = ContractResolver(BasePicture(header=_hdr("Root"), origin_file="Root.s"))

    value = resolver.parameter_value(instance, moduletype, "Usage", module_path=["Root", "Header1"])

    assert (value.kind, value.value, value.display) == ("unknown", None, "Usage is not configured")


def test_contract_mapping_value_reports_empty_contract_mapping_values() -> None:
    def mapping(
        *,
        source_kind: MappingSourceKind,
        source_path: tuple[str, ...] = (),
        source_text: str | None = None,
    ) -> ContractMapping:
        return cast(
            ContractMapping,
            SimpleNamespace(
                source_kind=source_kind,
                literal_value=None,
                source_literal=None,
                source_path=source_path,
                source_text=source_text,
            ),
        )

    literal = mappings_module._contract_mapping_value(mapping(source_kind=MappingSourceKind.LITERAL))
    assert (literal.kind, literal.value, literal.display) == ("unknown", None, "empty literal mapping")

    reference = mappings_module._contract_mapping_value(mapping(source_kind=MappingSourceKind.VARIABLE))
    assert (reference.kind, reference.value, reference.display) == (
        "unknown",
        None,
        "unmapped variable reference",
    )


def test_identity_checker_exposes_its_collected_issues_and_skips_unknown_types() -> None:
    picture = BasePicture(
        header=_hdr("Root"),
        submodules=[_contract_instance("Slot3", [])],
    )
    checker = LibraryContractIdentityChecker(picture, ContractResolver(picture))

    assert checker.issues == []
    assert checker.run() == []
    assert checker.issues == []


def test_library_contracts_summary_skips_kinds_with_no_issues() -> None:
    report = LibraryContractsReport(
        basepicture_name="Root",
        issues=[Issue(kind="library.io_name_mismatch", message="mismatch", module_path=["Root"])],
    )

    summary = report.summary()

    assert "  - library.io_name_mismatch: 1" in summary
    assert "library.usage_value_invalid" not in summary

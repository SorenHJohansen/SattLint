"""Behaviour of the string usage checks, literal flow, and their shared model.

The checks read a synthetic module tree: declarations, literal writes, generic
copies, and record-typed fields. Assertions are on the findings and on the
literal-flow state (observed lengths and tainted slots).
"""

from __future__ import annotations

from dataclasses import replace

from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    CodeItem,
    DataType,
    Equation,
    FrameModule,
    IfStmt,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import FuncCall, FuncCallStmt, SLExpression, VarRef

from sattlint.analyzers._string_models import StringSlotKey
from sattlint.analyzers.framework import AnalysisContext, AnalysisSharedArtifacts, SimpleReport
from sattlint.analyzers.string_contexts import (
    AnalysisOriginScope,
    StringModuleContext,
    resolve_string_slot,
    resolve_string_target,
)
from sattlint.analyzers.string_inference import ExactStringInferenceEngine
from sattlint.analyzers.string_usage import (
    analyze_literal_flow,
    analyze_string_capacity,
    analyze_string_style,
    run_string_capacity,
    run_string_style,
)
from sattlint.analyzers.string_usage._checks import collect_declarations, datatype_label
from sattlint.analyzers.string_usage._literal_flow import LiteralFlowResult
from sattlint.analyzers.string_usage._model import SlotTypes
from sattlint.config.string_capacities import STANDARD_STRING_CAPACITIES
from sattlint.parser_api import RecordGraph
from sattlint.resolution import ContextBuilder


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _call(name: str, *args: SLExpression) -> FuncCallStmt:
    return FuncCallStmt(call=FuncCall(name=name, args=tuple(args)))


def _equation(code: list[CodeItem]) -> Equation:
    return Equation(name="Main", position=(0.0, 0.0), size=(1.0, 1.0), code=code)


def _base_picture(
    *,
    variables: list[Variable] | None = None,
    code: list[CodeItem] | None = None,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
    moduletype_defs: list[ModuleTypeDef] | None = None,
    datatype_defs: list[DataType] | None = None,
) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        name="Root",
        localvariables=variables or [],
        submodules=submodules or [],
        moduletype_defs=moduletype_defs or [],
        datatype_defs=datatype_defs or [],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(equationblocks=[_equation(code)]) if code is not None else None,
    )


def _child(
    *,
    parameters: list[Variable] | None = None,
    variables: list[Variable] | None = None,
    code: list[CodeItem] | None = None,
    mappings: list[ParameterMapping] | None = None,
) -> SingleModule:
    return SingleModule(
        header=_hdr("Child"),
        moduleparameters=parameters or [],
        localvariables=variables or [],
        parametermappings=mappings or [],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[_equation(code)]) if code is not None else None,
        moduledef=ModuleDef(),
    )


def _variable_mapping(target: str, source: str) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source=_varref(source),
        source_type=MappingSource.VARIABLE,
        is_source_global=False,
        is_duration=False,
        source_literal=None,
    )


def _literal_mapping(target: str, value: str | int) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source=None,
        source_type=MappingSource.VALUE,
        is_source_global=False,
        is_duration=False,
        source_literal=value,
    )


def _global_mapping(target: str, source: str) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source=_varref(source),
        source_type=MappingSource.VARIABLE,
        is_source_global=True,
        is_duration=False,
        source_literal=None,
    )


def _kinds(report: SimpleReport) -> list[str]:
    return [issue.kind for issue in report.issues]


def _flow(base_picture: BasePicture) -> LiteralFlowResult:
    engine = ExactStringInferenceEngine(base_picture, capacities=STANDARD_STRING_CAPACITIES)
    types = SlotTypes(
        capacities=STANDARD_STRING_CAPACITIES,
        record_graph=RecordGraph.from_basepicture(base_picture),
    )
    return analyze_literal_flow(engine.module_contexts(), types=types)


def _slot_key(
    base_picture: BasePicture, variable_name: str, *, module_path: tuple[str, ...] = ("Root",)
) -> StringSlotKey:
    """The flow key for a variable, read from the engine's matched context."""
    engine = ExactStringInferenceEngine(base_picture, capacities=STANDARD_STRING_CAPACITIES)
    for context in engine.module_contexts():
        if context.path != module_path:
            continue
        slot = resolve_string_slot(context.scope, variable_name)
        assert slot is not None
        return slot.key
    raise AssertionError(f"no context at {module_path!r}")


def test_slot_types_exposes_the_record_graph_as_type_graph() -> None:
    graph = RecordGraph.from_datatypes(())
    types = SlotTypes(capacities=STANDARD_STRING_CAPACITIES, record_graph=graph)

    assert types.type_graph is graph


def test_datatype_label_names_scalar_record_and_unknown_datatypes() -> None:
    assert datatype_label(ScalarDatatype.IDENTSTRING) == "identstring"
    assert datatype_label("PayloadType") == "PayloadType"
    assert datatype_label(None) == "unknown"


def test_a_mapped_module_parameter_is_not_a_rightsizing_candidate() -> None:
    wide = Variable(name="Wide", datatype=ScalarDatatype.STRING, init_value="Short")
    child = _child(
        parameters=[Variable(name="Name", datatype=ScalarDatatype.STRING, init_value="Short")],
        mappings=[_variable_mapping("Name", "Wide")],
    )

    report = analyze_string_style(
        _base_picture(variables=[wide], submodules=[child]),
        string_capacities=STANDARD_STRING_CAPACITIES,
    )

    assert _kinds(report) == []


def test_a_declaration_resolving_to_another_module_is_not_collected() -> None:
    root_name = Variable(name="Name", datatype=ScalarDatatype.STRING)
    child = _child(
        parameters=[Variable(name="Name", datatype=ScalarDatatype.STRING)],
        mappings=[_variable_mapping("Name", "Name")],
    )
    base_picture = _base_picture(variables=[root_name], submodules=[child])
    builder = ContextBuilder(base_picture)
    parent_scope = builder.build_for_basepicture()
    child_scope = builder.build_for_single(
        child,
        parent_scope,
        ["Root", "Child"],
        ["Root<BP>", "Child"],
    )
    context = StringModuleContext(
        path=("Root", "Child"),
        scope=child_scope,
        node=child,
        literal_bindings=(),
    )

    declarations = collect_declarations(
        (context,),
        types=SlotTypes(
            capacities=STANDARD_STRING_CAPACITIES,
            record_graph=RecordGraph.from_basepicture(base_picture),
        ),
    )

    assert declarations == {}


def test_a_globally_mapped_module_parameter_is_not_collected_as_a_local() -> None:
    root_variable = Variable(name="RootName", datatype=ScalarDatatype.STRING)
    child = _child(
        parameters=[Variable(name="Name", datatype=ScalarDatatype.STRING)],
        mappings=[_global_mapping("Name", "RootName")],
    )
    base_picture = _base_picture(variables=[root_variable], submodules=[child])
    contexts = ExactStringInferenceEngine(
        base_picture,
        capacities=STANDARD_STRING_CAPACITIES,
    ).module_contexts()
    child_context = next(context for context in contexts if context.path == ("Root", "Child"))

    declarations = collect_declarations(
        (child_context,),
        types=SlotTypes(
            capacities=STANDARD_STRING_CAPACITIES,
            record_graph=RecordGraph.from_basepicture(base_picture),
        ),
    )

    assert declarations == {}


def test_a_dotted_declaration_name_is_not_collected_as_a_local() -> None:
    payload = DataType(
        name="PayloadType",
        description=None,
        datecode=None,
        var_list=[Variable(name="Field", datatype=ScalarDatatype.STRING)],
    )
    field_owner = Variable(name="Name", datatype="PayloadType")
    dotted = Variable(name="Name.Field", datatype=ScalarDatatype.STRING)
    base_picture = _base_picture(
        variables=[field_owner, dotted],
        datatype_defs=[payload],
    )
    scope = ContextBuilder(base_picture).build_for_basepicture()
    context = StringModuleContext(
        path=("Root",),
        scope=scope,
        node=base_picture,
        literal_bindings=(),
    )

    declarations = collect_declarations(
        (context,),
        types=SlotTypes(
            capacities=STANDARD_STRING_CAPACITIES,
            record_graph=RecordGraph.from_basepicture(base_picture),
        ),
    )

    assert declarations == {}


def test_an_assignment_to_a_non_string_target_is_not_a_literal_overflow() -> None:
    bp = _base_picture(
        variables=[Variable(name="Count", datatype=ScalarDatatype.INTEGER)],
        code=[Assignment(target=_varref("Count"), value="x" * 50)],
    )

    report = analyze_string_capacity(bp, string_capacities=STANDARD_STRING_CAPACITIES)

    assert _kinds(report) == []


def test_an_assignment_to_an_undeclared_target_is_not_a_literal_overflow() -> None:
    bp = _base_picture(code=[Assignment(target=_varref("Ghost"), value="x" * 50)])

    report = analyze_string_capacity(bp, string_capacities=STANDARD_STRING_CAPACITIES)

    assert _kinds(report) == []


def test_an_unknown_slot_reference_returns_no_slot() -> None:
    base_picture = _base_picture()
    scope = ContextBuilder(base_picture).build_for_basepicture()

    assert resolve_string_slot(scope, "Missing") is None
    assert resolve_string_target(scope, _varref("Missing")) is None


def test_literal_bindings_seed_only_resolvable_string_targets() -> None:
    child = _child(
        parameters=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING),
            Variable(name="Count", datatype=ScalarDatatype.STRING),
        ],
        mappings=[
            _literal_mapping("Ghost", "abc"),
            _literal_mapping("Count", 5),
            _literal_mapping("Tag", "Hello"),
        ],
    )
    bp = _base_picture(submodules=[child])

    flow = _flow(bp)

    assert flow.observed[_slot_key(bp, "Tag", module_path=("Root", "Child"))] == 5
    assert _slot_key(bp, "Count", module_path=("Root", "Child")) not in flow.observed
    assert all(key.variable_name != "ghost" for key in flow.observed)


def test_a_write_in_an_else_block_is_observed_and_reported() -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Wide", datatype=ScalarDatatype.STRING, init_value="x" * 20),
            Variable(name="Narrow", datatype=ScalarDatatype.IDENTSTRING),
            Variable(name="Cond", datatype=ScalarDatatype.BOOLEAN),
        ],
        code=[
            IfStmt(
                branches=(
                    (
                        _varref("Cond"),
                        (Assignment(target=_varref("Narrow"), value="short"),),
                    ),
                ),
                else_block=(Assignment(target=_varref("Narrow"), value=_varref("Wide")),),
            )
        ],
    )

    flow = _flow(bp)

    assert flow.observed[_slot_key(bp, "Narrow")] == 20
    assert [(fact.operation, fact.target, fact.length) for fact in flow.facts] == [
        ("Assignment", "Narrow", 20),
    ]


def test_an_assignment_from_an_unresolved_reference_taints_the_target() -> None:
    bp = _base_picture(
        variables=[Variable(name="Name", datatype=ScalarDatatype.STRING)],
        code=[Assignment(target=_varref("Name"), value=_varref("Ghost"))],
    )

    flow = _flow(bp)

    assert flow.tainted == frozenset({_slot_key(bp, "Name")})


def test_a_string_call_with_missing_arguments_writes_nothing() -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Source", datatype=ScalarDatatype.STRING, init_value="text"),
            Variable(name="Target", datatype=ScalarDatatype.STRING),
            Variable(name="Left", datatype=ScalarDatatype.STRING, init_value="left"),
            Variable(name="Right", datatype=ScalarDatatype.STRING, init_value="right"),
        ],
        code=[
            _call("CopyString", _varref("Source")),
            _call("ClearString"),
            _call("PutBlanks"),
            _call("InsertString"),
            _call("Concatenate", _varref("Left"), _varref("Right")),
        ],
    )

    flow = _flow(bp)

    target = _slot_key(bp, "Target")
    assert target not in flow.observed
    assert target not in flow.tainted
    assert flow.observed[_slot_key(bp, "Source")] == 4


def test_concatenate_with_unknown_operands_taints_the_target() -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Left", datatype=ScalarDatatype.STRING),
            Variable(name="Right", datatype=ScalarDatatype.STRING),
            Variable(name="Target", datatype=ScalarDatatype.STRING, init_value="known"),
        ],
        code=[_call("Concatenate", _varref("Left"), _varref("Right"), _varref("Target"))],
    )

    flow = _flow(bp)

    assert flow.tainted == frozenset({_slot_key(bp, "Target")})


def test_a_module_parameter_mapped_from_an_integer_is_not_seeded_as_text() -> None:
    number = Variable(name="Number", datatype=ScalarDatatype.INTEGER)
    child = _child(
        parameters=[Variable(name="Tag", datatype=ScalarDatatype.STRING)],
        mappings=[_variable_mapping("Tag", "Number")],
    )
    bp = _base_picture(variables=[number], submodules=[child])

    flow = _flow(bp)

    assert all(key.variable_name != "tag" for key in flow.observed)
    assert flow.tainted == frozenset()


def test_a_record_field_string_write_uses_the_field_datatype_capacity() -> None:
    payload = DataType(
        name="PayloadType",
        description=None,
        datecode=None,
        var_list=[Variable(name="Name", datatype=ScalarDatatype.STRING)],
    )
    bp = _base_picture(
        variables=[Variable(name="Payload", datatype="PayloadType")],
        datatype_defs=[payload],
        code=[Assignment(target=_varref("Payload.Name"), value="x" * 50)],
    )

    report = analyze_string_capacity(bp, string_capacities=STANDARD_STRING_CAPACITIES)

    assert _kinds(report) == ["string_capacity.literal_overflow"]
    issue = report.issues[0]
    assert issue.data is not None
    assert issue.data["datatype"] == "string"
    assert issue.data["capacity"] == 40


def test_an_ambiguous_record_field_datatype_is_not_treated_as_a_string() -> None:
    def _record(origin_lib: str) -> DataType:
        return DataType(
            name="PayloadType",
            description=None,
            datecode=None,
            origin_file="Program.s",
            origin_lib=origin_lib,
            var_list=[Variable(name="Name", datatype=ScalarDatatype.STRING)],
        )

    bp = replace(
        _base_picture(
            variables=[Variable(name="Payload", datatype="PayloadType")],
            datatype_defs=[_record("LibA"), _record("LibB")],
            code=[Assignment(target=_varref("Payload.Name"), value="x" * 50)],
        ),
        origin_file="Program.s",
        origin_lib="RootLib",
    )

    report = analyze_string_capacity(bp, string_capacities=STANDARD_STRING_CAPACITIES)

    assert _kinds(report) == []


def test_a_mapped_parameter_initializer_overflow_is_not_reported() -> None:
    root_name = Variable(name="RootName", datatype=ScalarDatatype.STRING)
    child = _child(
        parameters=[
            Variable(name="Name", datatype=ScalarDatatype.STRING, init_value="x" * 50),
        ],
        mappings=[_variable_mapping("Name", "RootName")],
    )
    bp = _base_picture(variables=[root_name], submodules=[child])

    report = analyze_string_capacity(bp, string_capacities=STANDARD_STRING_CAPACITIES)

    assert _kinds(report) == []


def test_registry_entrypoints_share_one_analysis_bundle() -> None:
    bp = _base_picture(
        variables=[
            Variable(name="Source", datatype=ScalarDatatype.STRING),
            Variable(name="Target", datatype=ScalarDatatype.STRING),
        ],
        code=[_call("CopyVariable", _varref("Source"), _varref("Target"))],
    )
    shared = AnalysisSharedArtifacts()
    context = AnalysisContext(
        base_picture=bp,
        shared_artifacts=shared,
        string_capacities=STANDARD_STRING_CAPACITIES,
    )

    capacity_report = run_string_capacity(context)
    style_report = run_string_style(context)

    assert _kinds(capacity_report) == _kinds(analyze_string_capacity(bp, string_capacities=STANDARD_STRING_CAPACITIES))
    assert _kinds(style_report) == ["string_style.generic_copy"]
    assert len(shared.artifacts) == 1


def _foreign_typedef() -> ModuleTypeDef:
    return ModuleTypeDef(
        name="ForeignType",
        localvariables=[Variable(name="Tag", datatype=ScalarDatatype.STRING)],
        moduledef=ModuleDef(),
        origin_file="ForeignLib.s",
        origin_lib="ForeignLib",
    )


def _foreign_instance_base_picture() -> BasePicture:
    return replace(
        _base_picture(
            moduletype_defs=[_foreign_typedef()],
            submodules=[ModuleTypeInstance(header=_hdr("Instance"), moduletype_name="ForeignType")],
        ),
        origin_file="Unit.s",
        origin_lib="UnitLib",
    )


def test_the_engine_ports_foreign_instances_when_requested() -> None:
    bp = _foreign_instance_base_picture()
    origin_scope = AnalysisOriginScope(
        origin_file="Unit.s",
        origin_lib="UnitLib",
        analyzed_target_is_library=True,
    )

    engine = ExactStringInferenceEngine(bp, capacities=STANDARD_STRING_CAPACITIES, origin_scope=origin_scope)

    foreign = next(context for context in engine.module_contexts() if context.path == ("Root", "Instance"))
    assert foreign.origin_file == "ForeignLib.s"
    assert foreign.origin_lib == "ForeignLib"
    assert foreign.scope.module_path == ["Root", "Instance"]


def test_the_engine_can_omit_foreign_instances() -> None:
    bp = _foreign_instance_base_picture()
    origin_scope = AnalysisOriginScope(
        origin_file="Unit.s",
        origin_lib="UnitLib",
        analyzed_target_is_library=True,
    )

    engine = ExactStringInferenceEngine(
        bp,
        capacities=STANDARD_STRING_CAPACITIES,
        origin_scope=origin_scope,
        include_foreign_contexts=False,
    )

    assert [context.path for context in engine.module_contexts()] == [("Root",)]


def test_the_engine_reuses_a_resolved_moduletype_for_repeated_instances() -> None:
    typedef = ModuleTypeDef(
        name="Unit",
        localvariables=[Variable(name="Tag", datatype=ScalarDatatype.STRING)],
        moduledef=ModuleDef(),
    )
    bp = _base_picture(
        moduletype_defs=[typedef],
        submodules=[
            ModuleTypeInstance(header=_hdr("First"), moduletype_name="Unit"),
            ModuleTypeInstance(header=_hdr("Second"), moduletype_name="Unit"),
        ],
    )

    engine = ExactStringInferenceEngine(bp, capacities=STANDARD_STRING_CAPACITIES)

    paths = {context.path for context in engine.module_contexts()}
    assert {("Root", "First"), ("Root", "Second")} <= paths

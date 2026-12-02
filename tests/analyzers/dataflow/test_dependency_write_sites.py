"""Dependency writes keep the site where the module type performs them."""

from __future__ import annotations

from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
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
    SFCSubsequence,
    SFCTransition,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import (
    Assignment,
    CodeComment,
    Compare,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    SLExpression,
    VarRef,
)

from sattlint.analyzers.dataflow import analyze_dataflow
from sattlint.analyzers.shared.dependency_moduletype_usage import dependency_parameter_usage
from sattlint.analyzers.shared.dependency_write_sites import dependency_write_sites, instance_guard_facts
from sattlint.analyzers.shared.guard_constraints import GuardConstraint
from sattlint.resolution.scope import ScopeContext
from sattlint.utils.casefolding import identifier_key

_MULTI_SITE_KIND = "dataflow.non_state_multi_site"


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _assign(name: str, value: int) -> Assignment:
    return Assignment(target=_varref(name), value=value)


def _compare(name: str, operator: str, value: int) -> Compare:
    return Compare(left=_varref(name), op=operator, right=value)


def _if(condition: SLExpression, statements: list[CodeItem]) -> IfStmt:
    return IfStmt(branches=((condition, tuple(statements)),), else_block=None)


def _eq(name: str, code: list[CodeItem]) -> Equation:
    return Equation(name=name, position=(0.0, 0.0), size=(1.0, 1.0), code=code)


def _step(name: str, statements: list[CodeItem]) -> SFCStep:
    return SFCStep(kind="step", name=name, code=SFCCodeBlocks(active=statements))


def _dependency(
    *,
    equations: list[Equation] | None = None,
    branches: list[list[CodeItem]] | None = None,
    parallel: bool = False,
    parameters: list[str] | None = None,
    locals_: list[str] | None = None,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
) -> ModuleTypeDef:
    sequences: list[Sequence] = []
    if branches is not None:
        steps: list[list[SFCBodyItem]] = [
            [_step(f"Step{index}", statements)] for index, statements in enumerate(branches)
        ]
        block = SFCParallel(branches=steps) if parallel else SFCAlternative(branches=steps)
        sequences.append(Sequence(name="SeqMain", type="sequence", position=(0.0, 0.0), size=(1.0, 1.0), code=[block]))
    return ModuleTypeDef(
        name="DepWriter",
        moduleparameters=[Variable(name=name, datatype=ScalarDatatype.INTEGER) for name in (parameters or ["Out"])],
        localvariables=[Variable(name=name, datatype=ScalarDatatype.INTEGER) for name in (locals_ or [])],
        submodules=submodules or [],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=equations or [], sequences=sequences),
        origin_file="Dependency.s",
        origin_lib="DependencyLib",
    )


def _single_child_writer(name: str, *, output: str, target: str) -> SingleModule:
    """A child module that writes its own parameter through to its mapping source."""
    return SingleModule(
        header=_hdr(name),
        moduleparameters=[Variable(name=output, datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=[_eq("ChildWrite", [_assign(output, 1)])], sequences=[]),
        parametermappings=[
            ParameterMapping(
                target=_varref(output),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref(target),
            )
        ],
    )


def _instance(name: str, mappings: dict[str, str]) -> ModuleTypeInstance:
    return ModuleTypeInstance(
        header=_hdr(name),
        moduletype_name="DepWriter",
        parametermappings=[
            ParameterMapping(
                target=_varref(target),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref(source),
            )
            for target, source in mappings.items()
        ],
    )


def _picture(
    dependency: ModuleTypeDef,
    instances: list[ModuleTypeInstance],
    *,
    root_locals: list[str],
    root_equations: list[Equation] | None = None,
) -> BasePicture:
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = list(instances)
    return BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name=name, datatype=ScalarDatatype.INTEGER) for name in root_locals],
        moduletype_defs=[dependency],
        submodules=submodules,
        modulecode=ModuleCode(equationblocks=root_equations or [], sequences=[]),
        origin_file="Root.s",
        origin_lib="RootLib",
    )


def _conflict_count(bp: BasePicture) -> int:
    return sum(1 for issue in analyze_dataflow(bp).issues if issue.kind == _MULTI_SITE_KIND)


def _assert_written_sites(bp: BasePicture, dependency: ModuleTypeDef, *continuous_sites: str | None) -> None:
    usage = dependency_parameter_usage(bp, dependency)
    parameter = identifier_key("Out")
    assert parameter in usage.writes
    sites = {site.continuous_site for site in usage.write_sites if site.parameter == parameter}
    assert sites == set(continuous_sites)


def test_a_guarded_dependency_write_conflicts_with_a_root_write_in_another_equation() -> None:
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Gate", "==", 1), [_assign("Out", 1)])])],
        locals_=["Gate"],
    )
    bp = _picture(
        dependency,
        [_instance("Dep", {"Out": "Shared"})],
        root_locals=["Shared"],
        root_equations=[_eq("RootWrite", [_assign("Shared", 0)])],
    )

    assert _conflict_count(bp) == 1


def test_a_dependency_guard_and_a_root_guard_on_the_same_symbol_can_be_exclusive() -> None:
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Mode", "==", 1), [_assign("Out", 1)])])],
        parameters=["Out", "Mode"],
    )
    bp = _picture(
        dependency,
        [_instance("Dep", {"Out": "Shared", "Mode": "Mode"})],
        root_locals=["Shared", "Mode"],
        root_equations=[_eq("RootWrite", [_if(_compare("Mode", "==", 2), [_assign("Shared", 0)])])],
    )
    _assert_written_sites(bp, dependency, "EQ:Write")

    assert _conflict_count(bp) == 0


def test_a_child_module_write_adds_an_unconditional_site_to_a_conditional_one() -> None:
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Mode", "==", 1), [_assign("Out", 1)])])],
        parameters=["Out", "Mode"],
        submodules=[_single_child_writer("Child", output="ChildOut", target="Out")],
    )
    bp = _picture(
        dependency,
        [_instance("Dep", {"Out": "Shared", "Mode": "Mode"})],
        root_locals=["Shared", "Mode"],
        root_equations=[_eq("RootWrite", [_if(_compare("Mode", "==", 2), [_assign("Shared", 0)])])],
    )
    _assert_written_sites(bp, dependency, "EQ:Write", None)

    assert _conflict_count(bp) == 1


def test_a_conditional_dependency_write_without_a_child_stays_exclusive() -> None:
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Mode", "==", 1), [_assign("Out", 1)])])],
        parameters=["Out", "Mode"],
    )
    bp = _picture(
        dependency,
        [_instance("Dep", {"Out": "Shared", "Mode": "Mode"})],
        root_locals=["Shared", "Mode"],
        root_equations=[_eq("RootWrite", [_if(_compare("Mode", "==", 2), [_assign("Shared", 0)])])],
    )
    _assert_written_sites(bp, dependency, "EQ:Write")

    assert _conflict_count(bp) == 0


def test_an_unmapped_dependency_guard_cannot_prove_exclusivity() -> None:
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Mode", "==", 1), [_assign("Out", 1)])])],
        parameters=["Out", "Mode"],
    )
    bp = _picture(
        dependency,
        [_instance("Dep", {"Out": "Shared"})],
        root_locals=["Shared", "Mode"],
        root_equations=[_eq("RootWrite", [_if(_compare("Mode", "==", 2), [_assign("Shared", 0)])])],
    )
    _assert_written_sites(bp, dependency, "EQ:Write")

    assert _conflict_count(bp) == 1


def test_a_dependency_guard_that_matches_the_root_guard_still_conflicts() -> None:
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Mode", "==", 1), [_assign("Out", 1)])])],
        parameters=["Out", "Mode"],
    )
    bp = _picture(
        dependency,
        [_instance("Dep", {"Out": "Shared", "Mode": "Mode"})],
        root_locals=["Shared", "Mode"],
        root_equations=[_eq("RootWrite", [_if(_compare("Mode", "==", 1), [_assign("Shared", 0)])])],
    )

    assert _conflict_count(bp) == 1


def test_dependency_writes_in_alternative_branches_are_mutually_exclusive() -> None:
    dependency = _dependency(branches=[[_assign("Out", 1)], [_assign("Out", 2)]])
    bp = _picture(dependency, [_instance("Dep", {"Out": "Shared"})], root_locals=["Shared"])
    _assert_written_sites(bp, dependency, "STEP:Step0:ACTIVE", "STEP:Step1:ACTIVE")

    assert _conflict_count(bp) == 0


def test_dependency_writes_in_parallel_branches_conflict() -> None:
    dependency = _dependency(branches=[[_assign("Out", 1)], [_assign("Out", 2)]], parallel=True)
    bp = _picture(dependency, [_instance("Dep", {"Out": "Shared"})], root_locals=["Shared"])
    _assert_written_sites(bp, dependency, "STEP:Step0:ACTIVE", "STEP:Step1:ACTIVE")

    assert _conflict_count(bp) == 1


def test_two_dependency_instances_writing_one_global_conflict() -> None:
    dependency = _dependency(equations=[_eq("Write", [_assign("Out", 1)])])
    bp = _picture(
        dependency,
        [_instance("DepA", {"Out": "Shared"}), _instance("DepB", {"Out": "Shared"})],
        root_locals=["Shared"],
    )

    assert _conflict_count(bp) == 1


def test_an_unmapped_dependency_instance_writes_nothing() -> None:
    dependency = _dependency(equations=[_eq("Write", [_assign("Out", 1)])])
    bp = _picture(dependency, [_instance("Dep", {})], root_locals=["Shared"])

    assert _conflict_count(bp) == 0


def test_two_instances_guard_on_their_own_locals_and_still_conflict() -> None:
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Gate", "==", 1), [_assign("Out", 1)])])],
        locals_=["Gate"],
    )
    bp = _picture(
        dependency,
        [_instance("DepA", {"Out": "Shared"}), _instance("DepB", {"Out": "Shared"})],
        root_locals=["Shared"],
    )

    assert _conflict_count(bp) == 1


def test_the_usage_fact_records_the_real_write_site() -> None:
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Gate", "==", 1), [_assign("Out", 1)])])],
        locals_=["Gate"],
    )
    bp = _picture(dependency, [], root_locals=[])

    usage = dependency_parameter_usage(bp, dependency)
    sites = {(site.parameter, site.continuous_site, site.sequence_key, site.conditional) for site in usage.write_sites}

    assert sites == {(identifier_key("Out"), "EQ:Write", None, True)}


def test_a_module_type_without_parameters_has_no_write_sites() -> None:
    dependency = ModuleTypeDef(
        name="DepWriter",
        moduleparameters=[],
        localvariables=[Variable(name="Out", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Dependency.s",
        origin_lib="DependencyLib",
    )

    assert dependency_write_sites(dependency) == frozenset()


def test_a_module_type_without_module_code_has_no_write_sites() -> None:
    dependency = _dependency()

    assert dependency_write_sites(dependency) == frozenset()


def test_a_write_in_a_step_enter_phase_stays_unconditional() -> None:
    step = SFCStep(
        kind="step",
        name="Step0",
        code=SFCCodeBlocks(active=[_assign("Out", 1)], enter=[_assign("Out", 2)]),
    )
    dependency = _dependency()
    assert dependency.modulecode is not None
    dependency.modulecode.sequences = [
        Sequence(name="SeqMain", type="sequence", position=(0.0, 0.0), size=(1.0, 1.0), code=[step])
    ]

    sites = dependency_write_sites(dependency)

    assert {site.continuous_site for site in sites} == {None, "STEP:Step0:ACTIVE"}


def test_a_write_inside_a_subsequence_keeps_the_owning_sequence_key() -> None:
    inner = _step("Inner", [_assign("Out", 1)])
    dependency = _dependency()
    assert dependency.modulecode is not None
    dependency.modulecode.sequences = [
        Sequence(
            name="SeqMain",
            type="sequence",
            position=(0.0, 0.0),
            size=(1.0, 1.0),
            code=[SFCSubsequence(name="Sub", body=[inner])],
        )
    ]

    sites = dependency_write_sites(dependency)

    assert {(site.continuous_site, site.sequence_key) for site in sites} == {("STEP:Inner:ACTIVE", ("SQ:0:SeqMain",))}


def test_a_function_output_argument_is_a_parameter_write() -> None:
    call = FuncCallStmt(
        call=FuncCall(
            name="CopyVariable",
            args=(_varref("Out"), _varref("Out"), _varref("Out")),
        )
    )
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Gate", "==", 1), [call])])],
        locals_=["Gate"],
    )

    sites = dependency_write_sites(dependency)

    assert {(site.continuous_site, site.conditional) for site in sites} == {("EQ:Write", True)}


def test_an_unknown_call_does_not_record_a_write() -> None:
    call = FuncCallStmt(call=FuncCall(name="NoSuchCall", args=(_varref("Out"),)))
    dependency = _dependency(equations=[_eq("Write", [call])])

    assert dependency_write_sites(dependency) == frozenset()


def test_an_else_branch_carries_the_negated_condition() -> None:
    statement = IfStmt(
        branches=((_compare("Gate", "==", 1), (_assign("Out", 1),)),),
        else_block=(_assign("Out", 2),),
    )
    dependency = _dependency(equations=[_eq("Write", [statement])], locals_=["Gate"])

    sites = dependency_write_sites(dependency)

    guard_sets = {site.guard_facts for site in sites}
    assert len(guard_sets) == 2
    else_guards = next(guards for guards in guard_sets if any(fact.operator == "!=" for fact in guards))
    assert {(fact.operator, fact.value) for fact in else_guards} == {("!=", 1)}


def test_a_module_type_with_parameters_and_no_module_code_has_no_sites() -> None:
    dependency = ModuleTypeDef(
        name="DepWriter",
        moduleparameters=[Variable(name="Out", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
        origin_file="Dependency.s",
        origin_lib="DependencyLib",
    )

    assert dependency_write_sites(dependency) == frozenset()


def test_a_transition_node_alone_records_no_write() -> None:
    dependency = _dependency()
    assert dependency.modulecode is not None
    dependency.modulecode.sequences = [
        Sequence(
            name="SeqMain",
            type="sequence",
            position=(0.0, 0.0),
            size=(1.0, 1.0),
            code=[SFCTransition(name="Wait", condition=True)],
        )
    ]

    assert dependency_write_sites(dependency) == frozenset()


def test_a_literal_output_argument_is_not_a_parameter_write() -> None:
    call = FuncCallStmt(call=FuncCall(name="CopyVariable", args=(_varref("Out"), 1, _varref("Out"))))
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Gate", "==", 1), [call])])],
        locals_=["Gate"],
    )

    sites = dependency_write_sites(dependency)

    assert {site.parameter for site in sites} == {identifier_key("Out")}


def test_a_global_mapped_guard_rebinds_past_a_same_named_parameter_alias() -> None:
    global_variable = Variable(name="Mode", datatype=ScalarDatatype.INTEGER)
    alias_variable = Variable(name="Mode", datatype=ScalarDatatype.INTEGER)
    parent_context = ScopeContext(
        env={identifier_key("Mode"): global_variable},
        param_mappings={
            identifier_key("Mode"): (
                alias_variable,
                "",
                ["Root", "AliasHolder"],
                ["Root", "AliasHolder"],
            )
        },
        module_path=["Root"],
        display_module_path=["Root"],
    )
    mapping = ParameterMapping(
        target=_varref("Mode"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=_varref("Mode"),
    )
    guard_facts = frozenset({GuardConstraint(symbol=("param", identifier_key("Mode")), operator="==", value=1)})

    rebound = instance_guard_facts(guard_facts, {identifier_key("Mode"): mapping}, parent_context, ["Root", "Dep"])

    assert {fact.symbol for fact in rebound} == {(identifier_key("Root"), identifier_key("Mode"))}


def test_a_comment_statement_adds_no_write_site() -> None:
    dependency = _dependency(
        equations=[_eq("Write", [CodeComment(text="(* note *)"), _assign("Out", 1)])],
    )

    sites = dependency_write_sites(dependency)

    assert {(site.parameter, site.continuous_site, site.conditional) for site in sites} == {
        (identifier_key("Out"), None, False)
    }


def test_a_comment_node_inside_a_sequence_adds_no_write_site() -> None:
    dependency = _dependency()
    assert dependency.modulecode is not None
    dependency.modulecode.sequences = [
        Sequence(
            name="SeqMain",
            type="sequence",
            position=(0.0, 0.0),
            size=(1.0, 1.0),
            code=[CodeComment(text="(* note *)"), _step("Only", [_assign("Out", 1)])],
        )
    ]

    sites = dependency_write_sites(dependency)

    assert {(site.continuous_site, site.conditional) for site in sites} == {("STEP:Only:ACTIVE", True)}


def test_a_write_to_an_unknown_name_is_not_a_parameter_write() -> None:
    dependency = _dependency(equations=[_eq("Write", [_assign("Ghost", 1), _assign("Out", 1)])])

    sites = dependency_write_sites(dependency)

    assert {site.parameter for site in sites} == {identifier_key("Out")}


def test_an_unknown_guard_collapses_the_site_to_unconditional() -> None:
    dependency = _dependency(
        equations=[_eq("Write", [_if(_compare("Ghost", "==", 1), [_assign("Out", 1)])])],
    )

    sites = dependency_write_sites(dependency)

    assert {(site.continuous_site, site.conditional) for site in sites} == {(None, False)}


def test_a_parameter_field_guard_rebinds_to_the_mapped_source_field() -> None:
    parent_context = ScopeContext(
        env={identifier_key("Shared"): Variable(name="Shared", datatype=ScalarDatatype.INTEGER)},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root"],
    )
    mapping = ParameterMapping(
        target=_varref("Mode"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref("Shared"),
    )
    guard_facts = frozenset(
        {GuardConstraint(symbol=("param", identifier_key("Mode"), identifier_key("Field")), operator="==", value=1)}
    )

    rebound = instance_guard_facts(
        guard_facts,
        {identifier_key("Mode"): mapping},
        parent_context,
        ["Root", "Dep"],
    )

    assert {fact.symbol for fact in rebound} == {
        (identifier_key("Root"), identifier_key("Shared"), identifier_key("Field"))
    }


def test_a_guard_on_an_unresolved_source_keeps_the_instance_path() -> None:
    parent_context = ScopeContext(
        env={},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root"],
    )
    mapping = ParameterMapping(
        target=_varref("Mode"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref("Missing"),
    )
    guard_facts = frozenset({GuardConstraint(symbol=("param", identifier_key("Mode")), operator="==", value=1)})

    rebound = instance_guard_facts(
        guard_facts,
        {identifier_key("Mode"): mapping},
        parent_context,
        ["Root", "Dep"],
    )

    assert {fact.symbol for fact in rebound} == {
        (identifier_key("Root"), identifier_key("Dep"), "param", identifier_key("Mode"))
    }


def test_a_function_output_in_a_condition_is_a_parameter_write() -> None:
    condition = FuncCall(name="CopyVariable", args=(_varref("Out"), _varref("Out"), _varref("Out")))
    dependency = _dependency(equations=[_eq("Write", [_if(condition, [])])])

    sites = dependency_write_sites(dependency)

    assert {(site.continuous_site, site.conditional) for site in sites} == {(None, False)}

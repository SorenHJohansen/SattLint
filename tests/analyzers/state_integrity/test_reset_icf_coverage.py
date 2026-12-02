# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

"""Behavior coverage for reset-path helpers and ICF validation seams."""

from __future__ import annotations

import logging
from collections.abc import Sequence as AbstractSequence
from pathlib import Path

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
    Equation,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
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
from sattline_parser.models.expressions import (
    Assignment,
    BoolOp,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    NotOp,
    VarRef,
)

import sattlint.analyzers.icf.analyzer as icf_analyzer
from sattlint.analyzers.icf import (
    _find_variable_in_module_scope,
    _resolve_module_path,
    validate_icf_entries_without_program,
    validate_icf_program_entries,
)
from sattlint.analyzers.icf._icf_file_io import IcfFileTooLargeError, _without_value_prefix
from sattlint.analyzers.reset_contamination import ResetContaminationAnalyzer
from sattlint.analyzers.reset_contamination._reset_latching import (
    BooleanPathState,
    scan_stmt_block_for_latching,
    scan_stmt_for_latching,
)
from sattlint.analyzers.reset_contamination._reset_latching_paths import (
    boolean_write_key,
    merge_boolean_parallel_branch_results,
    record_boolean_assignment,
    record_boolean_write,
    split_var_ref,
)
from sattlint.analyzers.reset_contamination._reset_path_collection_sequence import (
    collect_seq_node_paths,
)
from sattlint.analyzers.reset_contamination._reset_path_condition import (
    ResetConditionFlags,
    classify_reset_condition,
    infer_alternative_states,
)
from sattlint.analyzers.reset_contamination._reset_path_state import (
    PathCollectionDebug,
    PathState,
    WriteMap,
    compact_path_states,
)
from sattlint.analyzers.reset_contamination._reset_path_stmt_handlers import (
    collect_if_stmt_paths,
    collect_stmt_block_paths,
    collect_stmt_paths,
)
from sattlint.analyzers.reset_contamination._reset_path_writes import (
    record_function_call_writes,
)
from sattlint.config.defaults import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.models.project_graph import ProjectGraph
from sattlint.reporting.icf_report import ICFEntry, ICFValidationReport
from sattlint.reporting.variables_report import ImplicitLatchIssue, VariableIssue
from sattlint.utils.casefolding import identifier_key


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _assign(target: str, value: object) -> Assignment:
    return Assignment(target=_varref(target), value=value)  # pyright: ignore[reportArgumentType]


def _step(name: str, *statements: CodeItem) -> SFCStep:
    return SFCStep(
        kind="step",
        name=name,
        code=SFCCodeBlocks(active=list(statements)),
    )


def _env(*variables: Variable) -> dict[str, Variable]:
    return {identifier_key(variable.name): variable for variable in variables}


def _config(
    *,
    icf_dir: str = "",
    analyzed_programs_and_libraries: list[str] | None = None,
) -> ConfigDict:
    config = ConfigDict(**DEFAULT_CONFIG)
    config["icf_dir"] = icf_dir
    config["analyzed_programs_and_libraries"] = (
        [] if analyzed_programs_and_libraries is None else analyzed_programs_and_libraries
    )
    return config


# ---------------------------------------------------------------------------
# Boolean latching path helpers
# ---------------------------------------------------------------------------


def test_boolean_write_helpers_ignore_non_variable_targets() -> None:
    env = _env(Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN))
    state = BooleanPathState()
    out: WriteMap = {}

    assert boolean_write_key(object(), env) is None
    assert boolean_write_key(_varref(".field"), env) is None
    assert record_boolean_write(object(), env, out) is None
    # A literal write to a target that is not a variable records nothing, and
    # the opposite bucket is left untouched.
    record_boolean_assignment(object(), True, env, state)

    assert out == {}
    assert state.true_writes == {}
    assert state.false_writes == {}

    record_boolean_assignment(_varref("Flag"), True, env, state)

    assert set(state.true_writes) == {("FLAG", "")}


def test_boolean_split_var_ref_separates_base_from_field() -> None:
    assert split_var_ref("") == ("", "")
    assert split_var_ref("Flag") == ("Flag", "")
    assert split_var_ref("Flag.Member") == ("Flag", "Member")


def test_boolean_parallel_merge_stops_when_a_branch_has_no_viable_path() -> None:
    state = BooleanPathState()
    state.true_writes[("FLAG", "")] = (Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN), "")

    assert merge_boolean_parallel_branch_results([[], [state]]) == []
    assert merge_boolean_parallel_branch_results([[state], [state]]) != []


def test_scanning_none_statement_is_a_no_op() -> None:
    issues: list[VariableIssue] = []

    scan_stmt_for_latching(None, {}, ["Root"], issues, set(), site="EQ:None")

    assert issues == []


def test_non_boolean_literal_clears_do_not_suppress_a_latch() -> None:
    """A FALSE write to a non-boolean name is not a latch-clear.

    The helper skips a false assignment and a ``SetBooleanValue`` call whose
    target does not resolve to a boolean, so the nested true write still latches.
    """
    flag = Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN)
    statements = [
        _assign("Counter", False),
        FuncCallStmt(call=FuncCall(name="SetBooleanValue", args=(_varref("Counter"), False))),
        IfStmt(
            branches=((_varref("Gate"), (Assignment(target=_varref("Flag"), value=True),)),),
            else_block=None,
        ),
    ]
    issues: list[VariableIssue] = []

    scan_stmt_block_for_latching(statements, _env(flag), ["Root"], issues, set(), site="EQ:Gate")

    assert [issue.variable.name for issue in issues if isinstance(issue, ImplicitLatchIssue)] == ["Flag"]


def test_function_call_output_writes_land_in_the_run_bucket() -> None:
    env = _env(
        Variable(name="Source", datatype=ScalarDatatype.INTEGER),
        Variable(name="Destination", datatype=ScalarDatatype.INTEGER),
    )
    state = PathState()

    states = collect_stmt_paths(
        FuncCallStmt(call=FuncCall(name="CopyVariable", args=(_varref("Source"), _varref("Destination")))),
        env,
        identifier_key("OpSeq.Reset"),
        set(),
        [state],
    )

    assert [set(item.run_writes) for item in states] == [{("DESTINATION", "")}]


def test_function_call_writes_skip_non_variable_output_arguments() -> None:
    counter = Variable(name="Counter", datatype=ScalarDatatype.INTEGER)
    env = _env(counter)
    out: WriteMap = {}

    record_function_call_writes("CopyVariable", [_varref("Counter"), 5, _varref("Counter")], env, out)

    assert set(out) == {("COUNTER", "")}


# ---------------------------------------------------------------------------
# Reset path collection and conditions
# ---------------------------------------------------------------------------


def test_empty_alternative_and_parallel_nodes_keep_the_incoming_states() -> None:
    state = PathState(reset_state="run")
    states = [state]
    env = _env(Variable(name="Counter", datatype=ScalarDatatype.INTEGER))
    reset_cf = identifier_key("OpSeq.Reset")

    alternative = collect_seq_node_paths(
        SFCAlternative(branches=[]),
        env,
        reset_cf,
        set(),
        states,
        collect_stmt_block_paths=lambda *_args, **_kwargs: states,
    )
    parallel = collect_seq_node_paths(
        SFCParallel(branches=[]),
        env,
        reset_cf,
        set(),
        states,
        collect_stmt_block_paths=lambda *_args, **_kwargs: states,
    )

    assert alternative is states
    assert parallel is states


def test_parallel_node_without_debug_still_collects_branch_writes() -> None:
    counter = Variable(name="Counter", datatype=ScalarDatatype.INTEGER)
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    env = _env(counter, source)
    reset_cf = identifier_key("OpSeq.Reset")

    states = collect_seq_node_paths(
        SFCParallel(branches=[[_step("Only", _assign("Counter", _varref("Source")))]]),
        env,
        reset_cf,
        set(),
        [PathState(reset_state="run")],
        collect_stmt_block_paths=collect_stmt_block_paths,
    )

    assert set(states[0].run_writes) == {("COUNTER", "")}


def test_debug_trace_names_subsequence_and_transition_sub_nodes(caplog: pytest.LogCaptureFixture) -> None:
    counter = Variable(name="Counter", datatype=ScalarDatatype.INTEGER)
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    env = _env(counter, source)
    reset_cf = identifier_key("OpSeq.Reset")
    debug = PathCollectionDebug(enabled=True)

    with caplog.at_level(logging.DEBUG, logger="SattLint"):
        sub_states = collect_seq_node_paths(
            SFCSubsequence(name="Sub", body=[_step("SubStep", _assign("Counter", _varref("Source")))]),
            env,
            reset_cf,
            set(),
            [PathState(reset_state="run")],
            collect_stmt_block_paths=collect_stmt_block_paths,
            path_debug=debug,
        )
        transition_states = collect_seq_node_paths(
            SFCTransitionSub(name="Gate", body=[_step("GateStep", _assign("Counter", _varref("Source")))]),
            env,
            reset_cf,
            set(),
            [PathState(reset_state="run")],
            collect_stmt_block_paths=collect_stmt_block_paths,
            path_debug=debug,
        )

    assert set(sub_states[0].run_writes) == {("COUNTER", "")}
    assert set(transition_states[0].run_writes) == {("COUNTER", "")}
    debug_output = "\n".join(caplog.messages)
    assert "node_type='subsequence'" in debug_output
    assert "node_type='transition-sub'" in debug_output


def test_reset_guarded_branch_is_dropped_when_the_path_is_already_running() -> None:
    counter = Variable(name="Counter", datatype=ScalarDatatype.INTEGER)
    other = Variable(name="Other", datatype=ScalarDatatype.INTEGER)
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    env = _env(counter, other, source)
    reset_cf = identifier_key("OpSeq.Reset")
    state = PathState(reset_state="run")

    states = collect_if_stmt_paths(
        [
            (_varref("OpSeq.Reset"), [_assign("Counter", _varref("Source"))]),
            (True, [_assign("Other", _varref("Source"))]),
        ],
        None,
        env,
        reset_cf,
        set(),
        [state],
    )

    assert {item.reset_state for item in states} == {"run"}
    assert all(("COUNTER", "") not in item.run_writes for item in states)
    assert any(("OTHER", "") in item.run_writes for item in states)


def test_else_block_is_skipped_when_both_exact_guards_were_seen() -> None:
    counter = Variable(name="Counter", datatype=ScalarDatatype.INTEGER)
    other = Variable(name="Other", datatype=ScalarDatatype.INTEGER)
    source = Variable(name="Source", datatype=ScalarDatatype.INTEGER)
    env = _env(counter, other, source)
    reset_cf = identifier_key("OpSeq.Reset")

    states = collect_if_stmt_paths(
        [
            (NotOp(operand=_varref("OpSeq.Reset")), [_assign("Counter", _varref("Source"))]),
            (_varref("OpSeq.Reset"), [_assign("Counter", _varref("Source"))]),
        ],
        [_assign("Other", _varref("Source"))],
        env,
        reset_cf,
        set(),
        [PathState()],
    )

    assert {item.reset_state for item in states} == {"run", "reset"}
    assert all(("OTHER", "") not in item.run_writes for item in states)


def test_none_statement_returns_the_incoming_states() -> None:
    states = [PathState(reset_state="reset")]

    assert collect_stmt_paths(None, {}, "", set(), states) is states


def test_condition_classification_rejects_negated_compounds_and_literals() -> None:
    reset_cf = identifier_key("OpSeq.Reset")

    negated_compound = classify_reset_condition(
        NotOp(operand=BoolOp(op="AND", operands=(_varref("OpSeq.Reset"), _varref("Guard")))),
        reset_cf,
        set(),
    )
    literal = classify_reset_condition(42, reset_cf, set())

    assert negated_compound == ResetConditionFlags()
    assert literal == ResetConditionFlags()


def test_known_reset_state_yields_one_alternative_instead_of_a_split() -> None:
    state = PathState(reset_state="run")

    states = infer_alternative_states(
        state,
        saw_run=True,
        saw_reset=False,
        saw_exact_run=False,
        saw_exact_reset=False,
    )

    assert [item.reset_state for item in states] == ["run"]


def test_overflow_compaction_without_debug_still_groups_by_reset_state() -> None:
    counter = Variable(name="Counter", datatype=ScalarDatatype.INTEGER)
    states: list[PathState] = []
    for index in range(70):
        state = PathState(reset_state="run")
        state.run_writes[("COUNTER", f"field{index}")] = (counter, f"field{index}")
        states.append(state)

    compacted = compact_path_states(states, site="overflow-test")

    assert len(compacted) == 1
    assert len(compacted[0].run_writes) == 70


# ---------------------------------------------------------------------------
# Module-level reset input
# ---------------------------------------------------------------------------


def _reset_sequence() -> Sequence:
    return Sequence(
        name="Seq",
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=[
            _step("Work", _assign("Counter", 1)),
            SFCTransition(name="Done", condition=True),
        ],
    )


def test_module_reset_without_a_delayed_companion_is_not_a_module_reset() -> None:
    modulecode = ModuleCode(
        sequences=[_reset_sequence()],
        equationblocks=[Equation(name="SeqReset", code=[_assign("Seq.Reset", _varref("Busy"))])],
    )
    env = _env(
        Variable(name="Reset", datatype=ScalarDatatype.BOOLEAN),
        Variable(name="Busy", datatype=ScalarDatatype.BOOLEAN),
        Variable(name="Counter", datatype=ScalarDatatype.INTEGER),
    )

    assert ResetContaminationAnalyzer._module_reset_ref(modulecode, env) is None

    issues: list[VariableIssue] = []
    ResetContaminationAnalyzer._check_for_modulecode(modulecode, env, ["Root"], issues)

    assert issues == []


def test_module_reset_with_a_delayed_companion_is_recognised() -> None:
    modulecode = ModuleCode(
        sequences=[_reset_sequence()],
        equationblocks=[
            Equation(
                name="ResetBlock",
                code=[_assign("ResetOld", _varref("Reset"))],
            )
        ],
    )
    env = _env(
        Variable(name="Reset", datatype=ScalarDatatype.BOOLEAN),
        Variable(name="ResetOld", datatype=ScalarDatatype.BOOLEAN),
        Variable(name="Counter", datatype=ScalarDatatype.INTEGER),
    )

    assert ResetContaminationAnalyzer._module_reset_ref(modulecode, env) == ("reset", {identifier_key("ResetOld")})


# ---------------------------------------------------------------------------
# ICF validation
# ---------------------------------------------------------------------------


def _icf_entry(key: str, value: str, *, unit: str | None = None) -> ICFEntry:
    return ICFEntry(
        file_path=Path("Program.icf"),
        line_no=1,
        section=None,
        key=key,
        value=value,
        unit=unit,
    )


def test_file_local_checks_skip_placeholders_and_unparseable_values() -> None:
    entries = [
        _icf_entry("Placeholder", "H::."),
        _icf_entry("FreeText", "free text without a reference"),
        _icf_entry("Mismatch", "Program:Unit.Value", unit="OtherUnit"),
    ]

    issues = validate_icf_entries_without_program(entries)

    assert [issue.reason for issue in issues] == ["unit tag mismatch"]
    assert issues[0].entry.key == "Mismatch"


def test_unresolved_entry_is_skipped_when_a_dependency_library_is_unavailable() -> None:
    bp = BasePicture(header=_hdr("Program"))
    entries = [_icf_entry("Tag", "Program:Missing.Value")]

    report = validate_icf_program_entries(
        bp,
        entries,
        expected_program="Program",
        unavailable_libraries=frozenset({"ZetaLib", "AlphaLib"}),
    )

    assert report.issues == []
    assert report.skipped_entries == 1
    assert [detail.reason for detail in report.skipped_details] == ["dependency unavailable"]
    assert (
        report.skipped_details[0].detail
        == "could not validate because these libraries are unavailable: AlphaLib, ZetaLib"
    )


def test_instance_scope_lookup_scans_every_module_parameter() -> None:
    worker = ModuleTypeDef(
        name="Worker",
        moduleparameters=[
            Variable(name="First", datatype=ScalarDatatype.INTEGER),
            Variable(name="Second", datatype=ScalarDatatype.INTEGER),
        ],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    instance = ModuleTypeInstance(
        header=_hdr("Inst"),
        moduletype_name="Worker",
        parametermappings=[],
    )
    bp = BasePicture(header=_hdr("Program"), moduletype_defs=[worker])
    index = {identifier_key("Worker"): [worker]}

    assert _find_variable_in_module_scope(instance, bp, "Second", index) is worker.moduleparameters[1]
    assert _find_variable_in_module_scope(instance, bp, "Missing", index) is None


def test_incomplete_path_cache_entry_is_re_resolved() -> None:
    unit = SingleModule(
        header=_hdr("Unit"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        parametermappings=[],
    )
    bp = BasePicture(header=_hdr("Program"), submodules=[unit])

    resolved = _resolve_module_path(
        bp,
        "Unit",
        None,
        None,
        path_cache={(identifier_key("Unit"), True): (None, None)},
    )

    assert resolved.node is unit


def test_value_prefix_strip_requires_a_letter_right_before_double_colon() -> None:
    assert _without_value_prefix("F::Program:Path") == "Program:Path"
    assert _without_value_prefix("::Program:Path") == "::Program:Path"
    assert _without_value_prefix("12::Program:Path") == "12::Program:Path"


def test_parsed_icf_file_label_falls_back_to_the_file_stem() -> None:
    empty = icf_analyzer._ParsedIcfFile(Path("Channel.icf"), [], {}, {})
    out_of_scope = icf_analyzer._ParsedIcfFile(Path("Channel.icf"), [], {}, {"Other": []})

    assert empty.label == "Channel"
    assert out_of_scope.label == "Other"


def test_loading_an_uncached_program_without_a_loader_reports_the_boundary() -> None:
    loaded, error = icf_analyzer._load_referenced_program(
        "ProgramA",
        _config(),
        base_picture=None,
        program_ast_loader=None,
        program_cache={},
    )

    assert loaded is None
    assert isinstance(error, RuntimeError)
    assert "no single-program loader" in str(error)


def test_batch_preload_with_no_pending_programs_does_not_call_the_loader() -> None:
    calls: list[list[str]] = []

    def _batch_loader(
        cfg: ConfigDict, program_names: AbstractSequence[str]
    ) -> tuple[dict[str, BasePicture], ProjectGraph]:
        del cfg
        calls.append(list(program_names))
        raise AssertionError("no referenced program should be preloaded")

    icf_analyzer._preload_referenced_programs(
        [],
        _config(),
        base_picture=None,
        program_ast_batch_loader=_batch_loader,
        program_cache={},
    )

    assert calls == []


def test_placeholder_only_file_with_a_batch_loader_skips_preloading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    icf_dir = tmp_path / "icf"
    icf_dir.mkdir()
    placeholders = icf_dir / "Placeholders.icf"
    placeholders.write_text("Tag=H::.\nFree=no reference here\n", encoding="utf-8")

    def _configured(_config: ConfigDict) -> tuple[Path | None, list[Path]]:
        return icf_dir, [placeholders]

    monkeypatch.setattr(icf_analyzer, "configured_icf_files", _configured)
    calls: list[list[str]] = []

    def _batch_loader(
        cfg: ConfigDict, program_names: AbstractSequence[str]
    ) -> tuple[dict[str, BasePicture], ProjectGraph]:
        del cfg
        calls.append(list(program_names))
        raise AssertionError("a placeholder is not a program reference")

    report = icf_analyzer.analyze_icf_configuration(
        None,
        config=_config(icf_dir=str(icf_dir)),
        program_ast_batch_loader=_batch_loader,
    )

    assert report.issues == []
    assert calls == []


def test_file_that_grows_after_the_size_check_keeps_its_own_finding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    icf_dir = tmp_path / "icf"
    icf_dir.mkdir()
    grown = icf_dir / "Grown.icf"
    grown.write_text("Tag=F::Program:Module.Var\n", encoding="utf-8")
    valid = icf_dir / "Valid.icf"
    valid.write_text("Tag=F::Program:Module.Var\n", encoding="utf-8")

    def _configured(_config: ConfigDict) -> tuple[Path | None, list[Path]]:
        return icf_dir, [grown, valid]

    monkeypatch.setattr(icf_analyzer, "configured_icf_files", _configured)

    def _parse(path: Path, *, max_bytes: int | None = None) -> list[ICFEntry]:
        del max_bytes
        if path == grown:
            raise IcfFileTooLargeError(path, observed_bytes=2048, limit=1024)
        return [_icf_entry("Tag", "Program:Module.Var")]

    monkeypatch.setattr(icf_analyzer, "parse_icf_file", _parse)
    seen: list[str] = []

    def _validate(
        _base_picture: BasePicture,
        entries: list[ICFEntry],
        *,
        expected_program: str,
        **_kwargs: object,
    ) -> ICFValidationReport:
        del entries
        seen.append(expected_program)
        return ICFValidationReport(
            icf_file=grown,
            program_name=expected_program,
            total_entries=1,
            validated_entries=0,
            valid_entries=0,
            skipped_entries=0,
            issues=[],
        )

    monkeypatch.setattr(icf_analyzer, "validate_icf_program_entries", _validate)

    def _merge(bp: BasePicture, _graph: ProjectGraph) -> BasePicture:
        return bp

    monkeypatch.setattr(icf_analyzer, "merge_project_basepicture", _merge)

    def _loader(cfg: ConfigDict, program_name: str) -> tuple[BasePicture, ProjectGraph]:
        del cfg
        return BasePicture(header=_hdr("BasePicture"), program_name=program_name), ProjectGraph()

    report = icf_analyzer.analyze_icf_configuration(
        None,
        config=_config(icf_dir=str(icf_dir), analyzed_programs_and_libraries=["Program"]),
        program_ast_loader=_loader,
    )

    assert [issue.kind for issue in report.issues] == ["icf.file_too_large"]
    assert "Grown.icf" in report.issues[0].message
    assert seen == ["Program"]

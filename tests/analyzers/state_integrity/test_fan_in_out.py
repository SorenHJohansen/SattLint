# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false
from types import SimpleNamespace
from typing import Any

from sattline_parser.models.ast_model import (
    BasePicture,
    Equation,
    IntLiteral,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    SourceSpan,
    Variable,
)
from sattline_parser.models.expressions import Assignment

from sattlint.analyzers.variables import (
    IssueKind,
    VariablesAnalyzer,
)
from sattlint.analyzers.variables import _variable_issue_collection as issue_collection_module
from sattlint.reporting.variables_report import (
    ALL_VARIABLE_ANALYSIS_KINDS,
    GlobalScopeMinimizationIssue,
    HiddenGlobalCouplingIssue,
    HighFanInOutIssue,
    ImplicitLatchIssue,
    MagicNumberIssue,
    NeverReadIssue,
    ResetContaminationIssue,
    UnknownParameterTargetIssue,
    UnusedDatatypeFieldIssue,
    VariablesReport,
    WriteWithoutEffectIssue,
)
from sattlint.resolution import AccessEvent, AccessKind
from sattlint.resolution.paths import CanonicalPath
from sattlint.types import VariableId
from tests.helpers.variable_test_support import (
    hdr as _hdr,
)
from tests.helpers.variable_test_support import (
    varref as _varref,
)


def test_global_scope_minimization_is_suppressed_for_library_targets():
    confined = Variable(name="ConfinedValue", datatype=ScalarDatatype.INTEGER)

    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[confined],
        submodules=[
            SingleModule(
                header=_hdr("Worker"),
                moduledef=None,
                moduleparameters=[],
                localvariables=[Variable(name="Observed", datatype=ScalarDatatype.INTEGER)],
                submodules=[],
                modulecode=ModuleCode(
                    equationblocks=[
                        Equation(
                            name="UseConfined",
                            position=(0.0, 0.0),
                            size=(1.0, 1.0),
                            code=[
                                Assignment(target=_varref("ConfinedValue"), value=1),
                                Assignment(target=_varref("Observed"), value=_varref("ConfinedValue")),
                            ],
                        )
                    ],
                    sequences=[],
                ),
                parametermappings=[],
            )
        ],
        modulecode=None,
        moduledef=None,
        origin_file="Root.s",
    )

    analyzer = VariablesAnalyzer(bp, analyzed_target_is_library=True)
    analyzer.run()

    assert not any(issue.kind is IssueKind.GLOBAL_SCOPE_MINIMIZATION for issue in analyzer.issues)
    assert not any(issue.kind is IssueKind.HIDDEN_GLOBAL_COUPLING for issue in analyzer.issues)


def test_high_fan_in_out_is_reported_for_root_global_shared_across_many_modules():
    shared = Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER)

    reader_a = SingleModule(
        header=_hdr("ReaderA"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[Variable(name="Observed", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="ReadSharedA",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("Observed"), value=_varref("SharedValue"))],
                )
            ],
            sequences=[],
        ),
        parametermappings=[],
    )
    reader_b = SingleModule(
        header=_hdr("ReaderB"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[Variable(name="Observed", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="ReadSharedB",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("Observed"), value=_varref("SharedValue"))],
                )
            ],
            sequences=[],
        ),
        parametermappings=[],
    )
    reader_c = SingleModule(
        header=_hdr("ReaderC"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[Variable(name="Observed", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="ReadSharedC",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("Observed"), value=_varref("SharedValue"))],
                )
            ],
            sequences=[],
        ),
        parametermappings=[],
    )

    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[shared],
        submodules=[reader_a, reader_b, reader_c],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp)
    analyzer.run()

    issues = [
        issue for issue in analyzer.issues if issue.kind is IssueKind.HIGH_FAN_IN_OUT and issue.variable is shared
    ]

    assert len(issues) == 1
    assert "high fan-in with 3 readers" in (issues[0].role or "")
    assert "ReaderA" not in (issues[0].role or "")
    assert "ReaderB" not in (issues[0].role or "")
    assert "ReaderC" not in (issues[0].role or "")


def test_high_fan_in_out_is_not_reported_below_threshold():
    shared = Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER)

    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[shared],
        submodules=[
            SingleModule(
                header=_hdr("ReaderA"),
                moduledef=None,
                moduleparameters=[],
                localvariables=[Variable(name="Observed", datatype=ScalarDatatype.INTEGER)],
                submodules=[],
                modulecode=ModuleCode(
                    equationblocks=[
                        Equation(
                            name="ReadSharedA",
                            position=(0.0, 0.0),
                            size=(1.0, 1.0),
                            code=[Assignment(target=_varref("Observed"), value=_varref("SharedValue"))],
                        )
                    ],
                    sequences=[],
                ),
                parametermappings=[],
            ),
            SingleModule(
                header=_hdr("ReaderB"),
                moduledef=None,
                moduleparameters=[],
                localvariables=[Variable(name="Observed", datatype=ScalarDatatype.INTEGER)],
                submodules=[],
                modulecode=ModuleCode(
                    equationblocks=[
                        Equation(
                            name="ReadSharedB",
                            position=(0.0, 0.0),
                            size=(1.0, 1.0),
                            code=[Assignment(target=_varref("Observed"), value=_varref("SharedValue"))],
                        )
                    ],
                    sequences=[],
                ),
                parametermappings=[],
            ),
        ],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp)
    analyzer.run()

    assert not any(issue.kind is IssueKind.HIGH_FAN_IN_OUT and issue.variable is shared for issue in analyzer.issues)


def test_high_fan_in_out_honors_configured_threshold():
    shared = Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER)

    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[shared],
        submodules=[
            SingleModule(
                header=_hdr("ReaderA"),
                moduledef=None,
                moduleparameters=[],
                localvariables=[Variable(name="Observed", datatype=ScalarDatatype.INTEGER)],
                submodules=[],
                modulecode=ModuleCode(
                    equationblocks=[
                        Equation(
                            name="ReadSharedA",
                            position=(0.0, 0.0),
                            size=(1.0, 1.0),
                            code=[Assignment(target=_varref("Observed"), value=_varref("SharedValue"))],
                        )
                    ],
                    sequences=[],
                ),
                parametermappings=[],
            ),
            SingleModule(
                header=_hdr("ReaderB"),
                moduledef=None,
                moduleparameters=[],
                localvariables=[Variable(name="Observed", datatype=ScalarDatatype.INTEGER)],
                submodules=[],
                modulecode=ModuleCode(
                    equationblocks=[
                        Equation(
                            name="ReadSharedB",
                            position=(0.0, 0.0),
                            size=(1.0, 1.0),
                            code=[Assignment(target=_varref("Observed"), value=_varref("SharedValue"))],
                        )
                    ],
                    sequences=[],
                ),
                parametermappings=[],
            ),
        ],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp, config={"analysis": {"fan_in_out_threshold": 2}})
    analyzer.run()

    issues = [
        issue for issue in analyzer.issues if issue.kind is IssueKind.HIGH_FAN_IN_OUT and issue.variable is shared
    ]

    assert len(issues) == 1
    assert "high fan-in with 2 readers" in (issues[0].role or "")


def test_variables_report_summary_includes_write_without_effect_section():
    variable = Variable(name="Stage1", datatype=ScalarDatatype.INTEGER)
    issue = WriteWithoutEffectIssue(
        module_path=["BasePicture", "Worker"],
        variable=variable,
        role="localvariable",
    )

    summary = VariablesReport(basepicture_name="BasePicture", issues=[issue]).summary()

    assert "Write-without-effect variables" in summary
    assert "  - Write-without-effect variables: 1" in summary
    assert "Stage1" in summary


def test_variables_report_summary_includes_hidden_global_coupling_section():
    variable = Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER)
    issue = HiddenGlobalCouplingIssue(
        module_path=["BasePicture"],
        variable=variable,
        role="hidden global coupling across modules: Writer (write), Reader (read)",
    )

    summary = VariablesReport(basepicture_name="BasePicture", issues=[issue]).summary()

    assert "Hidden global coupling" in summary
    assert "SharedValue" in summary


def test_variables_report_summary_includes_high_fan_in_out_section():
    variable = Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER)
    issue = HighFanInOutIssue(
        module_path=["BasePicture"],
        variable=variable,
        role="SharedValue: high fan-in with 3 readers",
    )

    summary = VariablesReport(basepicture_name="BasePicture", issues=[issue]).summary()

    assert "High fan-in or fan-out variables" in summary
    assert "SharedValue" in summary


def test_variables_report_summary_includes_global_scope_minimization_section():
    variable = Variable(name="ConfinedValue", datatype=ScalarDatatype.INTEGER)
    issue = GlobalScopeMinimizationIssue(
        module_path=["BasePicture"],
        variable=variable,
        role="global scope can be reduced to module subtree Worker: Worker, Worker.Nested",
    )

    summary = VariablesReport(basepicture_name="BasePicture", issues=[issue]).summary()

    assert "Global scope minimization candidates" in summary
    assert "ConfinedValue" in summary


def test_variables_report_preserves_retired_mapping_data_without_showing_a_section():
    issue = UnknownParameterTargetIssue(
        module_path=["BasePicture", "Child"],
        role="unknown parameter mapping target 'MissingValue'",
    )

    report = VariablesReport(
        basepicture_name="BasePicture", issues=[issue], visible_kinds=frozenset({IssueKind.UNKNOWN_PARAMETER_TARGET})
    )

    assert report.unknown_parameter_targets == [issue]
    assert "Unknown parameter mapping targets" not in report.summary()


def test_variables_report_summary_lists_all_requested_categories_when_empty():
    report = VariablesReport(
        basepicture_name="BasePicture",
        issues=[],
        visible_kinds=frozenset(ALL_VARIABLE_ANALYSIS_KINDS),
        include_empty_sections=True,
    )

    summary = report.summary()

    assert "Issues: 0" in summary
    assert "Sections:" in summary
    assert "  - Unused variables: 0" in summary
    assert "Unused variables" in summary
    assert "Unused fields in datatypes" in summary
    assert "Read-only but not Const variables" in summary
    assert "Procedure status handling" in summary
    assert "Written but never read variables" in summary
    assert "Global scope minimization candidates" in summary
    assert "Hidden global coupling" in summary
    assert "Unknown parameter mapping targets" not in summary
    assert "String mapping type mismatches" in summary
    assert "Extractable nested record candidates" in summary
    assert "Min/Max mapping name mismatches" in summary
    assert "Magic numbers in code" in summary
    assert "Reset contamination (missing reset writes)" in summary
    assert "Implicit latching (missing matching False writes)" in summary
    assert summary.count("      none") == len(ALL_VARIABLE_ANALYSIS_KINDS)


def test_variables_report_summary_keeps_filtered_empty_output_scoped():
    report = VariablesReport(
        basepicture_name="BasePicture",
        issues=[],
        selected_issue_kinds=frozenset({IssueKind.RESET_CONTAMINATION}),
        visible_kinds=frozenset({IssueKind.RESET_CONTAMINATION}),
        include_empty_sections=True,
    )

    summary = report.summary()

    assert "Issues: 0" in summary
    assert "Selected issue kinds: Reset contamination (missing reset writes)" in summary
    assert "Sections:" not in summary
    assert "  - Reset contamination (missing reset writes): 0" not in summary
    assert "Reset contamination (missing reset writes)" in summary
    assert "      none" in summary
    assert "No reset contamination (missing reset writes) found." not in summary
    assert "No issues found for selected issue kinds" not in summary
    assert "Unused variables" not in summary


def test_variables_report_summary_omits_sections_overview_for_single_visible_kind():
    issue = NeverReadIssue(
        module_path=["BasePicture", "Mixer"],
        variable=Variable(name="Cmd", datatype=ScalarDatatype.BOOLEAN),
        role="localvariable",
    )
    report = VariablesReport(
        basepicture_name="DiluteLib",
        issues=[issue],
        selected_issue_kinds=frozenset({IssueKind.NEVER_READ}),
        visible_kinds=frozenset({IssueKind.NEVER_READ}),
    )

    summary = report.summary()

    assert "Issues: 1" in summary
    assert "Selected issue kinds: Written but never read variables" in summary
    assert "Sections:" not in summary
    assert summary.count("  - Written but never read variables (1):") == 1
    assert "  - Written but never read variables: 1" not in summary
    assert "No written but never read variables found." not in summary


def test_variable_issue_str_formats_datatype_literal_and_role_only_variants():
    datatype_issue = UnusedDatatypeFieldIssue(
        module_path=["BasePicture", "UnitA"],
        datatype_name="Payload",
        field_path="Value",
    )
    literal_issue = MagicNumberIssue(
        module_path=["BasePicture", "UnitA"],
        literal_value=42,
        literal_span=SourceSpan(start=0, end=0, line=9, column=4),
        site="EquationBlock",
    )
    role_issue = UnknownParameterTargetIssue(
        module_path=["BasePicture", "Child"],
        role="missing target",
    )
    variable_issue = ImplicitLatchIssue(
        module_path=["BasePicture", "Step"],
        variable=Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN),
        role="localvariable",
        field_path="State",
        sequence_name="SeqA",
        site="SEQ:SeqA > STEP:One",
    )
    reset_issue = ResetContaminationIssue(
        module_path=["BasePicture", "Step"],
        variable=Variable(name="Flag", datatype=ScalarDatatype.BOOLEAN),
        role="localvariable",
        field_path="State",
        sequence_name="SeqA",
        reset_variable=VariableId("ResetCmd"),
    )
    empty_issue = UnknownParameterTargetIssue(module_path=["BasePicture"])

    assert str(datatype_issue) == "[BasePicture.UnitA] datatype 'Payload'.Value"
    assert str(literal_issue) == "[BasePicture.UnitA] magic number 42"
    assert str(role_issue) == "[BasePicture.Child] missing target"
    assert "'Flag'.State (boolean)" in str(variable_issue)
    assert "seq='SeqA'" in str(variable_issue)
    assert "reset='ResetCmd'" not in str(variable_issue)
    assert "reset='ResetCmd'" in str(reset_issue)
    assert str(empty_issue) == "[BasePicture]"


def test_high_fan_in_out_reports_a_moduletype_local_in_a_library_target():
    shared = Variable(name="Dv", datatype=ScalarDatatype.INTEGER)

    def _reader(name: str) -> SingleModule:
        return SingleModule(
            header=_hdr(name),
            moduledef=None,
            moduleparameters=[],
            localvariables=[Variable(name=f"Seen{name}", datatype=ScalarDatatype.INTEGER)],
            submodules=[],
            modulecode=ModuleCode(
                equationblocks=[
                    Equation(
                        name=f"Read{name}",
                        position=(0.0, 0.0),
                        size=(1.0, 1.0),
                        code=[Assignment(target=_varref(f"Seen{name}"), value=_varref("Dv"))],
                    )
                ],
                sequences=[],
            ),
            parametermappings=[],
        )

    moduletype = ModuleTypeDef(
        name="Lager",
        moduleparameters=[],
        localvariables=[shared],
        submodules=[_reader("ReaderA"), _reader("ReaderB"), _reader("ReaderC")],
        moduledef=None,
        modulecode=None,
    )
    bp = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[moduletype],
        localvariables=[],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("Lager"),
                moduletype_name="Lager",
                parametermappings=[],
            )
        ],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp, analyzed_target_is_library=True)
    analyzer.run()

    issues = [
        issue for issue in analyzer.issues if issue.kind is IssueKind.HIGH_FAN_IN_OUT and issue.variable is shared
    ]
    assert len(issues) == 1
    assert "Dv" in str(issues[0])
    assert "high fan-in with 3 readers" in (issues[0].role or "")
    assert issues[0].module_path == ["Root", "Lager"]


def test_moduletype_fan_in_out_reports_the_instance_with_the_accesses() -> None:
    dv = Variable(name="Dv", datatype=ScalarDatatype.INTEGER)
    typedef = ModuleTypeDef(
        name="Lager",
        moduleparameters=[],
        localvariables=[dv],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    event = AccessEvent(
        kind=AccessKind.READ,
        canonical_path=CanonicalPath(("Root", "B", "C", "Dv", "Field")),
        use_module_path=("Root", "B", "C", "Reader"),
        use_display_path=("Root", "B", "C", "Reader"),
        syntactic_ref="Dv.Field",
    )
    helper: Any = SimpleNamespace(
        bp=SimpleNamespace(
            header=_hdr("Root"),
            moduletype_defs=[typedef],
            localvariables=[],
        ),
        contexts_by_module_path={
            ("Root", "A"): SimpleNamespace(env={"dv": dv}),
            ("Root", "B", "C"): SimpleNamespace(env={"dv": dv}),
        },
        access_graph=SimpleNamespace(by_path_key={("ROOT", "B", "C", "DV", "FIELD"): [event]}),
        _is_from_root_origin=lambda *_args, **_kwargs: True,
    )

    summaries = issue_collection_module._build_moduletype_variable_access_summaries(helper)

    assert len(summaries) == 1
    assert summaries[0][0] == ("Root", "B", "C")


def test_root_global_named_like_a_submodule_is_not_cross_attributed() -> None:
    shared = Variable(name="Worker", datatype=ScalarDatatype.INTEGER)

    def _writer(name: str) -> SingleModule:
        local = Variable(name="Y", datatype=ScalarDatatype.INTEGER)
        return SingleModule(
            header=_hdr(name),
            moduledef=None,
            moduleparameters=[],
            localvariables=[local],
            submodules=[],
            modulecode=ModuleCode(
                equationblocks=[
                    Equation(
                        name=f"Write{name}",
                        position=(0.0, 0.0),
                        size=(1.0, 1.0),
                        code=[Assignment(target=_varref("Y"), value=1)],
                    )
                ],
                sequences=[],
            ),
            parametermappings=[],
        )

    colliding = SingleModule(
        header=_hdr("Worker"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[_writer("C1"), _writer("C2"), _writer("C3")],
        modulecode=None,
        parametermappings=[],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[shared],
        submodules=[colliding],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp)
    analyzer.run()

    kinds = {issue.kind for issue in analyzer.issues if getattr(issue, "variable", None) is shared}
    assert kinds == {IssueKind.UNUSED}


def test_high_fan_in_out_counts_every_moduletype_instance() -> None:
    def _reader(name: str) -> SingleModule:
        seen = Variable(name=f"Seen{name}", datatype=ScalarDatatype.INTEGER)
        return SingleModule(
            header=_hdr(name),
            moduledef=None,
            moduleparameters=[],
            localvariables=[seen],
            submodules=[],
            modulecode=ModuleCode(
                equationblocks=[
                    Equation(
                        name=f"Read{name}",
                        position=(0.0, 0.0),
                        size=(1.0, 1.0),
                        code=[Assignment(target=_varref(f"Seen{name}"), value=_varref("G"))],
                    )
                ],
                sequences=[],
            ),
            parametermappings=[],
        )

    typedef = ModuleTypeDef(
        name="T",
        moduleparameters=[],
        localvariables=[],
        submodules=[_reader("R1"), _reader("R2"), _reader("R3")],
        moduledef=None,
        modulecode=None,
    )
    shared = Variable(name="G", datatype=ScalarDatatype.INTEGER)
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[shared],
        moduletype_defs=[typedef],
        submodules=[
            ModuleTypeInstance(header=_hdr("Inst1"), moduletype_name="T", parametermappings=[]),
            ModuleTypeInstance(header=_hdr("Inst2"), moduletype_name="T", parametermappings=[]),
        ],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp)
    analyzer.run()

    fan_in = [
        issue for issue in analyzer.issues if issue.kind is IssueKind.HIGH_FAN_IN_OUT and issue.variable is shared
    ]
    assert len(fan_in) == 1
    assert "high fan-in with 6 readers" in (fan_in[0].role or "")
    assert not any(
        issue.kind is IssueKind.GLOBAL_SCOPE_MINIMIZATION and issue.variable is shared for issue in analyzer.issues
    )


def test_magic_number_in_a_module_type_is_reported_once_at_the_instance_path() -> None:
    literal_span = SourceSpan(start=0, end=0, line=5, column=5)
    local = Variable(name="Y", datatype=ScalarDatatype.INTEGER)
    typedef = ModuleTypeDef(
        name="T",
        moduleparameters=[],
        localvariables=[local],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Eq",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("Y"), value=IntLiteral(1000, literal_span))],
                )
            ],
            sequences=[],
        ),
    )
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[],
        moduletype_defs=[typedef],
        submodules=[ModuleTypeInstance(header=_hdr("Inst0"), moduletype_name="T", parametermappings=[])],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp)
    analyzer.run()

    magic = [issue for issue in analyzer.issues if issue.kind is IssueKind.MAGIC_NUMBER]
    assert len(magic) == 1
    assert magic[0].module_path == ["Root", "Inst0"]


def test_magic_number_is_still_collected_after_a_diverted_walk() -> None:
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    analyzer = VariablesAnalyzer(bp)
    literal_span = SourceSpan(start=0, end=0, line=5, column=5)

    with analyzer.divert_issue_collection():
        issue_collection_module._add_magic_number_issue(analyzer, ["Root"], 42, literal_span)

    assert not [issue for issue in analyzer.issues if issue.kind is IssueKind.MAGIC_NUMBER]

    issue_collection_module._add_magic_number_issue(analyzer, ["Root"], 42, literal_span)

    magic = [issue for issue in analyzer.issues if issue.kind is IssueKind.MAGIC_NUMBER]
    assert len(magic) == 1
    assert magic[0].literal_value == 42


def test_display_for_prefix_falls_back_when_no_access_starts_with_it() -> None:
    summary = issue_collection_module._RootVariableAccessSummary()
    summary.display_paths[("other",)] = ("Other",)

    assert issue_collection_module._display_for_prefix(summary, ("missing",)) == "missing"


def test_moduletype_summary_ignores_an_event_from_a_different_declaration() -> None:
    declared = Variable(name="Dv", datatype=ScalarDatatype.INTEGER)
    other = Variable(name="Dv", datatype=ScalarDatatype.INTEGER)
    typedef = ModuleTypeDef(
        name="T",
        moduleparameters=[],
        localvariables=[declared, other],
        submodules=[],
        moduledef=None,
        modulecode=None,
    )
    event = AccessEvent(
        kind=AccessKind.READ,
        canonical_path=CanonicalPath(("Root", "B", "Dv")),
        use_module_path=("Root", "B", "Reader"),
        use_display_path=("Root", "B", "Reader"),
        syntactic_ref="Dv",
        declaration_id=id(declared),
    )
    helper: Any = SimpleNamespace(
        bp=SimpleNamespace(header=_hdr("Root"), moduletype_defs=[typedef], localvariables=[]),
        contexts_by_module_path={("Root", "B"): SimpleNamespace(env={"dv": other})},
        access_graph=SimpleNamespace(by_path_key={("ROOT", "B", "DV"): [event]}),
        _is_from_root_origin=lambda *_args, **_kwargs: True,
    )

    assert issue_collection_module._build_moduletype_variable_access_summaries(helper) == []


def test_analyzer_exposes_the_active_typedef_set() -> None:
    analyzer = VariablesAnalyzer(BasePicture(header=_hdr("Root")))

    assert analyzer.analyzing_typedefs == set()


def test_a_root_global_reports_one_design_signal() -> None:
    shared = Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER)

    def _reader(name: str) -> SingleModule:
        seen = Variable(name=f"Seen{name}", datatype=ScalarDatatype.INTEGER)
        return SingleModule(
            header=_hdr(name),
            moduledef=None,
            moduleparameters=[],
            localvariables=[seen],
            submodules=[],
            modulecode=ModuleCode(
                equationblocks=[
                    Equation(
                        name=f"Read{name}",
                        position=(0.0, 0.0),
                        size=(1.0, 1.0),
                        code=[Assignment(target=_varref(f"Seen{name}"), value=_varref("SharedValue"))],
                    )
                ],
                sequences=[],
            ),
            parametermappings=[],
        )

    writer = SingleModule(
        header=_hdr("Writer"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="WriteShared",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("SharedValue"), value=1)],
                )
            ],
            sequences=[],
        ),
        parametermappings=[],
    )
    worker = SingleModule(
        header=_hdr("Worker"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[writer, _reader("A"), _reader("B"), _reader("C")],
        modulecode=None,
        parametermappings=[],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[shared],
        submodules=[worker],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp)
    analyzer.run()

    kinds = {
        issue.kind
        for issue in analyzer.issues
        if getattr(issue, "variable", None) is shared
        and issue.kind
        in {
            IssueKind.GLOBAL_SCOPE_MINIMIZATION,
            IssueKind.HIDDEN_GLOBAL_COUPLING,
            IssueKind.HIGH_FAN_IN_OUT,
        }
    }
    assert kinds == {IssueKind.GLOBAL_SCOPE_MINIMIZATION}


def test_a_root_global_with_only_coupling_reports_coupling() -> None:
    shared = Variable(name="SharedValue", datatype=ScalarDatatype.INTEGER)
    writer = SingleModule(
        header=_hdr("Writer"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="WriteShared",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("SharedValue"), value=1)],
                )
            ],
            sequences=[],
        ),
        parametermappings=[],
    )
    reader = SingleModule(
        header=_hdr("Reader"),
        moduledef=None,
        moduleparameters=[],
        localvariables=[Variable(name="Seen", datatype=ScalarDatatype.INTEGER)],
        submodules=[],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="ReadShared",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("Seen"), value=_varref("SharedValue"))],
                )
            ],
            sequences=[],
        ),
        parametermappings=[],
    )
    bp = BasePicture(
        header=_hdr("Root"),
        localvariables=[shared],
        submodules=[writer, reader],
        modulecode=None,
        moduledef=None,
    )

    analyzer = VariablesAnalyzer(bp)
    analyzer.run()

    kinds = {
        issue.kind
        for issue in analyzer.issues
        if getattr(issue, "variable", None) is shared
        and issue.kind
        in {
            IssueKind.GLOBAL_SCOPE_MINIMIZATION,
            IssueKind.HIDDEN_GLOBAL_COUPLING,
            IssueKind.HIGH_FAN_IN_OUT,
        }
    }
    assert kinds == {IssueKind.HIDDEN_GLOBAL_COUPLING}

# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
import asyncio
import os
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from rich.style import Style
from rich.text import Text
from textual.css.query import NoMatches
from textual.widgets import ListView, Tree
from textual.widgets._tree import TreeNode

from sattlint.application.findings import AnalysisFinding
from sattlint.runs import (
    RunAnalyzerRecord,
    RunFailure,
    RunModuleRecord,
    RunRecord,
    RunSummary,
    RunTargetRecord,
)
from sattlint.runs.finding_keys import finding_acknowledgement_key
from sattlint.ui import _app_textual_results as results_module
from sattlint.ui import _app_textual_settings as settings_module
from sattlint.ui import _app_textual_setup_targets as app_textual_setup_targets_module
from sattlint.ui import _app_textual_widgets as widgets_module
from sattlint.utils.casefolding import identifier_key
from tests.helpers.app_textual_support import (
    MINIMUM_TERMINAL_SIZE,
    isolate_app_config_path,
    isolate_textual_projects,
    make_textual_app,
)

# Re-export the autouse fixtures so pytest registers them for this module.
__all__ = [
    "isolate_app_config_path",
    "isolate_textual_projects",
]

_ORIGINAL_START_RESULTS_LOAD_THREAD = results_module._start_results_load_thread


def _module_roots(
    tree: Tree[results_module._ModuleSelection | None],
) -> list[TreeNode[results_module._ModuleSelection | None]]:
    return [node for node in tree.root.children if node.data is not None]


def _label_text[NodeData](node: TreeNode[NodeData]) -> Text:
    """The node label as Rich text, which is how the Results view sets it."""
    label = node.label
    assert isinstance(label, Text)
    return label


def _selection[NodeData](node: TreeNode[NodeData]) -> results_module._ModuleSelection:
    """The module selection a Results tree node carries."""
    data = node.data
    assert isinstance(data, results_module._ModuleSelection)
    return data


def _results_host(app_instance: SimpleNamespace) -> results_module._ResultsHost:
    """The duck-typed Results double, as the host protocol the helpers take."""
    if not hasattr(app_instance, "_results_warning_lines"):
        app_instance._results_warning_lines = lambda: ()
    if not hasattr(app_instance, "_prune_unreadable_runs_once"):
        app_instance._prune_unreadable_runs_once = lambda: None
    if not hasattr(app_instance, "_project_path"):
        app_instance._project_path = None
    if not hasattr(app_instance, "_current_project_path"):
        app_instance._current_project_path = lambda: results_module._current_project_path(_results_host(app_instance))
    if not hasattr(app_instance, "_results_tree_widget"):
        app_instance._results_tree_widget = None
    if not hasattr(app_instance, "_results_findings_widget"):
        app_instance._results_findings_widget = None
    if not hasattr(app_instance, "_selected_run_record"):
        app_instance._selected_run_record = None
    if not hasattr(app_instance, "_results_navigation"):
        app_instance._results_navigation = None
    if not hasattr(app_instance, "_results_acknowledged"):
        app_instance._results_acknowledged = frozenset()
    if not hasattr(app_instance, "_results_show_empty_analyzers"):
        app_instance._results_show_empty_analyzers = lambda: False
    if not hasattr(app_instance, "_results_run_summaries"):
        app_instance._results_run_summaries = []
    if not hasattr(app_instance, "_refresh_results_runs_list"):
        app_instance._refresh_results_runs_list = lambda summaries=None: None
    if not hasattr(app_instance, "_apply_pending_results_run_selection"):
        app_instance._apply_pending_results_run_selection = lambda: results_module._apply_pending_results_run_selection(
            _results_host(app_instance)
        )
    if not hasattr(app_instance, "call_after_refresh"):
        app_instance.call_after_refresh = lambda callback, *args: False
    return cast(results_module._ResultsHost, app_instance)


def _run_results_load_inline(host: results_module._ResultsHost, request: results_module._ResultsLoadRequest) -> None:
    """Execute a results load synchronously, so tests never poll a thread."""
    results_module._apply_results_load_result(host, results_module._load_results_run(request))


@pytest.fixture(autouse=True)
def _inline_results_load(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(results_module, "_start_results_load_thread", _run_results_load_inline)


def _record() -> RunRecord:
    return RunRecord(
        run_id="r1",
        started_at="s",
        finished_at="f",
        project_tag="Root",
        targets=(
            RunTargetRecord(
                target_name="Root",
                module=RunModuleRecord(
                    name="Lib:Root",
                    kind="SingleModule",
                    children=(
                        RunModuleRecord(
                            name="InlineLager",
                            moduletype_name="InlineLager",
                            children=(
                                RunModuleRecord(
                                    name="L1",
                                    kind="FrameModule",
                                    children=(RunModuleRecord(name="L2", kind="FrameModule"),),
                                ),
                            ),
                        ),
                        RunModuleRecord(name="Empty", kind="SingleModule"),
                    ),
                ),
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=(
                            AnalysisFinding(kind="unused", message="m", module_path=("Root", "InlineLager", "L1")),
                        ),
                    ),
                    RunAnalyzerRecord(key="sfc", name="SFC checks", status="completed"),
                ),
            ),
        ),
    )


def test_module_navigation_includes_project_level_analyzers() -> None:
    record = replace(
        _record(),
        targets=(),
        project_analyzers=(
            RunAnalyzerRecord(
                key="icf",
                name="ICF configuration",
                status="completed",
                findings=(AnalysisFinding(kind="icf.unresolved_path", message="m", module_path=("Prog",)),),
            ),
        ),
    )
    tree = results_module._new_results_tree()

    selection = results_module._populate_module_navigation(tree, record).first_selection

    assert selection is not None
    assert selection.target.target_name == "Configuration"
    assert _label_text(_module_roots(tree)[0]).plain == "Configuration"


def test_module_navigation_merges_single_child_chains_but_keeps_findings_selectable() -> None:
    record = _record()
    tree = results_module._new_results_tree()
    selection = results_module._populate_module_navigation(tree, record).first_selection

    assert selection is not None
    root = _module_roots(tree)[0]
    assert _label_text(root).plain == "Root"
    assert len(root.children) == 1
    intermediate = root.children[0]
    assert _label_text(intermediate).plain == "InlineLager.L1"
    assert _selection(intermediate).path == ("Root", "InlineLager", "L1")
    assert list(intermediate.children) == []

    assert (
        "Variable issues"
        in results_module._module_findings_report(_selection(intermediate), show_empty_analyzers=False).plain
    )
    empty_record = replace(record, targets=(replace(record.targets[0], analyzers=()),))
    assert results_module._populate_module_navigation(tree, empty_record).first_selection is None
    assert _module_roots(tree) == []


def test_module_findings_keep_sites_duplicates_and_details() -> None:
    first = AnalysisFinding(
        kind="unused",
        message="[Root.InlineLager.L1] never read",
        module_path=("Root", "InlineLager", "L1"),
        rule_id="VAR-1",
        data={"site": "EQ:Control", "context": "Spare"},
        explanation="Unused declaration.",
        suggestion="Delete it.",
    )
    record = _record()
    analyzer = replace(record.targets[0].analyzers[0], findings=(first, first))
    record = replace(record, targets=(replace(record.targets[0], analyzers=(analyzer,)),))
    tree = results_module._new_results_tree()
    results_module._populate_module_navigation(tree, record)
    selected_module = _module_roots(tree)[0].children[0]
    report = results_module._module_findings_report(_selection(selected_module), show_empty_analyzers=False)
    assert report.spans
    assert any(span.style == "bold #001ba3" for span in report.spans)
    assert any(span.style == "bold #674600" for span in report.spans)
    report = report.plain
    assert "Variable issues\nUnused variable (2)" in report
    assert "Spare \u00d72" in report
    assert "VAR-1" not in report
    assert "(variables)" not in report
    assert "Equation Control" in report
    assert "never read" not in report
    expanded = results_module._module_findings_report(
        _selection(selected_module), show_empty_analyzers=False, expanded_details=frozenset({0})
    ).plain
    assert "never read" in expanded
    assert "Why it matters:" not in report
    assert "Suggested fix:" not in report
    assert first.explanation is not None
    assert first.suggestion is not None
    assert first.explanation not in report
    assert first.suggestion not in report


def test_module_findings_report_omits_the_source_location() -> None:
    finding = AnalysisFinding(
        kind="unused",
        message="declaration",
        module_path=("Root",),
        file="programs/Demo.s",
        line=12,
        column=4,
        data={"context": "Param", "site": "EQ:Control"},
    )
    target = RunTargetRecord(
        target_name="Root",
        analyzers=(
            RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=(finding,)),
        ),
    )
    selection = results_module._ModuleSelection(target, ("Root",), {})

    report = results_module._module_findings_report(selection, show_empty_analyzers=False).plain

    assert "  Param\n  Equation Control" in report
    assert "programs/Demo.s:12:4" not in report

    expanded = results_module._module_findings_report(
        selection, show_empty_analyzers=False, expanded_details=frozenset({0})
    ).plain
    assert "Location:" not in expanded
    assert "programs/Demo.s:12:4" not in expanded


def test_module_labels_strip_analyzer_kind_suffixes() -> None:
    target = RunTargetRecord(
        target_name="Lib",
        analyzers=(
            RunAnalyzerRecord(
                key="variables",
                name="Variable issues",
                status="completed",
                findings=(
                    AnalysisFinding(
                        kind="unused",
                        message="m",
                        module_path=("BasePicture<BP>", "L1<FM>", "Step<SM>"),
                    ),
                ),
            ),
        ),
    )
    record = RunRecord(run_id="r1", started_at="s", finished_at="f", project_tag="", targets=(target,))
    tree = results_module._new_results_tree()

    results_module._populate_module_navigation(tree, record)

    root = _module_roots(tree)[0]
    assert _label_text(root).plain == "Lib"
    assert [_label_text(child).plain for child in root.children] == ["L1.Step"]


def test_results_report_shows_error_severity_only() -> None:
    findings = (
        AnalysisFinding(kind="dataflow.dead_overwrite", message="error one", module_path=("Root",)),
        AnalysisFinding(kind="unused", message="warning one", module_path=("Root",)),
    )
    target = RunTargetRecord(
        target_name="Root",
        analyzers=(RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=findings),),
    )
    selection = results_module._ModuleSelection(target, ("Root",), {})

    report = results_module._module_findings_report(selection, show_empty_analyzers=False).plain

    assert "[error]" in report
    assert "[warning]" not in report
    assert "[info]" not in report


def test_module_navigation_prunes_empty_subtrees_before_merging_paths() -> None:
    root_module = RunModuleRecord(
        name="Root",
        children=(
            RunModuleRecord(
                name="Parent",
                children=(
                    RunModuleRecord(name="EmptyBranch", children=(RunModuleRecord(name="EmptyLeaf"),)),
                    RunModuleRecord(name="Active", children=(RunModuleRecord(name="Leaf"),)),
                ),
            ),
        ),
    )
    finding = AnalysisFinding(kind="unused", message="unused field", module_path=("root", "parent", "active", "leaf"))
    target = RunTargetRecord(
        target_name="Root",
        module=root_module,
        analyzers=(
            RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=(finding,)),
        ),
    )
    tree = results_module._new_results_tree()
    results_module._populate_module_navigation(
        tree, RunRecord(run_id="r1", started_at="s", finished_at="f", project_tag="Root", targets=(target,))
    )

    branches = list(_module_roots(tree)[0].children)
    assert len(branches) == 1
    assert _label_text(branches[0]).plain == "Parent.Active.Leaf"
    assert list(branches[0].children) == []
    assert (
        "unused field"
        in results_module._module_findings_report(_selection(branches[0]), show_empty_analyzers=False).plain
    )


def test_datatype_field_findings_show_each_field_and_omit_completed_status() -> None:
    findings = tuple(
        AnalysisFinding(
            kind="unused_datatype_field",
            message=f"[BasePicture.DataType:MixStepTextType] datatype 'MixStepTextType'.{field}",
            module_path=("BasePicture", "DataType:MixStepTextType"),
            data={"context": "datatype field"},
        )
        for field in ("DeliveryFail", "NotEmpty", "PrepareMix")
    )
    target = RunTargetRecord(
        target_name="AlphaLib",
        analyzers=(RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=findings),),
    )
    tree = results_module._new_results_tree()
    results_module._populate_module_navigation(
        tree, RunRecord(run_id="r1", started_at="s", finished_at="f", project_tag="", targets=(target,))
    )
    report = results_module._module_findings_report(
        _selection(_module_roots(tree)[0].children[0]), show_empty_analyzers=False
    )
    report = report.plain
    assert report.startswith("Variable issues\nUnused datatype field (3)")
    assert "  DeliveryFail" in report
    assert "  NotEmpty" in report
    assert "  PrepareMix" in report
    assert "datatype 'MixStepTextType'" not in report


def test_read_only_field_label_preserves_field_name() -> None:
    finding = AnalysisFinding(
        kind="field_read_only",
        message="[Root] localvariable 'InletInit'.Plant.Boolean1 (TransferInfoType)",
        data={"context": "InletInit", "variable_name": "InletInit", "field_path": "Plant.Boolean1"},
    )
    assert results_module._context_label(finding) == "InletInit.Plant.Boolean1"
    legacy = replace(finding, data={"context": "InletInit"})
    assert "Plant.Boolean1" in results_module._context_label(legacy)


def test_context_label_includes_variable_name_for_non_field_kinds() -> None:
    finding = AnalysisFinding(
        kind="high_fan_in_out",
        message="[Root] high fan-in",
        data={"variable_name": "PressJ002Dv", "context": "high fan-in with 10 readers"},
    )
    assert results_module._context_label(finding) == "PressJ002Dv: high fan-in with 10 readers"


def test_context_label_returns_variable_name_when_no_context() -> None:
    finding = AnalysisFinding(
        kind="unused",
        message="[Root] unused variable",
        data={"variable_name": "OrphanVar"},
    )
    assert results_module._context_label(finding) == "OrphanVar"


def test_module_navigation_shows_only_invoked_type_and_keeps_its_findings() -> None:
    root = RunModuleRecord(
        name="Lib:BasePicture",
        kind="SingleModule",
        children=(
            RunModuleRecord(
                name="StartMaster",
                kind="FrameModule",
                children=(
                    RunModuleRecord(name="ChangeLog", kind="SingleModule"),
                    RunModuleRecord(
                        name="InlineLager",
                        moduletype_name="InlineLager",
                        children=(
                            RunModuleRecord(
                                name="L1",
                                kind="FrameModule",
                                children=(RunModuleRecord(name="L2", kind="FrameModule"),),
                            ),
                        ),
                    ),
                ),
            ),
        ),
    )
    direct = AnalysisFinding(kind="unused", message="a", module_path=("BasePicture", "InlineLager", "L1", "L2"))
    invoked = AnalysisFinding(
        kind="unused", message="b", module_path=("BasePicture", "StartMaster", "InlineLager", "L1", "L2")
    )
    target = RunTargetRecord(
        target_name="Lib",
        module=root,
        analyzers=(
            RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=(direct, invoked)),
        ),
    )
    record = RunRecord(run_id="r1", started_at="s", finished_at="f", project_tag="", targets=(target,))
    tree = results_module._new_results_tree()
    results_module._populate_module_navigation(tree, record)

    start_master = _module_roots(tree)[0].children[0]
    assert _label_text(start_master).plain == "StartMaster.InlineLager.L1.L2"
    assert len(_module_roots(tree)[0].children) == 1
    inline = start_master
    report = results_module._module_findings_report(_selection(inline), show_empty_analyzers=False)
    assert "  a" in report.plain.splitlines()
    assert "  b" in report.plain.splitlines()

    legacy = replace(record, targets=(replace(target, module=None),))
    results_module._populate_module_navigation(tree, legacy)
    assert [_label_text(child).plain for child in _module_roots(tree)[0].children] == ["StartMaster.InlineLager.L1.L2"]
    assert _selection(_module_roots(tree)[0].children[0]).path == _selection(inline).path


def test_legacy_run_builds_navigation_from_finding_paths() -> None:
    record = replace(
        _record(),
        targets=(
            RunTargetRecord(
                target_name="Root",
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=(AnalysisFinding(kind="unused", message="m", module_path=("Root", "A", "B")),),
                    ),
                ),
            ),
        ),
    )
    tree = results_module._new_results_tree()
    results_module._populate_module_navigation(tree, record)
    root = _module_roots(tree)[0]
    assert _label_text(root).plain == "Root"
    assert _selection(root.children[0]).path == ("Root", "A", "B")

    assert "Variable issues" in results_module._module_findings_report(
        _selection(root.children[0]), show_empty_analyzers=False
    )


def test_show_empty_analyzers_only_at_target_root() -> None:
    record = _record()
    tree = results_module._new_results_tree()
    selection = results_module._populate_module_navigation(tree, record).first_selection
    assert selection is not None
    assert results_module._module_findings_report(selection, show_empty_analyzers=True).plain == (
        "SFC checks\n  No findings"
    )
    empty_selection = results_module._ModuleSelection(record.targets[0], ("Root", "Empty"), {})
    assert (
        results_module._module_findings_report(empty_selection, show_empty_analyzers=True).plain
        == "No findings for this module"
    )


def test_findings_rich_formatting_preserves_literal_brackets() -> None:
    finding = AnalysisFinding(
        kind="unused",
        message="[Root] expression is unused",
        module_path=("Root",),
        data={"context": "Values[Index] [bold]literal[/bold]"},
    )
    target = RunTargetRecord(
        target_name="Root",
        analyzers=(
            RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=(finding,)),
        ),
    )
    selection = results_module._ModuleSelection(target, ("Root",), {})

    report = results_module._module_findings_report(selection, show_empty_analyzers=False)

    assert "Values[Index] [bold]literal[/bold]" in report.plain


def test_finding_locations_use_readable_names_without_losing_branches() -> None:
    assert (
        results_module._readable_site("SQ:PhaseSequence > STEP:Stop:ENTER") == "PhaseSequence \u203a Stop \u203a Enter"
    )
    assert (
        results_module._readable_site("SQ:Run > ALT:BRANCH:0 > TRANS:Ready")
        == "Run \u203a Alternative 1 \u203a Transition Ready"
    )
    assert results_module._readable_site("PAR:BRANCH:1") == "Parallel branch 2"
    assert results_module._readable_site("Custom site") == "Custom site"


def test_finding_details_preserve_previous_writes_and_mapping_endpoints() -> None:
    finding = AnalysisFinding(
        kind="unused",
        message="Spare is unused",
        data={
            "context": "Spare",
            "previous_sites": ["SQ:Run > STEP:Start:ENTER"],
            "target_display_name": "Target.Field",
            "source_display_name": "Source.Field",
        },
    )
    assert results_module._finding_details(finding) == [
        "Previous write: Run \u203a Start \u203a Enter",
        "Target: Target.Field",
        "Source: Source.Field",
    ]


def test_generic_finding_context_does_not_repeat_category() -> None:
    finding = AnalysisFinding(
        kind="min_max_mapping_mismatch",
        message="[Root] maximum mapped to minimum",
        data={"context": "Min/Max mapping mismatch"},
    )

    assert results_module._finding_label(finding) == "maximum mapped to minimum"
    assert results_module._finding_details(finding) == []


def _settings_app(cfg: object) -> SimpleNamespace:
    seen_messages: list[str] = []
    app_instance = SimpleNamespace(_cfg=cfg, _dirty=False, _active_request=None, _active_view="settings")
    app_instance._write_output = lambda text: seen_messages.append(str(text))
    app_instance._report_error = lambda title, message: seen_messages.append(str(message))
    app_instance._mark_settings_changed = lambda message: seen_messages.append(str(message))
    app_instance._refresh_summary = lambda: None
    app_instance._refresh_view = lambda: None
    app_instance._refresh_shell_state = lambda: None
    app_instance._set_active_action = lambda _action_id: None
    app_instance._schedule_ui_coroutine = lambda _fn, *, fallback_fn=None: fallback_fn() if fallback_fn else None
    app_instance._seen_messages = seen_messages
    return app_instance


def _settings_host(app_instance: SimpleNamespace) -> settings_module._SettingsHost:
    """The duck-typed settings double, as the host protocol the helpers take."""
    return cast(settings_module._SettingsHost, app_instance)


def test_toggle_app_section_flag_updates_nested_config() -> None:
    cfg = {"run_history": {"enabled": True, "limit": 50}}
    app_instance = _settings_app(cfg)

    settings_module._toggle_app_section_flag(
        _settings_host(app_instance), "run_history", "enabled", label="run history"
    )

    assert cfg["run_history"]["enabled"] is False


def test_toggle_app_debug_updates_config() -> None:
    cfg = {"debug": False}
    app_instance = _settings_app(cfg)

    settings_module._toggle_app_debug(_settings_host(app_instance))

    assert cfg["debug"] is True


def test_prompt_app_int_applies_valid_response() -> None:
    cfg = {"output": {"retention_lines": 4000}}
    app_instance = _settings_app(cfg)

    def _fake_present(request: object, on_response_fn: Callable[[object], object] | None = None) -> None:
        assert on_response_fn is not None
        on_response_fn("8000")

    app_instance.present_request = _fake_present

    settings_module._prompt_app_int(_settings_host(app_instance), "output", "retention_lines", label="retention")

    assert cfg["output"]["retention_lines"] == 8000


def test_prompt_app_int_rejects_invalid_response() -> None:
    cfg = {"output": {"retention_lines": 4000}}
    app_instance = _settings_app(cfg)

    def _fake_present(request: object, on_response_fn: Callable[[object], object] | None = None) -> None:
        assert on_response_fn is not None
        on_response_fn("nope")

    app_instance.present_request = _fake_present

    settings_module._prompt_app_int(_settings_host(app_instance), "output", "retention_lines", label="retention")

    assert cfg["output"]["retention_lines"] == 4000
    assert any("positive integer" in message for message in app_instance._seen_messages)


def _tree_render_app(messages: list[str]) -> SimpleNamespace:
    findings_report = SimpleNamespace(
        display=True,
        update=lambda *_args, **_kwargs: None,
        set_selection=lambda *_args, **_kwargs: None,
    )
    app_instance = SimpleNamespace(
        _project_path=None,
        _selected_run_record=None,
        _results_tree_widget=results_module._new_results_tree(),
        _results_tree_render_key=None,
        _results_tree_run_id=None,
        _results_pending_run_id=None,
        _results_findings_widget=findings_report,
        _results_show_empty_analyzers_flag=False,
        _results_navigation=None,
        _results_acknowledged=frozenset(),
        _selected_results_module=None,
    )
    app_instance._write_output = lambda text: messages.append(str(text))
    app_instance._report_error = lambda title, message: messages.append(str(message))
    app_instance._refresh_shell_state = lambda: None
    app_instance._results_show_empty_analyzers = lambda: False
    app_instance.call_later = lambda *_args, **_kwargs: None
    return app_instance


def _run_record(run_id: str) -> RunRecord:
    return RunRecord(
        run_id=run_id,
        started_at="2026-09-06T10:00:00Z",
        finished_at="2026-09-06T10:05:00Z",
        project_tag="RootProgram",
    )


def test_large_run_paints_a_loading_line_before_the_record_is_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    states: list[dict[str, object]] = []
    requests: list[results_module._ResultsLoadRequest] = []
    loaded: list[str] = []
    monkeypatch.setattr(
        results_module, "_set_results_pane_empty_states", lambda *_args, **kwargs: states.append(kwargs)
    )
    monkeypatch.setattr(results_module, "_start_results_load_thread", lambda _host, request: requests.append(request))
    monkeypatch.setattr(results_module, "load_run", lambda run_id: loaded.append(run_id) or None)
    app_instance = _tree_render_app([])

    results_module._start_results_run_selection(_results_host(app_instance), "r1")

    assert [request.run_id for request in requests] == ["r1"]
    assert loaded == []
    assert states
    assert states[0]["tree_text"] == results_module._RESULTS_LOADING
    assert states[0]["findings_text"] == results_module._RESULTS_LOADING
    assert states[0]["hide_panes"] is True


def test_matching_generation_applies_the_loaded_run() -> None:
    host = _tree_render_app([])
    state = results_module._results_load_state(_results_host(host))
    record = _run_record("r1")
    prepared = results_module._prepare_module_navigation(record)
    request = results_module._ResultsLoadRequest(
        generation=1,
        run_id=record.run_id,
        project_key="",
        warnings=(),
        show_empty=False,
    )
    state.generation = 1
    state.pending_run_id = record.run_id

    results_module._apply_results_load_result(
        _results_host(host), results_module._ResultsLoadResult(request, record, prepared, None)
    )

    assert host._selected_run_record is record
    assert state.pending_run_id is None
    assert state.cache is not None
    assert state.cache.record is record


def test_stale_generation_is_ignored() -> None:
    host = _tree_render_app([])
    state = results_module._results_load_state(_results_host(host))
    record = _run_record("r1")
    prepared = results_module._prepare_module_navigation(record)
    request = results_module._ResultsLoadRequest(
        generation=1,
        run_id=record.run_id,
        project_key="",
        warnings=(),
        show_empty=False,
    )
    state.generation = 2
    state.pending_run_id = record.run_id

    results_module._apply_results_load_result(
        _results_host(host), results_module._ResultsLoadResult(request, record, prepared, None)
    )

    assert host._selected_run_record is None
    assert state.pending_run_id == record.run_id
    assert state.cache is None


def test_project_change_bumps_the_generation_and_discards_the_result() -> None:
    host = _tree_render_app([])
    host._project_path = Path("/p/a.slproj")
    state = results_module._results_load_state(_results_host(host))
    state.project_key = results_module._results_project_key(_results_host(host))
    record = _run_record("r1")
    prepared = results_module._prepare_module_navigation(record)
    request = results_module._ResultsLoadRequest(
        generation=state.generation,
        run_id=record.run_id,
        project_key=state.project_key,
        warnings=(),
        show_empty=False,
    )
    state.pending_run_id = record.run_id

    host._project_path = Path("/p/b.slproj")
    results_module._sync_results_project_generation(_results_host(host))
    generation = state.generation

    results_module._apply_results_load_result(
        _results_host(host), results_module._ResultsLoadResult(request, record, prepared, None)
    )

    assert generation == request.generation + 1
    assert host._selected_run_record is None
    assert state.pending_run_id is None


def test_load_failure_keeps_the_previous_tree_and_reports_the_error() -> None:
    messages: list[str] = []
    host = _tree_render_app(messages)
    previous = _run_record("previous")
    host._selected_run_record = previous
    host._results_selected_run_id = "broken"
    host._results_tree_render_key = results_module._results_render_key(previous, ())
    tree = host._results_tree_widget
    assert tree is not None
    tree.root.add("previous tree content")
    state = results_module._results_load_state(_results_host(host))
    request = results_module._ResultsLoadRequest(
        generation=0,
        run_id="broken",
        project_key="",
        warnings=(),
        show_empty=False,
    )
    state.generation = 0
    state.pending_run_id = "broken"

    results_module._apply_results_load_result(
        _results_host(host), results_module._ResultsLoadResult(request, None, None, "That run could not be loaded.")
    )

    assert host._selected_run_record is previous
    assert host._results_selected_run_id == previous.run_id
    assert [str(node.label) for node in tree.root.children] == ["previous tree content"]
    assert tree.display is True
    assert messages == ["That run could not be loaded."]
    assert state.pending_run_id is None


def test_one_entry_cache_prevents_a_second_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    host = _tree_render_app([])
    loaded: list[str] = []
    monkeypatch.setattr(results_module, "load_run", lambda run_id: loaded.append(run_id) or _run_record(run_id))
    monkeypatch.setattr(results_module, "load_run_acknowledgements", lambda _run_id: frozenset())

    results_module._start_results_run_selection(_results_host(host), "r1")
    results_module._start_results_run_selection(_results_host(host), "r1")

    assert loaded == ["r1"]
    assert host._selected_run_record is not None
    assert host._selected_run_record.run_id == "r1"


def test_quick_selection_supersedes_an_in_flight_load(monkeypatch: pytest.MonkeyPatch) -> None:
    host = _tree_render_app([])
    requests: list[results_module._ResultsLoadRequest] = []
    deferred: list[Callable[[], object]] = []
    monkeypatch.setattr(results_module, "_start_results_load_thread", lambda _host, request: requests.append(request))
    monkeypatch.setattr(results_module, "load_run", lambda run_id: _run_record(run_id))
    monkeypatch.setattr(results_module, "load_run_acknowledgements", lambda _run_id: frozenset())
    host.call_after_refresh = lambda callback: deferred.append(callback)

    results_module._start_results_run_selection(_results_host(host), "r1")
    results_module._request_results_run_selection(_results_host(host), "r2")
    for callback in deferred:
        callback()

    assert [request.run_id for request in requests] == ["r1", "r2"]

    results_module._apply_results_load_result(_results_host(host), results_module._load_results_run(requests[0]))
    assert host._selected_run_record is None

    results_module._apply_results_load_result(_results_host(host), results_module._load_results_run(requests[1]))
    assert host._selected_run_record is not None
    assert host._selected_run_record.run_id == "r2"


def _batched_record(branches: int = 60, leaves: int = 4) -> RunRecord:
    children = tuple(
        RunModuleRecord(
            name=f"Branch{index}",
            children=tuple(RunModuleRecord(name=f"Leaf{leaf}") for leaf in range(leaves)),
        )
        for index in range(branches)
    )
    findings = tuple(
        AnalysisFinding(
            kind="unused",
            message="m",
            module_path=("Root", f"Branch{index}", f"Leaf{leaf}"),
        )
        for index in range(branches)
        for leaf in range(leaves)
    )
    target = RunTargetRecord(
        target_name="Root",
        module=RunModuleRecord(name="Root", children=children),
        analyzers=(RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=findings),),
    )
    return RunRecord(run_id="batched", started_at="s", finished_at="f", project_tag="Root", targets=(target,))


def _tree_shape(tree: Tree[results_module._ResultsNodeData]) -> list[tuple[str, str, tuple[str, ...] | None]]:
    shape: list[tuple[str, str, tuple[str, ...] | None]] = []

    def _walk(node: TreeNode[results_module._ResultsNodeData]) -> None:
        label = node.label
        text = label.plain if isinstance(label, Text) else str(label)
        data = node.data
        path = data.path if isinstance(data, results_module._ModuleSelection) else None
        shape.append((text, text, path))
        for child in node.children:
            _walk(child)

    _walk(tree.root)
    return shape


def test_batched_mount_reaches_the_same_tree_as_the_single_batch_path() -> None:
    record = _batched_record()
    prepared = results_module._prepare_module_navigation(record)
    single_tree = results_module._new_results_tree()
    single = results_module._mount_prepared_navigation(single_tree, prepared)

    host = _tree_render_app([])
    batched_tree = results_module._new_results_tree()
    deferred: list[Callable[[], object]] = []
    host.call_later = lambda callback, *_args, **_kwargs: deferred.append(callback)
    builder = results_module._ResultsTreeBuilder(_results_host(host), batched_tree, prepared)
    builder.start()
    while deferred:
        callback = deferred.pop(0)
        callback()

    assert builder.finished is True
    assert _tree_shape(batched_tree) == _tree_shape(single_tree)
    assert builder.navigation.first_selection is not None
    assert single.first_selection is not None
    assert builder.navigation.first_selection.path == single.first_selection.path
    assert host._selected_results_module is not None
    assert host._selected_results_module.path == single.first_selection.path


def test_batched_mount_can_be_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    record = _batched_record()
    prepared = results_module._prepare_module_navigation(record)
    host = _tree_render_app([])
    tree = results_module._new_results_tree()
    deferred: list[Callable[[], object]] = []
    host.call_later = lambda callback, *_args, **_kwargs: deferred.append(callback)
    builder = results_module._ResultsTreeBuilder(_results_host(host), tree, prepared)
    builder.start()
    builder.cancel()
    while deferred:
        deferred.pop(0)()

    assert builder.finished is False
    assert list(tree.root.children) == []


def test_mount_batch_respects_the_time_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    record = _batched_record()
    prepared = results_module._prepare_module_navigation(record)
    host = _tree_render_app([])
    tree = results_module._new_results_tree()
    deferred: list[Callable[[], object]] = []
    host.call_later = lambda callback, *_args, **_kwargs: deferred.append(callback)
    times = iter((0.0, 1.0))
    monkeypatch.setattr(results_module.time, "monotonic", lambda: next(times, 1.0))
    builder = results_module._ResultsTreeBuilder(_results_host(host), tree, prepared)

    builder.start()
    assert len(deferred) == 1
    deferred.pop(0)()

    # The first batch stops after one node because the second clock read is
    # already past the batch budget, and schedules the next batch.
    assert builder.finished is False
    assert len(tree.root.children) == 1
    assert len(deferred) == 1
    builder.cancel()


def test_prepared_model_is_skipped_when_show_empty_changed() -> None:
    record = _batched_record(branches=1, leaves=1)
    prepared = results_module._prepare_module_navigation(record, show_empty=False)
    host = _tree_render_app([])
    captured: list[results_module._ReportModel | None] = []
    findings_report = host._results_findings_widget
    assert findings_report is not None
    findings_report.set_selection = lambda *_args, prepared_model=None, **_kwargs: captured.append(prepared_model)
    host._results_show_empty_analyzers = lambda: True

    results_module._finish_prepared_mount(_results_host(host), results_module._ModuleNavigation(), prepared)

    assert captured == [None]


def test_results_load_state_is_created_once() -> None:
    host = SimpleNamespace()

    first = results_module._results_load_state(_results_host(host))
    second = results_module._results_load_state(_results_host(host))

    assert first is second
    assert host._results_load_state is first


def test_results_load_worker_applies_the_result_on_the_ui_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    host = _tree_render_app([])
    record = _run_record("r1")
    prepared = results_module._prepare_module_navigation(record)
    monkeypatch.setattr(results_module, "load_run", lambda _run_id: record)
    monkeypatch.setattr(results_module, "load_run_acknowledgements", lambda _run_id: frozenset())
    calls: list[Callable[[], object]] = []
    host.call_from_thread = lambda callback, *args: calls.append(lambda: callback(*args))
    host._quitting = False
    state = results_module._results_load_state(_results_host(host))
    state.generation = 3
    state.pending_run_id = record.run_id
    request = results_module._ResultsLoadRequest(
        generation=3,
        run_id=record.run_id,
        project_key="",
        warnings=(),
        show_empty=False,
    )
    monkeypatch.setattr(
        results_module,
        "_prepare_module_navigation",
        lambda *_args, **_kwargs: prepared,
    )

    results_module._results_load_worker(_results_host(host), request)
    assert len(calls) == 1
    calls[0]()

    assert host._selected_run_record is record


def test_call_results_on_ui_drops_callbacks_after_quit_and_loop_errors() -> None:
    called: list[str] = []
    quitting = SimpleNamespace(_quitting=True, call_from_thread=lambda *_args: called.append("marshalled"))

    results_module._call_results_on_ui(_results_host(quitting), lambda: called.append("callback"))

    assert called == []

    def _raise(*_args: object) -> None:
        raise RuntimeError("loop closed")

    stopped = SimpleNamespace(_quitting=False, call_from_thread=_raise)

    results_module._call_results_on_ui(_results_host(stopped), lambda: None)


def test_start_results_load_thread_starts_a_daemon_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    host = _tree_render_app([])
    started: list[tuple[object, tuple[object, ...], str, bool]] = []

    class _FakeThread:
        def __init__(self, *, target: object, args: tuple[object, ...], name: str, daemon: bool) -> None:
            started.append((target, args, name, daemon))

        def start(self) -> None:
            return

    monkeypatch.setattr(results_module.threading, "Thread", _FakeThread)
    monkeypatch.setattr(results_module, "_start_results_load_thread", _ORIGINAL_START_RESULTS_LOAD_THREAD)
    request = results_module._ResultsLoadRequest(
        generation=0, run_id="r1", project_key="", warnings=(), show_empty=False
    )

    results_module._start_results_load_thread(_results_host(host), request)

    [target, args, name, daemon] = started[0]
    assert target is results_module._results_load_worker
    assert args == (host, request)
    assert name == "sattlint-results-load-r1"
    assert daemon is True


def test_load_results_run_reports_a_prepare_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(results_module, "load_run", lambda _run_id: _run_record("r1"))
    monkeypatch.setattr(results_module, "load_run_acknowledgements", lambda _run_id: frozenset())

    def _fail(*_args: object, **_kwargs: object) -> results_module._PreparedNavigation:
        raise RuntimeError("bad record")

    monkeypatch.setattr(results_module, "_prepare_module_navigation", _fail)
    request = results_module._ResultsLoadRequest(
        generation=0, run_id="r1", project_key="", warnings=(), show_empty=False
    )

    result = results_module._load_results_run(request)

    assert result.record is None
    assert result.prepared is None
    assert result.error == results_module._RESULTS_LOAD_ERROR


def test_cancel_results_on_unmount_discards_pending_state() -> None:
    host = _tree_render_app([])
    state = results_module._results_load_state(_results_host(host))
    state.generation = 2
    state.pending_run_id = "r1"

    results_module._cancel_results_on_unmount(_results_host(host))

    assert state.generation == 3
    assert state.pending_run_id is None


def test_cancel_results_tree_builder_cancels_the_active_builder() -> None:
    host = _tree_render_app([])
    prepared = results_module._prepare_module_navigation(_batched_record())
    builder = results_module._ResultsTreeBuilder(_results_host(host), results_module._new_results_tree(), prepared)
    state = results_module._results_load_state(_results_host(host))
    state.builder = builder

    results_module._cancel_results_tree_builder(_results_host(host))

    assert state.builder is None
    assert builder.finished is False


def test_restore_results_after_failed_load_without_panes() -> None:
    host = SimpleNamespace(_selected_run_record=_run_record("previous"))

    results_module._restore_results_after_failed_load(_results_host(host))

    assert host._selected_run_record is not None


def test_apply_result_ignores_a_different_pending_run() -> None:
    host = _tree_render_app([])
    state = results_module._results_load_state(_results_host(host))
    state.generation = 1
    state.pending_run_id = "r2"
    record = _run_record("r1")
    request = results_module._ResultsLoadRequest(
        generation=1,
        run_id=record.run_id,
        project_key="",
        warnings=(),
        show_empty=False,
    )

    results_module._apply_results_load_result(
        _results_host(host),
        results_module._ResultsLoadResult(request, record, results_module._prepare_module_navigation(record), None),
    )

    assert host._selected_run_record is None
    assert state.pending_run_id == "r2"


def test_apply_result_ignores_a_changed_project_before_the_generation_sync() -> None:
    host = _tree_render_app([])
    host._project_path = Path("/p/a.slproj")
    state = results_module._results_load_state(_results_host(host))
    state.generation = 1
    state.pending_run_id = "r1"
    record = _run_record("r1")
    request = results_module._ResultsLoadRequest(
        generation=1,
        run_id=record.run_id,
        project_key=results_module._results_project_key(_results_host(host)),
        warnings=(),
        show_empty=False,
    )
    host._project_path = Path("/p/b.slproj")

    results_module._apply_results_load_result(
        _results_host(host),
        results_module._ResultsLoadResult(request, record, results_module._prepare_module_navigation(record), None),
    )

    assert host._selected_run_record is None
    assert state.pending_run_id == "r1"


def test_finish_prepared_mount_without_a_selection_updates_the_findings_pane() -> None:
    host = _tree_render_app([])
    updated: list[str] = []
    findings_report = host._results_findings_widget
    assert findings_report is not None
    findings_report.update = lambda text: updated.append(str(text))
    prepared = results_module._prepare_module_navigation(_run_record("r1"))

    results_module._finish_prepared_mount(_results_host(host), results_module._ModuleNavigation(), prepared)

    assert prepared.first_selection is None
    assert updated == [results_module._NO_FINDINGS_IN_RUN]


def test_finish_prepared_mount_without_a_selection_or_findings_pane() -> None:
    host = SimpleNamespace(_results_findings_widget=None, _results_tree_run_id=None)
    host._refresh_shell_state = lambda: None
    host._results_show_empty_analyzers = lambda: False
    prepared = results_module._prepare_module_navigation(_run_record("r1"))

    results_module._finish_prepared_mount(_results_host(host), results_module._ModuleNavigation(), prepared)

    assert prepared.first_selection is None


def test_request_results_run_selection_skips_an_in_flight_run() -> None:
    deferred: list[Callable[[], object]] = []
    host = _tree_render_app([])
    host.call_after_refresh = lambda callback: deferred.append(callback)
    state = results_module._results_load_state(_results_host(host))
    state.pending_run_id = "r2"

    results_module._request_results_run_selection(_results_host(host), "r2")

    assert deferred == []


def test_refresh_results_view_keeps_an_in_flight_run(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[results_module._ResultsLoadRequest] = []
    monkeypatch.setattr(results_module, "_start_results_load_thread", lambda _host, request: requests.append(request))
    summary = RunSummary.from_record(_run_record("r1"))
    host = _tree_render_app([])
    host._results_run_summaries = [summary]
    state = results_module._results_load_state(_results_host(host))
    state.pending_run_id = summary.run_id

    results_module._refresh_results_view(_results_host(host))

    assert requests == []
    assert host._selected_run_record is None


def test_results_tree_does_not_write_a_transient_hint_to_the_run_log(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    messages: list[str] = []
    prepared: list[str] = []
    app_instance = _tree_render_app(messages)
    original_prepare = results_module._prepare_module_navigation

    def record_prepared(
        record: RunRecord,
        *,
        acknowledged: frozenset[str] = frozenset(),
        warnings: Sequence[str] = (),
        show_empty: bool = False,
    ) -> results_module._PreparedNavigation:
        prepared.append(record.run_id)
        return original_prepare(
            record,
            acknowledged=acknowledged,
            warnings=warnings,
            show_empty=show_empty,
        )

    monkeypatch.setattr(results_module, "_prepare_module_navigation", record_prepared)

    results_module._render_results_tree(_results_host(app_instance), _run_record("r1"))

    assert prepared == ["r1"]
    assert messages == []

    results_module._render_results_tree(_results_host(app_instance), _run_record("r1"))

    assert prepared == ["r1"]
    assert messages == []

    results_module._render_results_tree(_results_host(app_instance), _run_record("r2"))

    assert prepared == ["r1", "r2"]
    assert messages == []


def test_results_highlight_defers_and_coalesces_run_loads(monkeypatch: pytest.MonkeyPatch) -> None:
    summaries = [SimpleNamespace(run_id="r1"), SimpleNamespace(run_id="r2")]
    deferred: list[Callable[[], object]] = []
    loaded: list[str] = []
    app_instance = _tree_render_app([])
    app_instance._results_run_summaries = summaries
    app_instance.call_after_refresh = lambda callback: deferred.append(callback)
    app_instance._refresh_results_runs_list = lambda summaries=None: None
    app_instance._apply_pending_results_run_selection = lambda: results_module._apply_pending_results_run_selection(
        _results_host(app_instance)
    )
    app_instance._request_results_run_selection = lambda run_id: results_module._request_results_run_selection(
        _results_host(app_instance), run_id
    )
    monkeypatch.setattr(
        results_module,
        "load_run",
        lambda run_id: loaded.append(run_id) or _run_record(run_id),
    )
    monkeypatch.setattr(results_module, "load_run_acknowledgements", lambda _run_id: frozenset())

    setup_host = cast(app_textual_setup_targets_module._SetupTargetsHost, app_instance)
    for index in (0, 1):
        app_textual_setup_targets_module.on_results_runs_list_highlighted(
            setup_host,
            cast(ListView.Highlighted, SimpleNamespace(list_view=SimpleNamespace(index=index))),
        )

    assert loaded == []
    assert len(deferred) == 2

    for callback in deferred:
        callback()

    assert loaded == ["r2"]
    assert app_instance._selected_run_record is not None
    assert app_instance._selected_run_record.run_id == "r2"


def test_delete_selected_run_asks_before_removing_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[str] = []
    deleted: list[str] = []
    refreshed: list[list[object]] = []
    pushed: list[tuple[object, Callable[[object], object] | None]] = []
    app_instance = SimpleNamespace(
        _selected_run_record=_run_record("r1"),
        _active_request=None,
        _results_run_summaries=[],
        _selected_results_module=None,
        _results_tree_run_id=None,
        _results_tree_render_key=None,
        _results_tree_widget=None,
        _results_findings_widget=None,
        _results_acknowledged=frozenset(),
        _results_navigation=None,
    )
    app_instance._write_output = lambda text: messages.append(str(text))
    app_instance.set_status = lambda message, level="info": messages.append(str(message))
    app_instance._refresh_shell_state = lambda: None
    app_instance._render_selected_run = lambda: None
    app_instance._refresh_results_runs_list = lambda summaries=None: refreshed.append(list(summaries or []))

    def _push_screen(screen: object, callback: Callable[[object], object] | None = None) -> None:
        pushed.append((screen, callback))

    app_instance.push_screen = _push_screen
    monkeypatch.setattr(
        results_module,
        "delete_run",
        lambda run_id: deleted.append(run_id) or True,
    )

    results_module._delete_selected_run(_results_host(app_instance))

    assert deleted == []
    assert len(pushed) == 1
    screen, callback = pushed[0]
    assert isinstance(screen, widgets_module._ConfirmScreenImpl)
    assert screen._confirm_title == "Delete run"
    assert "cannot be undone" in screen._confirm_message
    assert callback is not None

    callback(False)

    assert deleted == []
    assert messages == ["Delete canceled."]
    assert app_instance._selected_run_record is not None

    callback(True)

    assert deleted == ["r1"]
    assert app_instance._selected_run_record is None
    assert messages[-1] == "Deleted run 2026-09-06 10:05:00."
    assert refreshed == [[]]


def test_delete_run_modal_keeps_results_behind_it_and_escape_cancels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = Path("/p/a.slproj")
    first = _project_record("modal-run-1", str(project_path), finished_at="2026-09-06T10:05:00Z")
    summaries = (RunSummary.from_record(first),)
    deleted: list[str] = []

    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = project_path
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: summaries)
        monkeypatch.setattr(results_module, "load_run", lambda run_id: first if run_id == first.run_id else None)
        monkeypatch.setattr(results_module, "delete_run", lambda run_id: deleted.append(run_id) or True)

        async with app_instance.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()
            assert app_instance._active_view == "results"
            assert app_instance.query_one("#results-browser").has_class("is-hidden") is False

            app_instance._delete_selected_run()
            await pilot.pause()

            assert isinstance(app_instance.screen, widgets_module._ConfirmScreenImpl)
            # The modal floats over the Results view; the view is not replaced.
            assert app_instance.query_one("#results-browser").has_class("is-hidden") is False
            assert app_instance._selected_run_record is not None
            assert app_instance._selected_run_record.run_id == first.run_id

            await pilot.press("escape")
            await pilot.pause()

            assert len(app_instance.screen_stack) == 1
            assert deleted == []
            assert app_instance._active_view == "results"
            assert app_instance._selected_run_record is not None
            assert app_instance._selected_run_record.run_id == first.run_id

    asyncio.run(_run())


def test_delete_run_modal_yes_removes_the_run_and_selects_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = Path("/p/a.slproj")
    first = _project_record("modal-run-1", str(project_path), finished_at="2026-09-06T10:05:00Z")
    second = _project_record("modal-run-2", str(project_path), finished_at="2026-09-06T11:05:00Z")
    summaries = (RunSummary.from_record(first), RunSummary.from_record(second))
    records = {first.run_id: first, second.run_id: second}
    deleted: list[str] = []

    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = project_path
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: summaries)
        monkeypatch.setattr(results_module, "load_run", lambda run_id: records.get(run_id))
        monkeypatch.setattr(results_module, "delete_run", lambda run_id: deleted.append(run_id) or True)

        async with app_instance.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()
            assert app_instance._selected_run_record is not None
            assert app_instance._selected_run_record.run_id == first.run_id

            app_instance._delete_selected_run()
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()

            assert deleted == [first.run_id]
            assert len(app_instance.screen_stack) == 1
            assert app_instance._active_view == "results"
            assert app_instance._selected_run_record is not None
            assert app_instance._selected_run_record.run_id == second.run_id
            runs_list = app_instance.query_one("#results-runs-list", ListView)
            assert len(runs_list.children) == 1
            assert [summary.run_id for summary in app_instance._results_run_summaries] == [second.run_id]

    asyncio.run(_run())


def test_results_no_project_shows_empty_state_in_the_detail_panes() -> None:
    async def _run() -> None:
        app_instance = make_textual_app(project=False)

        async with app_instance.run_test(size=(120, 40)) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()

            tree_empty = app_instance.query_one("#results-tree-host .results-empty-state")
            findings_empty = app_instance.query_one("#results-findings-host .results-empty-state")
            assert str(getattr(tree_empty, "renderable", "")) == results_module._RESULTS_NO_PROJECT
            assert str(getattr(findings_empty, "renderable", "")) == results_module._RESULTS_NO_PROJECT
            results_item = next(iter(app_instance.query_one("#results-runs-list").children))
            results_notice = str(next(iter(results_item.children)).renderable)
            assert "No configuration is open" in results_notice

    asyncio.run(_run())


def test_results_no_runs_empty_state_is_visible_at_the_minimum_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = Path("/p/a.slproj")
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: ())

        async with app_instance.run_test(size=(120, 40)) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()

            for selector, text in (
                ("#results-runs-col .results-empty-state", results_module._RESULTS_NO_RUNS),
                ("#results-tree-host .results-empty-state", results_module._RESULTS_SELECT_RUN),
                ("#results-findings-host .results-empty-state", results_module._RESULTS_SELECT_MODULE),
            ):
                widget = app_instance.query_one(selector)
                assert str(getattr(widget, "renderable", "")) == text

    asyncio.run(_run())


def test_deleting_a_middle_run_highlights_the_next_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = Path("/p/a.slproj")
    records = {
        run_id: replace(
            _record(),
            run_id=run_id,
            finished_at=f"2026-09-06T10:0{index}:00Z",
            project_path=str(project_path),
        )
        for index, run_id in enumerate(("r1", "r2", "r3"), start=1)
    }
    summaries = tuple(RunSummary.from_record(records[run_id]) for run_id in ("r1", "r2", "r3"))

    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = project_path
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: summaries)
        monkeypatch.setattr(results_module, "load_run", lambda run_id: records.get(run_id))

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()

            app_instance._results_run_summaries = list(summaries)
            app_instance._selected_run_record = records["r2"]
            results_module._apply_deleted_run(_results_host(app_instance), "r2")
            await pilot.pause()
            await pilot.pause()

            assert app_instance._selected_run_record is not None
            assert app_instance._selected_run_record.run_id == "r3"
            assert app_instance.query_one("#results-runs-list", ListView).index == 1

    asyncio.run(_run())


def test_deleting_a_run_reports_when_the_next_record_cannot_be_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_path = Path("/p/a.slproj")
    first = _project_record("delete-fail-1", str(project_path), finished_at="2026-09-06T10:05:00Z")
    second = _project_record("delete-fail-2", str(project_path), finished_at="2026-09-06T11:05:00Z")
    summaries = (RunSummary.from_record(first), RunSummary.from_record(second))
    errors: list[tuple[str, str]] = []

    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = project_path
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: summaries)
        monkeypatch.setattr(results_module, "load_run", lambda _run_id: None)

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.pause()

            app_instance._results_run_summaries = list(summaries)
            app_instance._selected_run_record = first
            monkeypatch.setattr(
                app_instance,
                "_report_error",
                lambda title, message: errors.append((title, message)),
            )

            results_module._apply_deleted_run(_results_host(app_instance), first.run_id)
            await pilot.pause()

            assert app_instance._selected_run_record is None
            assert errors
            assert set(errors) == {("Could not load run", "That run could not be loaded.")}

    asyncio.run(_run())


def test_deleting_the_open_project_replaces_results_empty_states(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = Path("/p/a.slproj")
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: ())

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()
            assert list(app_instance.query(".results-empty-state"))

            app_instance._show_results_no_project()
            await pilot.pause()

            tree_empty = app_instance.query_one("#results-tree-host .results-empty-state")
            findings_empty = app_instance.query_one("#results-findings-host .results-empty-state")
            assert str(getattr(tree_empty, "renderable", "")) == results_module._RESULTS_NO_PROJECT
            assert str(getattr(findings_empty, "renderable", "")) == results_module._RESULTS_NO_PROJECT

    asyncio.run(_run())


def test_results_selected_run_without_findings_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    project_path = Path("/p/a.slproj")
    target = _record().targets[0]
    record = replace(
        _record(),
        run_id="empty-run",
        project_path=str(project_path),
        targets=(replace(target, analyzers=()),),
    )
    summary = RunSummary.from_record(record)

    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = project_path
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: (summary,))
        monkeypatch.setattr(results_module, "load_run", lambda _run_id: record)

        async with app_instance.run_test(size=(120, 40)) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()

            findings_report = app_instance._results_findings_widget
            assert findings_report is not None
            assert str(findings_report.renderable) == results_module._NO_FINDINGS_IN_RUN

    asyncio.run(_run())


def test_results_run_summaries_are_cached_until_invalidated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summaries = [
        SimpleNamespace(run_id="same-path", project_path="/p/a.slproj", project_tag="RootProgram"),
    ]
    calls: list[int] = []
    monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: calls.append(1) or list(summaries))
    app_instance = SimpleNamespace(
        _cfg={"analyzed_programs_and_libraries": ["RootProgram"]},
        _project_path=Path("/p/a.slproj"),
        _results_run_summaries_cache=(),
        _results_run_summaries_cache_key=None,
        _results_run_summaries_cache_epoch=0,
    )
    app_instance._current_project_path = lambda: results_module._current_project_path(_results_host(app_instance))
    host = _results_host(app_instance)

    assert [summary.run_id for summary in results_module._results_run_summaries(host)] == ["same-path"]
    assert [summary.run_id for summary in results_module._results_run_summaries(host)] == ["same-path"]
    assert len(calls) == 1

    results_module._invalidate_results_run_cache(host)
    assert [summary.run_id for summary in results_module._results_run_summaries(host)] == ["same-path"]
    assert len(calls) == 2


def test_results_run_summaries_reload_when_the_run_directory_changes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    first = SimpleNamespace(run_id="first", project_path="/p/a.slproj", project_tag="RootProgram")
    second = SimpleNamespace(run_id="second", project_path="/p/a.slproj", project_tag="RootProgram")
    summaries: list[SimpleNamespace] = [first]
    calls: list[int] = [0]

    def _list_runs(**_kwargs: object) -> list[SimpleNamespace]:
        calls[0] += 1
        return list(summaries)

    monkeypatch.setattr(results_module, "list_runs", _list_runs)
    monkeypatch.setattr(results_module, "runs_dir_location", lambda: runs_dir)
    app_instance = SimpleNamespace(
        _cfg={"analyzed_programs_and_libraries": ["RootProgram"]},
        _project_path=Path("/p/a.slproj"),
        _results_run_summaries_cache=(),
        _results_run_summaries_cache_key=None,
        _results_run_summaries_cache_epoch=0,
    )
    app_instance._current_project_path = lambda: results_module._current_project_path(_results_host(app_instance))
    host = _results_host(app_instance)

    assert [summary.run_id for summary in results_module._results_run_summaries(host)] == ["first"]
    assert [summary.run_id for summary in results_module._results_run_summaries(host)] == ["first"]
    assert calls == [1]

    # Another process saved a run: the store directory changed, so the cached
    # listing is not reused.
    (runs_dir / "second.json").write_text("{}", encoding="utf-8")
    summaries.insert(0, second)

    assert [summary.run_id for summary in results_module._results_run_summaries(host)] == ["second", "first"]
    assert calls == [2]


def test_results_run_summaries_match_the_project_path_and_drop_legacy_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summaries = [
        SimpleNamespace(run_id="same-path", project_path="/p/a.slproj", project_tag="RootProgram"),
        SimpleNamespace(run_id="other-path", project_path="/p/b.slproj", project_tag="RootProgram"),
        SimpleNamespace(run_id="legacy", project_path="", project_tag="RootProgram"),
        SimpleNamespace(run_id="legacy-other", project_path="", project_tag="AnotherProgram"),
    ]
    monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: list(summaries))
    app_instance = SimpleNamespace(
        _cfg={"analyzed_programs_and_libraries": ["RootProgram"]},
        _project_path=Path("/p/a.slproj"),
    )
    app_instance._current_project_path = lambda: results_module._current_project_path(_results_host(app_instance))

    assert [summary.run_id for summary in results_module._results_run_summaries(_results_host(app_instance))] == [
        "same-path",
    ]

    app_instance._project_path = None
    assert results_module._results_run_summaries(_results_host(app_instance)) == ()


@pytest.mark.skipif(os.name == "nt", reason="POSIX path rules keep case-different names distinct")
def test_results_run_summaries_keep_case_different_project_paths_apart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summaries = [
        SimpleNamespace(run_id="different-case", project_path="/P/A.SLPROJ", project_tag="RootProgram"),
    ]
    monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: list(summaries))
    app_instance = SimpleNamespace(
        _cfg={"analyzed_programs_and_libraries": ["RootProgram"]},
        _project_path=Path("/p/a.slproj"),
    )
    app_instance._current_project_path = lambda: results_module._current_project_path(_results_host(app_instance))

    assert results_module._results_run_summaries(_results_host(app_instance)) == ()


@pytest.mark.skipif(os.name != "nt", reason="Windows path rules fold case")
def test_results_run_summaries_match_a_case_variant_on_a_case_insensitive_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summaries = [
        SimpleNamespace(run_id="different-case", project_path="C:/Work/A.SLPROJ", project_tag="RootProgram"),
    ]
    monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: list(summaries))
    app_instance = SimpleNamespace(
        _cfg={"analyzed_programs_and_libraries": ["RootProgram"]},
        _project_path=Path(r"C:\work\a.slproj"),
    )
    app_instance._current_project_path = lambda: results_module._current_project_path(_results_host(app_instance))

    assert [summary.run_id for summary in results_module._results_run_summaries(_results_host(app_instance))] == [
        "different-case",
    ]


def test_project_path_key_follows_the_platform_path_rule() -> None:
    raw_path = "/P/A.SLPROJ"

    assert results_module._project_path_key(raw_path) == os.path.normcase(str(Path(raw_path).resolve()))


def test_results_empty_state_is_rendered_in_view() -> None:
    messages: list[str] = []

    class _Pane:
        def __init__(self) -> None:
            self.children: list[object] = []

        def mount(self, widget: object) -> None:
            self.children.append(widget)

    panes = {selector: _Pane() for selector in ("#results-runs-col", "#results-tree-host", "#results-findings-host")}
    app_instance = SimpleNamespace(
        _results_run_summaries=[],
        _selected_run_record=None,
        _selected_results_module=None,
        _results_tree_run_id=None,
        _results_tree_render_key=None,
        _results_tree_widget=None,
        _results_findings_widget=None,
        _project_path=None,
        _results_acknowledged=frozenset(),
        _results_navigation=None,
    )
    app_instance.query_exactly_one = lambda selector, _expected=None: panes[selector]
    app_instance._refresh_results_runs_list = lambda summaries=None: None
    app_instance._write_output = lambda text: messages.append(str(text))

    results_module._refresh_results_view(_results_host(app_instance))

    assert messages == []
    expected = {
        "#results-runs-col": results_module._RESULTS_NO_RUNS,
        "#results-tree-host": results_module._RESULTS_SELECT_RUN,
        "#results-findings-host": results_module._RESULTS_SELECT_MODULE,
    }
    for selector, text in expected.items():
        [empty_state] = panes[selector].children
        assert str(getattr(empty_state, "renderable", "")) == text


def test_results_tree_expand_and_collapse_use_public_node_state() -> None:
    tree = results_module._new_results_tree()
    child = tree.root.add("child")
    grandchild = child.add("grandchild")

    app_instance = SimpleNamespace(_results_tree_widget=tree, set_status=lambda message, level="info": None)

    results_module._expand_all_results(_results_host(app_instance))
    assert child.is_expanded is True
    assert grandchild.is_expanded is True

    results_module._collapse_all_results(_results_host(app_instance))
    assert child.is_expanded is False
    assert grandchild.is_expanded is False
    assert tree.root.is_expanded is True


def test_results_tree_label_width_is_cached_per_label() -> None:
    tree = results_module._new_results_tree()
    node = tree.root.add("A module label")

    first = tree.get_label_width(node)
    second = tree.get_label_width(node)

    assert first == second

    node.label = "A considerably longer module label"
    assert tree.get_label_width(node) > first
    assert first >= len("A module label")


def test_results_tree_does_not_toggle_expansion_when_selecting_a_node() -> None:
    tree = results_module._new_results_tree()
    parent = tree.root.add("parent")
    parent.add("child")
    parent.expand()

    assert tree.auto_expand is False
    event = Tree.NodeSelected(parent)
    tree._expand_node_on_select(event)
    assert parent.is_expanded is True


def test_results_tree_accents_nodes_that_own_findings() -> None:
    tree = results_module._new_results_tree()
    results_module._populate_module_navigation(tree, _record())

    root = _module_roots(tree)[0]
    intermediate = root.children[0]

    assert _label_text(root).style == ""
    assert _label_text(intermediate).style == "bold #674600"


def test_results_tree_disallows_expanding_childless_nodes() -> None:
    tree = results_module._new_results_tree()
    results_module._populate_module_navigation(tree, _record())

    root = _module_roots(tree)[0]
    leaf = root.children[0]

    assert list(leaf.children) == []
    assert root.allow_expand is True
    assert leaf.allow_expand is False


def test_results_tree_renders_a_dot_for_leaf_nodes() -> None:
    tree = results_module._new_results_tree()
    branch = tree.root.add("branch")
    leaf = branch.add("leaf")
    results_module._mark_leaf_nodes(tree.root)

    leaf_label = tree.render_label(leaf, Style(), Style()).plain
    branch_label = tree.render_label(branch, Style(), Style()).plain

    assert leaf_label == "\u2022 leaf"
    assert branch_label == f"{tree.ICON_NODE}branch"
    assert tree.get_label_width(leaf) == len("leaf") + 2


def test_finding_groups_split_local_variables_and_module_parameters() -> None:
    findings = tuple(
        AnalysisFinding(
            kind="unused",
            message="declaration",
            module_path=("Root",),
            data={"context": context, "declaration_role": role} if role is not None else {"context": context},
        )
        for context, role in (
            ("Param", "moduleparameter"),
            ("Local", "localvariable"),
            ("Unknown", None),
        )
    )
    target = RunTargetRecord(
        target_name="Root",
        analyzers=(RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=findings),),
    )
    selection = results_module._ModuleSelection(target, ("Root",), {})

    report = results_module._module_findings_report(selection, show_empty_analyzers=False).plain

    assert "Unused module parameter (1)\n  Param" in report
    assert "Unused local variable (1)\n  Local" in report
    assert "Unused variable (1)\n  Unknown" in report


def test_finding_groups_keep_distinct_data_payloads() -> None:
    findings = (
        AnalysisFinding(
            kind="dataflow.dead_overwrite",
            message="overwritten",
            module_path=("Root",),
            data={"site": "EQ:Main", "previous_sites": ["EQ:A"]},
        ),
        AnalysisFinding(
            kind="dataflow.dead_overwrite",
            message="overwritten",
            module_path=("Root",),
            data={"site": "EQ:Main", "previous_sites": ["EQ:B"]},
        ),
    )
    analyzer = RunAnalyzerRecord(
        key="dataflow",
        name="Dataflow",
        status="completed",
        findings=findings,
    )

    groups = results_module._finding_groups(analyzer)

    assert len(groups) == 1
    assert len(groups[0][2]) == 2


def test_finding_role_without_recorded_data_has_no_group() -> None:
    finding = AnalysisFinding(
        kind="unused",
        message="[Root] localvariable  'Legacy' (integer)",
        module_path=("Root",),
        data={"context": "Legacy"},
    )

    assert results_module._finding_declaration_role(finding) is None


def test_normalized_finding_path_matches_names_by_language_identity() -> None:
    analyzer = RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=())
    target = RunTargetRecord(target_name="Library", analyzers=(analyzer,))
    finding = AnalysisFinding(kind="unused", message="m", module_path=("LIBRARY", "Child"))

    assert results_module._normalized_finding_path(target, "Library", finding, analyzer) == ("Library", "Child")


def test_normalized_finding_path_keeps_names_unicode_folding_merges_apart() -> None:
    analyzer = RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=())
    target = RunTargetRecord(target_name="Straße", analyzers=(analyzer,))
    finding = AnalysisFinding(kind="unused", message="m", module_path=("STRASSE", "Child"))

    assert results_module._normalized_finding_path(target, "Straße", finding, analyzer) == (
        "Straße",
        "STRASSE",
        "Child",
    )


def test_module_path_keys_treat_identity_names_as_one_branch() -> None:
    assert results_module._module_path_key(("Library", "Child")) == results_module._module_path_key(
        ("library", "CHILD")
    )
    assert results_module._module_path_key(("Straße",)) != results_module._module_path_key(("STRASSE",))


def test_report_model_marks_and_exposes_acknowledged_findings() -> None:
    record = _record()
    target = record.targets[0]
    selection = results_module._ModuleSelection(
        target,
        ("Root", "InlineLager", "L1"),
        results_module._module_path_aliases(target, "Root"),
    )

    model = results_module._build_report_model(selection, show_empty_analyzers=False)
    assert len(model.acknowledgement_keys) == 1
    assert "Acknowledge" in model.render().plain
    assert "\u2713" not in model.render().plain

    acknowledged = results_module._build_report_model(
        selection,
        show_empty_analyzers=False,
        acknowledged=frozenset(model.acknowledgement_keys),
    )
    assert "\u2713" in acknowledged.render().plain
    assert "Unacknowledge" in acknowledged.render().plain


def _inline_selection() -> results_module._ModuleSelection:
    target = _record().targets[0]
    return results_module._ModuleSelection(
        target,
        ("Root", "InlineLager", "L1"),
        results_module._module_path_aliases(target, "Root"),
    )


def _make_findings_report(monkeypatch: pytest.MonkeyPatch) -> results_module._FindingsReport:
    """A findings pane whose repaint is stubbed for the direct pane tests.

    ``Static.update`` needs an active Textual app to turn Rich text into a
    visual, so these tests capture the model and read the text it renders.
    """
    monkeypatch.setattr(results_module._FindingsReport, "update", lambda *_args, **_kwargs: None)
    return results_module._FindingsReport("", on_toggle_ack=lambda *_args: None, markup=False)


def _pane_model_text(report: results_module._FindingsReport) -> str:
    model = report._model
    assert model is not None
    return model.render(frozenset(report._expanded_details)).plain


def test_findings_report_rebuilds_only_for_a_changed_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    report = _make_findings_report(monkeypatch)
    selection = _inline_selection()
    root_selection = results_module._ModuleSelection(selection.target, ("Root",), {})

    report.set_selection(selection, show_empty_analyzers=False, run_id="r1")
    assert report.build_count == 1

    # Same run, target, path, show-empty flag, and acknowledgements.
    report.set_selection(selection, show_empty_analyzers=False, run_id="r1")
    assert report.build_count == 1

    report.set_selection(selection, show_empty_analyzers=True, run_id="r1")
    assert report.build_count == 2

    report.set_selection(root_selection, show_empty_analyzers=True, run_id="r1")
    assert report.build_count == 3

    report.set_selection(root_selection, show_empty_analyzers=True, run_id="r2")
    assert report.build_count == 4


def test_findings_report_keeps_expanded_details_when_the_identity_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finding = AnalysisFinding(
        kind="unused",
        message="[Root] never read",
        module_path=("Root",),
        explanation="Unused declaration.",
    )
    target = RunTargetRecord(
        target_name="Root",
        analyzers=(
            RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=(finding,)),
        ),
    )
    selection = results_module._ModuleSelection(target, ("Root",), {})
    report = _make_findings_report(monkeypatch)

    report.set_selection(selection, show_empty_analyzers=False, run_id="r1")
    report.action_toggle_details(0)
    assert "Why it matters: Unused declaration." in _pane_model_text(report)

    report.set_selection(selection, show_empty_analyzers=False, run_id="r1")

    assert report.build_count == 1
    assert "Why it matters: Unused declaration." in _pane_model_text(report)


def test_findings_report_rebuilds_on_acknowledgement_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    report = _make_findings_report(monkeypatch)
    selection = _inline_selection()
    finding = selection.target.analyzers[0].findings[0]
    key = finding_acknowledgement_key(target_name="Root", analyzer_key="variables", finding=finding)

    report.set_selection(selection, show_empty_analyzers=False, run_id="r1")
    assert report.build_count == 1

    keys = frozenset({key})
    report.set_acknowledged(keys, run_id="r1")
    assert report.build_count == 2
    assert "\u2713" in _pane_model_text(report)

    # The same object again, then an equal but distinct set, are not changes.
    report.set_acknowledged(keys, run_id="r1")
    report.set_acknowledged(frozenset({key}), run_id="r1")
    assert report.build_count == 2

    report.set_acknowledged(frozenset(), run_id="r1")
    assert report.build_count == 3
    assert "\u2713" not in _pane_model_text(report)


def _multi_analyzer_record() -> tuple[RunRecord, AnalysisFinding, AnalysisFinding, AnalysisFinding]:
    first = AnalysisFinding(kind="unused", message="first", module_path=("Root", "InlineLager", "L1"))
    second = AnalysisFinding(kind="unused", message="second", module_path=("Root", "InlineLager", "L1"))
    third = AnalysisFinding(kind="icf.unresolved_path", message="third", module_path=("Root", "InlineLager", "L1"))
    base = _record()
    target = replace(
        base.targets[0],
        analyzers=(
            RunAnalyzerRecord(
                key="variables",
                name="Variable issues",
                status="completed",
                findings=(first, second),
            ),
            RunAnalyzerRecord(key="sfc", name="SFC checks", status="completed", findings=(third,)),
            RunAnalyzerRecord(key="patterns", name="Pattern checks", status="completed"),
        ),
    )
    return replace(base, targets=(target,)), first, second, third


def test_module_index_groups_findings_by_analyzer_in_order() -> None:
    record, first, second, third = _multi_analyzer_record()
    tree = results_module._new_results_tree()

    navigation = results_module._populate_module_navigation(tree, record)

    key = (identifier_key("Root"), results_module._module_path_key(("Root", "InlineLager", "L1")))
    entries = navigation.index[key]
    assert [entry.analyzer_key for entry in entries] == ["variables", "sfc"]
    assert entries[0].findings == (first, second)
    assert entries[1].findings == (third,)


def test_module_index_holds_finding_references() -> None:
    record, first, _second, _third = _multi_analyzer_record()
    tree = results_module._new_results_tree()

    navigation = results_module._populate_module_navigation(tree, record)

    key = (identifier_key("Root"), results_module._module_path_key(("Root", "InlineLager", "L1")))
    assert navigation.index[key][0].findings[0] is first


def test_module_index_keeps_same_path_findings_apart_per_target() -> None:
    first = AnalysisFinding(kind="unused", message="from first", module_path=("BasePicture", "Child"))
    second = AnalysisFinding(kind="unused", message="from second", module_path=("BasePicture", "Child"))
    # Both targets expose the same root name and module path, so only the target
    # identity keeps their findings apart.
    root_module = RunModuleRecord(
        name="Lib:BasePicture",
        children=(RunModuleRecord(name="Child", moduletype_name="Child"),),
    )

    def target(name: str, finding: AnalysisFinding) -> RunTargetRecord:
        return RunTargetRecord(
            target_name=name,
            module=root_module,
            analyzers=(
                RunAnalyzerRecord(key="variables", name="Variable issues", status="completed", findings=(finding,)),
            ),
        )

    targets = (target("LibA", first), target("LibB", second))
    record = RunRecord(run_id="r1", started_at="s", finished_at="f", project_tag="", targets=targets)
    tree = results_module._new_results_tree()

    navigation = results_module._populate_module_navigation(tree, record)

    path = ("BasePicture", "Child")
    first_key = (identifier_key("LibA"), results_module._module_path_key(path))
    second_key = (identifier_key("LibB"), results_module._module_path_key(path))
    assert [entry.findings for entry in navigation.index[first_key]] == [(first,)]
    assert [entry.findings for entry in navigation.index[second_key]] == [(second,)]

    for target_record, expected, other in (
        (targets[0], "from first", "from second"),
        (targets[1], "from second", "from first"),
    ):
        selection = results_module._ModuleSelection(target_record, path, {})
        indexed = results_module._module_findings_report(selection, show_empty_analyzers=False, index=navigation.index)
        unindexed = results_module._module_findings_report(selection, show_empty_analyzers=False)
        assert expected in indexed.plain
        assert other not in indexed.plain
        assert indexed.plain == unindexed.plain


def test_indexed_report_matches_the_unindexed_scan() -> None:
    record, _first, _second, _third = _multi_analyzer_record()
    tree = results_module._new_results_tree()
    navigation = results_module._populate_module_navigation(tree, record)
    target = record.targets[0]
    aliases = results_module._module_path_aliases(target, "Root")

    for path in (("Root",), ("Root", "InlineLager", "L1"), ("Root", "Absent")):
        selection = results_module._ModuleSelection(target, path, aliases)
        plain = results_module._build_report_model(selection, show_empty_analyzers=False)
        indexed = results_module._build_report_model(selection, show_empty_analyzers=False, index=navigation.index)
        assert indexed.render().plain == plain.render().plain
        assert indexed.acknowledgement_keys == plain.acknowledgement_keys


def test_indexed_report_keeps_analyzer_order_and_the_show_empty_branch() -> None:
    record, _first, _second, _third = _multi_analyzer_record()
    tree = results_module._new_results_tree()
    navigation = results_module._populate_module_navigation(tree, record)
    target = record.targets[0]
    aliases = results_module._module_path_aliases(target, "Root")
    selection = results_module._ModuleSelection(target, ("Root", "InlineLager", "L1"), aliases)

    report = results_module._module_findings_report(selection, show_empty_analyzers=True, index=navigation.index).plain

    assert report.index("Variable issues") < report.index("SFC checks")
    assert report.index("first") < report.index("second")
    assert "Pattern checks" not in report

    root_selection = navigation.first_selection
    assert root_selection is not None
    assert (
        results_module._module_findings_report(root_selection, show_empty_analyzers=True, index=navigation.index).plain
        == "Pattern checks\n  No findings"
    )
    assert (
        results_module._module_findings_report(root_selection, show_empty_analyzers=True).plain
        == "Pattern checks\n  No findings"
    )


def test_select_results_module_passes_the_navigation_index(monkeypatch: pytest.MonkeyPatch) -> None:
    record, _first, _second, _third = _multi_analyzer_record()
    tree = results_module._new_results_tree()
    navigation = results_module._populate_module_navigation(tree, record)
    report = _make_findings_report(monkeypatch)
    captured: list[results_module._ModuleIndex | None] = []
    original = results_module._build_report_model

    def capture(
        selection: results_module._ModuleSelection,
        *,
        show_empty_analyzers: bool,
        acknowledged: frozenset[str] = frozenset(),
        index: results_module._ModuleIndex | None = None,
    ) -> results_module._ReportModel:
        captured.append(index)
        return original(
            selection,
            show_empty_analyzers=show_empty_analyzers,
            acknowledged=acknowledged,
            index=index,
        )

    monkeypatch.setattr(results_module, "_build_report_model", capture)
    host = SimpleNamespace(
        _selected_results_module=None,
        _results_findings_widget=report,
        _results_navigation=navigation,
        _results_tree_run_id="r1",
        _results_acknowledged=frozenset(),
    )
    host._results_show_empty_analyzers = lambda: False
    root_selection = navigation.first_selection
    assert root_selection is not None
    child = results_module._ModuleSelection(
        root_selection.target, ("Root", "InlineLager", "L1"), root_selection.aliases
    )

    results_module._select_results_module(_results_host(host), root_selection)
    results_module._select_results_module(_results_host(host), child)

    assert captured == [navigation.index, navigation.index]
    assert "Variable issues" in _pane_model_text(report)


def test_results_tree_marks_a_module_green_when_all_its_findings_are_acknowledged() -> None:
    record = _record()
    finding = record.targets[0].analyzers[0].findings[0]
    key = finding_acknowledgement_key(target_name="Root", analyzer_key="variables", finding=finding)
    tree = results_module._new_results_tree()

    navigation = results_module._populate_module_navigation(tree, record, acknowledged=frozenset({key}))

    module_key = (identifier_key("Root"), results_module._module_path_key(("Root", "InlineLager", "L1")))
    assert _label_text(navigation.nodes[module_key]).style == "bold #1b7f3a"
    assert (
        _label_text(navigation.nodes[(identifier_key("Root"), results_module._module_path_key(("Root",)))]).style == ""
    )


def test_refresh_results_module_colors_recolors_after_acknowledgement() -> None:
    record = _record()
    finding = record.targets[0].analyzers[0].findings[0]
    key = finding_acknowledgement_key(target_name="Root", analyzer_key="variables", finding=finding)
    tree = results_module._new_results_tree()
    navigation = results_module._populate_module_navigation(tree, record)
    app_instance = SimpleNamespace(_results_navigation=navigation, _selected_run_record=record)

    module_key = (identifier_key("Root"), results_module._module_path_key(("Root", "InlineLager", "L1")))
    results_module._refresh_results_module_colors(_results_host(app_instance), frozenset({key}))
    assert _label_text(navigation.nodes[module_key]).style == "bold #1b7f3a"

    results_module._refresh_results_module_colors(_results_host(app_instance), frozenset())
    assert _label_text(navigation.nodes[module_key]).style == "bold #674600"


def test_acknowledgement_colours_do_not_leak_between_targets() -> None:
    finding = AnalysisFinding(kind="unused", message="m", module_path=("BasePicture",))

    def target(name: str) -> RunTargetRecord:
        return RunTargetRecord(
            target_name=name,
            analyzers=(
                RunAnalyzerRecord(
                    key="variables",
                    name="Variable issues",
                    status="completed",
                    findings=(finding,),
                ),
            ),
        )

    record = RunRecord(
        run_id="r1",
        started_at="s",
        finished_at="f",
        project_tag="",
        targets=(target("First"), target("Second")),
    )
    key = finding_acknowledgement_key(target_name="First", analyzer_key="variables", finding=finding)
    tree = results_module._new_results_tree()

    navigation = results_module._populate_module_navigation(tree, record)

    path_key = results_module._module_path_key(("BasePicture",))
    first = navigation.nodes[(identifier_key("First"), path_key)]
    second = navigation.nodes[(identifier_key("Second"), path_key)]
    assert _label_text(first).style == "bold #674600"
    assert _label_text(second).style == "bold #674600"

    results_module._refresh_results_module_colors(
        _results_host(SimpleNamespace(_results_navigation=navigation, _selected_run_record=record)),
        frozenset({key}),
    )

    assert _label_text(first).style == "bold #1b7f3a"
    assert _label_text(second).style == "bold #674600"


def test_toggle_results_acknowledgement_persists_the_new_set(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[tuple[str, set[str]]] = []
    messages: list[str] = []
    monkeypatch.setattr(
        results_module,
        "save_run_acknowledgements",
        lambda run_id, keys: saved.append((run_id, set(keys))) or True,
    )
    app_instance = SimpleNamespace(
        _results_tree_run_id="r1",
        _results_acknowledged=frozenset(),
        _results_findings_widget=SimpleNamespace(set_acknowledged=lambda *_args, **_kwargs: None),
        _results_navigation=None,
        _selected_run_record=None,
    )
    app_instance._write_output = lambda text: messages.append(str(text))
    app_instance.set_status = lambda message, level="info": messages.append(str(message))

    results_module._toggle_results_acknowledgement(_results_host(app_instance), "r1", "key-a")

    assert app_instance._results_acknowledged == frozenset({"key-a"})
    assert saved == [("r1", {"key-a"})]
    assert messages == ["Acknowledged finding."]

    results_module._toggle_results_acknowledgement(_results_host(app_instance), "r1", "key-a")

    assert app_instance._results_acknowledged == frozenset()
    assert saved[-1] == ("r1", set())
    assert messages[-1] == "Acknowledgement cleared."


def test_empty_run_timestamp_is_preserved() -> None:
    assert results_module._format_run_timestamp("") == ""


def test_datatype_finding_label_uses_the_datatype_name() -> None:
    finding = AnalysisFinding(
        kind="unused_datatype",
        message="[Root.DataType:Config] datatype 'Config' is never used",
        module_path=("Root", "DataType:Config"),
    )

    assert results_module._context_label(finding) == "Config"


def test_declaration_role_label_names_the_role_for_other_kinds() -> None:
    label = results_module._finding_group_label("field_read_only", "moduleparameter")

    assert label == "Field read only \u2014 module parameter"


def test_module_navigation_adds_paths_missing_from_the_module_tree() -> None:
    record = RunRecord(
        run_id="r1",
        started_at="s",
        finished_at="f",
        project_tag="Root",
        targets=(
            RunTargetRecord(
                target_name="Root",
                module=RunModuleRecord(name="Root", children=(RunModuleRecord(name="A"),)),
                analyzers=(
                    RunAnalyzerRecord(
                        key="variables",
                        name="Variable issues",
                        status="completed",
                        findings=(AnalysisFinding(kind="unused", message="m", module_path=("Root", "A", "B", "C")),),
                    ),
                ),
            ),
        ),
    )
    tree = results_module._new_results_tree()

    results_module._populate_module_navigation(tree, record)

    root = _module_roots(tree)[0]
    assert [_label_text(node).plain for node in root.children] == ["A"]
    assert [_label_text(node).plain for node in root.children[0].children] == ["B"]
    assert [_label_text(node).plain for node in root.children[0].children[0].children] == ["C"]
    assert _selection(root.children[0].children[0].children[0]).path == ("Root", "A", "B", "C")


def test_findings_report_ignores_actions_before_a_selection() -> None:
    toggles: list[tuple[str, str]] = []
    report = results_module._FindingsReport(
        "",
        on_toggle_ack=lambda run_id, key: toggles.append((run_id, key)),
        markup=False,
    )

    assert report.build_count == 0

    report.set_acknowledged(frozenset(), run_id="r1")
    report._rebuild()
    report._refresh_report()
    report.action_toggle_ack(0)
    report.set_acknowledged(frozenset({"key"}), run_id="r1")

    assert report.build_count == 0
    assert toggles == []


def test_apply_results_list_index_ignores_an_out_of_range_index() -> None:
    list_view = SimpleNamespace(children=[object()], index=0)

    results_module._apply_results_list_index(cast(ListView, list_view), 5)

    assert list_view.index == 0


def test_refresh_results_runs_list_returns_when_the_list_is_missing() -> None:
    query_error = NoMatches
    queried: list[str] = []

    def _raise_lookup_error(selector: str, *_args: object, **_kwargs: object) -> object:
        queried.append(selector)
        raise query_error("no results list")

    host = SimpleNamespace(query_exactly_one=_raise_lookup_error)

    results_module._refresh_results_runs_list(_results_host(host))

    # The lookup fails before the run summaries are recorded on the host.
    assert queried == ["#results-runs-list"]
    assert host._results_run_summaries == []


def test_acknowledgement_toggle_ignores_other_runs() -> None:
    messages: list[str] = []
    host = SimpleNamespace(
        _results_tree_run_id="r1",
        _results_acknowledged=frozenset(),
        _write_output=messages.append,
    )

    results_module._toggle_results_acknowledgement(_results_host(host), "r2", "key")
    results_module._toggle_results_acknowledgement(_results_host(host), "", "key")

    assert messages == []


def test_acknowledgement_reports_a_cache_write_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(results_module, "save_run_acknowledgements", lambda _run_id, _keys: False)
    messages: list[str] = []
    host = SimpleNamespace(
        _results_tree_run_id="r1",
        _results_acknowledged=frozenset(),
        _results_findings_widget=None,
        _results_navigation=None,
        _selected_run_record=None,
        set_status=lambda message, level="info": messages.append(message),
    )

    results_module._toggle_results_acknowledgement(_results_host(host), "r1", "key")

    assert host._results_acknowledged == frozenset({"key"})
    assert messages == ["Acknowledged finding. It could not be saved to the cache."]


def test_project_path_key_survives_a_resolution_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    expected = os.path.normcase(str(Path("runs/../w7d.slproj").expanduser()))

    def _fail_resolve(_path: Path) -> Path:
        raise OSError("path unavailable")

    monkeypatch.setattr(results_module.Path, "resolve", _fail_resolve)

    assert results_module._project_path_key("runs/../w7d.slproj") == expected


def test_toggle_show_empty_analyzers_flips_the_flag_and_rerenders() -> None:
    messages: list[str] = []
    renders: list[bool] = []
    host = SimpleNamespace(_results_show_empty_analyzers_flag=False)
    host.set_status = lambda message, level="info": messages.append(message)
    host._render_selected_run = lambda: renders.append(True)
    host._results_show_empty_analyzers = lambda: host._results_show_empty_analyzers_flag

    assert results_module._results_show_empty_analyzers(_results_host(host)) is False

    results_module._toggle_results_show_empty_analyzers(_results_host(host))
    assert host._results_show_empty_analyzers_flag is True
    assert messages == ["Now showing analyzers with no findings."]

    results_module._toggle_results_show_empty_analyzers(_results_host(host))
    assert host._results_show_empty_analyzers_flag is False
    assert messages[-1] == "Hiding analyzers with no findings."
    assert renders == [True, True]


def test_expand_and_collapse_all_report_when_no_tree_is_loaded() -> None:
    messages: list[str] = []
    host = SimpleNamespace(_results_tree_widget=None, set_status=lambda message, level="info": messages.append(message))

    results_module._expand_all_results(_results_host(host))
    results_module._collapse_all_results(_results_host(host))

    assert messages == ["No analysis results are available yet."] * 2


def test_refresh_results_view_reports_an_unloadable_run(monkeypatch: pytest.MonkeyPatch) -> None:
    errors: list[tuple[str, str]] = []
    summary = RunSummary.from_record(_record())
    host = SimpleNamespace(_results_run_summaries=[summary], _selected_run_record=None)
    host._refresh_results_runs_list = lambda summaries=None: None
    host._report_error = lambda title, message: errors.append((title, message))
    monkeypatch.setattr(results_module, "load_run", lambda _run_id: None)

    results_module._refresh_results_view(_results_host(host))

    assert host._selected_run_record is not None
    assert host._selected_run_record.run_id == summary.run_id
    assert host._results_unreadable_run_id == summary.run_id
    assert errors == [("Could not load run", "That run could not be loaded.")]


def test_refresh_results_view_tracks_a_listed_run_whose_record_cannot_be_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summary = RunSummary.from_record(_record())
    errors: list[tuple[str, str]] = []
    host = SimpleNamespace(
        _results_run_summaries=[summary],
        _selected_run_record=None,
        _results_selected_run_id=None,
    )
    host._refresh_results_runs_list = lambda summaries=None: None
    host._report_error = lambda title, message: errors.append((title, message))
    monkeypatch.setattr(results_module, "load_run", lambda _run_id: None)

    results_module._refresh_results_view(_results_host(host))

    assert host._selected_run_record is not None
    assert host._selected_run_record.run_id == summary.run_id
    assert host._results_selected_run_id == summary.run_id
    assert host._results_unreadable_run_id == summary.run_id
    assert errors == [("Could not load run", "That run could not be loaded.")]


def test_delete_selected_run_removes_a_listed_run_whose_record_cannot_be_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deleted: list[str] = []
    applied: list[str] = []
    messages: list[str] = []
    summary = RunSummary.from_record(_record())
    host = SimpleNamespace(
        _selected_run_record=None,
        _results_selected_run_id=summary.run_id,
        _active_request=None,
        _results_run_summaries=[summary],
    )
    host.set_status = lambda message, level="info": messages.append(message)
    host.push_screen = lambda _screen, callback=None: callback(True) if callback is not None else None
    host._refresh_shell_state = lambda: None
    monkeypatch.setattr(results_module, "delete_run", lambda run_id: deleted.append(run_id) or True)
    monkeypatch.setattr(results_module, "_apply_deleted_run", lambda _host, run_id: applied.append(run_id))

    results_module._delete_selected_run(_results_host(host))

    assert deleted == [summary.run_id]
    assert applied == [summary.run_id]
    assert messages == [f"Deleted run {summary.run_id}."]


def test_delete_selected_run_reports_no_selection() -> None:
    messages: list[str] = []
    host = SimpleNamespace(_selected_run_record=None, set_status=lambda message, level="info": messages.append(message))

    results_module._delete_selected_run(_results_host(host))

    assert messages == ["No run is selected."]


def test_delete_selected_run_ignores_an_active_request() -> None:
    presented: list[object] = []
    host = SimpleNamespace(
        _selected_run_record=_record(),
        _active_request=object(),
        present_request=lambda *_args, **_kwargs: presented.append(object()),
    )

    results_module._delete_selected_run(_results_host(host))

    assert presented == []


def test_delete_selected_run_reports_a_failed_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[str] = []
    callbacks: list[Callable[[object], object] | None] = []
    host = SimpleNamespace(
        _selected_run_record=_record(),
        _active_request=None,
        set_status=lambda message, level="info": messages.append(message),
        push_screen=lambda _screen, callback=None: callbacks.append(callback),
    )
    monkeypatch.setattr(results_module, "delete_run", lambda _run_id: False)

    results_module._delete_selected_run(_results_host(host))

    assert len(callbacks) == 1
    assert callbacks[0] is not None
    callbacks[0](True)

    assert messages == ["That run could not be deleted."]
    assert host._selected_run_record is not None


def test_request_results_run_selection_skips_current_and_pending_runs() -> None:
    deferred: list[Callable[[], object]] = []
    host = SimpleNamespace(_results_tree_run_id="r1", _results_pending_run_id=None)
    host.call_after_refresh = deferred.append
    host._apply_pending_results_run_selection = lambda: None

    results_module._request_results_run_selection(_results_host(host), "")
    results_module._request_results_run_selection(_results_host(host), "r1")
    assert deferred == []

    results_module._request_results_run_selection(_results_host(host), "r2")
    assert len(deferred) == 1

    host._results_pending_run_id = "r3"
    results_module._request_results_run_selection(_results_host(host), "r3")
    assert len(deferred) == 1


def test_request_results_run_selection_clears_pending_when_returning_to_the_rendered_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deferred: list[Callable[[], object]] = []
    host = SimpleNamespace(_results_tree_run_id="run-a", _results_pending_run_id=None)
    host.call_after_refresh = deferred.append
    host._apply_pending_results_run_selection = lambda: None

    results_module._request_results_run_selection(_results_host(host), "run-b")
    assert host._results_pending_run_id == "run-b"
    assert len(deferred) == 1

    results_module._request_results_run_selection(_results_host(host), "run-a")
    assert host._results_pending_run_id is None

    monkeypatch.setattr(results_module, "load_run", lambda _run_id: pytest.fail("a stale run was loaded"))

    results_module._apply_pending_results_run_selection(_results_host(host))


def test_returning_to_the_rendered_run_cancels_an_in_flight_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[results_module._ResultsLoadRequest] = []
    monkeypatch.setattr(results_module, "_start_results_load_thread", lambda _host, request: requests.append(request))
    rendered = _run_record("run-a")
    host = _tree_render_app([])
    host._results_tree_run_id = "run-a"
    host._selected_run_record = rendered
    host._results_selected_run_id = "run-a"
    host._results_run_summaries = []
    state = results_module._results_load_state(_results_host(host))
    state.generation = 5
    state.pending_run_id = "run-b"

    results_module._request_results_run_selection(_results_host(host), "run-a")

    assert len(requests) == 1
    assert requests[0].run_id == "run-a"
    assert state.generation == 6
    assert state.pending_run_id == "run-a"

    stale = results_module._ResultsLoadRequest(
        generation=5,
        run_id="run-b",
        project_key="",
        warnings=(),
        show_empty=False,
    )
    results_module._apply_results_load_result(
        _results_host(host),
        results_module._ResultsLoadResult(stale, None, None, "stale"),
    )

    assert host._selected_run_record is rendered
    assert host._results_selected_run_id == "run-a"


def test_apply_pending_results_run_selection_reports_a_missing_run(monkeypatch: pytest.MonkeyPatch) -> None:
    errors: list[tuple[str, str]] = []
    host = SimpleNamespace(_results_pending_run_id="r9", _results_tree_run_id=None)
    host._report_error = lambda title, message: errors.append((title, message))
    monkeypatch.setattr(results_module, "load_run", lambda _run_id: None)

    results_module._apply_pending_results_run_selection(_results_host(host))

    assert host._results_pending_run_id is None
    assert errors == [("Could not load run", "That run could not be loaded.")]


def test_render_selected_run_does_not_render_an_unreadable_shell() -> None:
    errors: list[tuple[str, str]] = []
    host = SimpleNamespace(
        _selected_run_record=_run_record("corrupt"),
        _results_unreadable_run_id="corrupt",
    )
    host._report_error = lambda title, message: errors.append((title, message))

    results_module._render_selected_run(_results_host(host))

    assert errors == [("Could not load run", "That run could not be loaded.")]


def test_render_selected_run_does_nothing_without_a_record() -> None:
    host = SimpleNamespace(
        _selected_run_record=None,
        _results_tree_widget=None,
        _results_findings_widget=None,
    )

    results_module._render_selected_run(_results_host(host))

    # No run is selected, so the panes are left unpopulated and no tree is built.
    assert host._selected_run_record is None
    assert host._results_tree_widget is None
    assert host._results_findings_widget is None


def test_tree_selection_handler_ignores_nodes_without_a_module() -> None:
    event = cast(
        "Tree.NodeSelected[results_module._ResultsNodeData]",
        SimpleNamespace(node=SimpleNamespace(data=None)),
    )
    host = SimpleNamespace(_selected_results_module=None)

    results_module.on_tree_node_selected(_results_host(host), event)

    # A node without module data must not change the selected module.
    assert host._selected_results_module is None


def test_select_results_module_records_the_selection_without_a_findings_pane() -> None:
    selection = results_module._ModuleSelection(_record().targets[0], ("Root",), {})
    host = SimpleNamespace(_selected_results_module=None, _results_findings_widget=None)

    results_module._select_results_module(_results_host(host), selection)

    assert host._selected_results_module is selection


def _project_record(run_id: str, project_path: str, *, finished_at: str) -> RunRecord:
    return replace(_record(), run_id=run_id, finished_at=finished_at, project_path=project_path)


def test_textual_results_run_list_tracks_the_selected_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    project_path = tmp_path / "w7d.slproj"
    first = _project_record("w7d-run-1", str(project_path), finished_at="2026-09-06T10:05:00Z")
    second = _project_record("w7d-run-2", str(project_path), finished_at="2026-09-06T11:05:00Z")
    summaries = (RunSummary.from_record(first), RunSummary.from_record(second))
    records = {first.run_id: first, second.run_id: second}

    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = project_path
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: summaries)
        monkeypatch.setattr(results_module, "load_run", lambda run_id: records.get(run_id))

        async with app_instance.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()

            runs_list = app_instance.query_one("#results-runs-list", ListView)
            assert [child.has_class("-highlight") for child in runs_list.children] == [True, False]
            assert runs_list.index == 0

            app_instance._selected_run_record = second
            app_instance._refresh_results_runs_list()
            await pilot.pause()
            assert runs_list.index == 1

            app_instance._selected_run_record = replace(second, run_id="w7d-missing")
            app_instance._refresh_results_runs_list()
            await pilot.pause()
            assert runs_list.index == 0

            app_instance._selected_run_record = second
            app_instance._refresh_results_view()
            await pilot.pause()
            assert app_instance._selected_run_record.run_id == "w7d-run-2"

            monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: ())
            app_instance._invalidate_results_run_cache()
            app_instance._refresh_results_view()
            await pilot.pause()

            assert len(runs_list.children) == 0
            tree = app_instance._results_tree_widget
            assert tree is not None
            assert tree.display is False
            findings_report = app_instance._results_findings_widget
            assert findings_report is not None
            assert findings_report.display is False
            empty_runs = app_instance.query_one("#results-runs-col .results-empty-state")
            empty_tree = app_instance.query_one("#results-tree-host .results-empty-state")
            empty_findings = app_instance.query_one("#results-findings-host .results-empty-state")
            assert str(getattr(empty_runs, "renderable", "")) == results_module._RESULTS_NO_RUNS
            assert str(getattr(empty_tree, "renderable", "")) == results_module._RESULTS_SELECT_RUN
            assert str(getattr(empty_findings, "renderable", "")) == results_module._RESULTS_SELECT_MODULE
            assert not any(
                "No saved runs for this configuration" in line for line in app_instance._session_output_lines
            )

    asyncio.run(_run())


def test_textual_results_rerender_and_acknowledgement_controls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    project_path = tmp_path / "w7d.slproj"
    record = _project_record("w7d-run-1", str(project_path), finished_at="2026-09-06T10:05:00Z")
    summary = RunSummary.from_record(record)

    async def _run() -> None:
        saved: list[tuple[str, set[str]]] = []
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = project_path
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: (summary,))
        monkeypatch.setattr(results_module, "load_run", lambda run_id: record if run_id == record.run_id else None)
        monkeypatch.setattr(results_module, "load_run_acknowledgements", lambda _run_id: frozenset())
        monkeypatch.setattr(
            results_module,
            "save_run_acknowledgements",
            lambda run_id, keys: saved.append((run_id, set(keys))) or True,
        )

        async with app_instance.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()

            tree = app_instance._results_tree_widget
            findings_report = app_instance._results_findings_widget
            assert tree is not None
            assert findings_report is not None

            tree.select_node(_module_roots(tree)[0].children[0])
            await pilot.pause()
            renderable = findings_report.renderable
            assert isinstance(renderable, Text)
            assert "Variable issues" in renderable.plain
            build_count = findings_report.build_count

            app_instance._render_results_tree(record)
            await pilot.pause()
            assert app_instance._selected_results_module is not None
            # The run and the selection are unchanged, so the findings model is
            # reused instead of rebuilt.
            assert findings_report.build_count == build_count

            findings_report.action_toggle_ack(0)
            await pilot.pause()
            assert len(saved) == 1
            assert saved[0][0] == record.run_id
            assert len(saved[0][1]) == 1
            assert app_instance._status_message == "Acknowledged finding."
            acknowledged = findings_report.renderable
            assert isinstance(acknowledged, Text)
            assert "\u2713" in acknowledged.plain
            assert findings_report.build_count == build_count + 1

            findings_report.set_acknowledged(frozenset(), run_id=record.run_id)
            await pilot.pause()
            cleared = findings_report.renderable
            assert isinstance(cleared, Text)
            assert "\u2713" not in cleared.plain
            assert findings_report.build_count == build_count + 2

    asyncio.run(_run())


def test_textual_results_module_navigation_uses_the_index(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    project_path = tmp_path / "w7d.slproj"
    record = _project_record("w7d-run-1", str(project_path), finished_at="2026-09-06T10:05:00Z")
    summary = RunSummary.from_record(record)

    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = project_path
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: (summary,))
        monkeypatch.setattr(results_module, "load_run", lambda run_id: record if run_id == record.run_id else None)

        async with app_instance.run_test(size=(140, 40)) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()

            tree = app_instance._results_tree_widget
            navigation = app_instance._results_navigation
            findings_report = app_instance._results_findings_widget
            assert tree is not None
            assert navigation is not None
            assert findings_report is not None
            assert navigation.index
            assert findings_report._index is navigation.index

            root = _module_roots(tree)[0]
            assert findings_report.renderable.plain == results_module._NO_FINDINGS

            tree.select_node(root.children[0])
            await pilot.pause()

            renderable = findings_report.renderable
            assert isinstance(renderable, Text)
            assert "Variable issues" in renderable.plain

    asyncio.run(_run())


def test_results_warning_label_scrolls_horizontally(monkeypatch: pytest.MonkeyPatch) -> None:
    project_path = Path("/p/a.slproj")
    record = replace(_record(), run_id="warn-run", project_path=str(project_path))
    summary = RunSummary.from_record(record)
    warning = "Target 'ConfigLib' is provided by both the library root 'nnelib' " + "x" * 200

    async def _run() -> None:
        app_instance = make_textual_app(cfg={"analyzed_programs_and_libraries": ["Root"]})
        app_instance._project_path = project_path
        app_instance._project_scan_warnings = (warning,)
        monkeypatch.setattr(results_module, "list_runs", lambda **_kwargs: (summary,))
        monkeypatch.setattr(results_module, "load_run", lambda _run_id: record)

        async with app_instance.run_test(size=MINIMUM_TERMINAL_SIZE) as pilot:
            await pilot.press("ctrl+2")
            await pilot.pause()

            tree = app_instance.query_one("#results-tree")
            warnings_node = next(node for node in tree.root.children if "Warnings" in _label_text(node).plain)
            warnings_node.expand()
            await pilot.pause()

            assert tree.max_scroll_x > 0

    asyncio.run(_run())


def test_results_tree_adds_run_information_problems_and_warnings() -> None:
    record = replace(
        _record(),
        status="failed",
        truncated=True,
        truncation_note="too many findings",
        reported_occurrence_count=5,
        failures=(RunFailure(kind="target", message="could not load", target="Root"),),
    )
    tree = results_module._new_results_tree()

    navigation = results_module._populate_module_navigation(
        tree,
        record,
        warnings=("project warning", "[error] target scan error"),
    )

    assert navigation.first_selection is not None
    labels = [_label_text(node).plain for node in tree.root.children]
    assert labels[0] == "Run information"
    assert "Run problems" in labels
    assert "Warnings" in labels

    information = tree.root.children[0]
    info_lines = [_label_text(node).plain for node in information.children]
    assert "Status: failed" in info_lines
    assert any(line.startswith("Record: truncated") for line in info_lines)
    assert any("Reported occurrences: 5 (stored 1)" in line for line in info_lines)

    problem_lines = [_label_text(node).plain for node in tree.root.children[1].children]
    assert any("Root: could not load" in line for line in problem_lines)

    warning_lines = [_label_text(node).plain for node in tree.root.children[2].children]
    assert "project warning" in warning_lines
    assert "[error] target scan error" in warning_lines


def test_results_prune_unreadable_runs_runs_once(monkeypatch: pytest.MonkeyPatch) -> None:
    messages: list[str] = []
    calls: list[bool] = []

    def _prune() -> SimpleNamespace:
        calls.append(True)
        return SimpleNamespace(unreadable=2)

    monkeypatch.setattr(results_module, "prune_unreadable_runs", _prune)
    host = SimpleNamespace(
        _unreadable_runs_pruned=False, set_status=lambda message, level="info": messages.append(message)
    )

    results_module._prune_unreadable_runs_once(_results_host(host))
    results_module._prune_unreadable_runs_once(_results_host(host))

    assert len(calls) == 1
    assert messages == ["Pruned 2 unreadable run records."]


def test_readable_site_uses_dots_and_drops_instance_marker() -> None:
    assert (
        results_module._readable_site("BasePicture:StartMaster:ACS_Read1:INSTANCE")
        == "BasePicture.StartMaster.ACS_Read1"
    )
    assert (
        results_module._readable_site("BasePicture:StartMaster:KaGC239B:L1:L2:EQ:Interlock_Empty")
        == "BasePicture.StartMaster.KaGC239B.L1.L2 \u203a Equation Interlock_Empty"
    )
    assert results_module._readable_site("INSTANCE") == ""


def test_readable_site_marker_handles_empty_path_and_unknown_marker() -> None:
    assert results_module._readable_site_marker(["UNKNOWN"]) is None
    assert results_module._readable_site(":EQ:Interlock") == "Equation Interlock"
    assert results_module._readable_site("INSTANCE:INSTANCE") == ""


def test_run_information_and_problems_include_cancelled_and_analyzer_detail() -> None:
    record = replace(
        _record(),
        cancelled=True,
        failures=(
            RunFailure(
                kind="analyzer",
                message="analyzer exploded",
                target="Root",
                analyzer="variables",
                path="programs/Root.x",
                line=12,
            ),
        ),
        targets=(
            replace(
                _record().targets[0],
                analyzers=(replace(_record().targets[0].analyzers[0], status="failed", summary="bad input"),),
            ),
        ),
    )

    info = results_module._run_information_lines(record)
    problems = results_module._run_problem_lines(record)

    assert "Cancelled: yes" in info
    assert any("Root/variables: analyzer exploded" in line for line in problems)
    assert any("Root/variables: failed - bad input" in line for line in problems)


def test_run_information_omits_reported_occurrences_when_counts_match() -> None:
    record = replace(_record(), truncated=True, reported_occurrence_count=_record().occurrence_count)

    info = results_module._run_information_lines(record)

    assert not any("Reported occurrences" in line for line in info)

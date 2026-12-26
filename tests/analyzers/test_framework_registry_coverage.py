"""Behavior tests for the analyzer framework report helpers and lazy registry."""

from __future__ import annotations

from pathlib import Path

import pytest
from sattline_parser.models.ast_model import BasePicture, ModuleHeader

from sattlint.analyzers import registry as registry_module
from sattlint.analyzers.framework import (
    AnalysisContext,
    Issue,
    SimpleReport,
    VariableAnalysisArtifacts,
    build_analysis_context,
    format_report_header,
)
from sattlint.models.load_diagnostics import LoadDiagnostics
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import RecordGraph
from tests.helpers.parser_project_graph import project_graph_from_pictures


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _base_picture(name: str = "Root", *, origin_file: str | None = None) -> BasePicture:
    return BasePicture(header=_hdr(name), origin_file=origin_file)


def test_report_header_omits_the_status_line_when_no_status_is_given() -> None:
    assert format_report_header("Demo", "Target") == ["Report: Demo", "Target: Target"]


def test_report_header_includes_the_status_line_when_given() -> None:
    assert format_report_header("Demo", "Target", status="ok") == [
        "Report: Demo",
        "Target: Target",
        "Status: ok",
    ]


def test_simple_report_summary_renders_a_note_instead_of_findings() -> None:
    report = SimpleReport(name="Root", note="Nothing was scanned.")

    assert report.summary() == "\n".join(["Report: Simple", "Target: Root", "Status: info", "Nothing was scanned."])


def test_simple_report_summary_reports_a_clean_run() -> None:
    report = SimpleReport(name="Root")

    assert report.summary() == "\n".join(["Report: Simple", "Target: Root", "Status: ok", "No issues found."])


def test_simple_report_summary_sorts_findings_and_renders_guidance() -> None:
    report = SimpleReport(
        name="Root",
        issues=[
            Issue(
                kind="module.second",
                message="second finding",
                module_path=["Root", "Child"],
                suggestion="Rename it.",
            ),
            Issue(
                kind="module.first",
                message="first finding",
                explanation="It matters.",
            ),
        ],
    )

    assert report.summary() == "\n".join(
        [
            "Report: Simple",
            "Target: Root",
            "Status: issues",
            "Issues: 2",
            "",
            "Findings:",
            "  - [Root] first finding",
            "      Why it matters: It matters.",
            "  - [Root.Child] second finding",
            "      Suggested fix: Rename it.",
        ]
    )


def test_build_analysis_context_fills_origin_from_the_graph_root_origin() -> None:
    base_picture = _base_picture("Root")
    graph = project_graph_from_pictures(
        {"Root": base_picture},
        source_paths={"Root": Path("Root.s")},
        libraries={"Root": "RootLib"},
    )

    context = build_analysis_context(base_picture, graph=graph)

    assert context.base_picture is not base_picture
    assert context.base_picture.origin_file == "Root.s"
    assert context.base_picture.origin_lib == "RootLib"
    assert context.unavailable_libraries == set()


def test_build_analysis_context_keeps_the_picture_when_its_origin_already_matches() -> None:
    base_picture = _base_picture("Root", origin_file="Root.s")
    graph = project_graph_from_pictures(
        {"Root": base_picture},
        source_paths={"Root": Path("Root.s")},
        libraries={"Root": None},
    )

    context = build_analysis_context(base_picture, graph=graph)

    assert context.base_picture is base_picture
    assert context.unavailable_libraries == set()


def test_build_analysis_context_reports_unavailable_libraries_from_diagnostics() -> None:
    graph = ProjectGraph(diagnostics=LoadDiagnostics(unavailable_libraries={"MissingVendorLib"}))

    context = build_analysis_context(_base_picture(), graph=graph)

    assert context.unavailable_libraries == {"MissingVendorLib"}


def test_registry_lazy_export_resolves_and_caches_the_entrypoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(registry_module.__dict__, "analyze_module_layout", raising=False)

    resolved = registry_module.analyze_module_layout

    assert callable(resolved)
    assert registry_module.__dict__["analyze_module_layout"] is resolved


def test_registry_unknown_attribute_names_the_module() -> None:
    with pytest.raises(AttributeError, match="has no attribute 'not_an_analyzer'"):
        _ = registry_module.not_an_analyzer


def test_analysis_context_unavailable_libraries_defaults_to_empty_without_a_graph() -> None:
    context = AnalysisContext(base_picture=_base_picture())

    assert context.unavailable_libraries == set()


def test_variable_analysis_artifacts_exposes_the_record_graph_as_type_graph() -> None:
    graph = RecordGraph.from_datatypes(())
    artifacts = VariableAnalysisArtifacts(
        record_graph=graph,
        dependency_library_display_names={"lib": "Library"},
        root_env={},
        any_var_index={},
    )

    assert artifacts.type_graph is graph

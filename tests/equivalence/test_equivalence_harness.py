"""Equivalence harness proof on synthetic parser-backed projects."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from sattlint.analyzers.variables import IssueKind, VariablesAnalyzer
from sattlint.application.inspect import load_inspect_target
from sattlint.change_review import generate_change_review
from sattlint.cli.entry import run_cli
from sattlint.models.measurements import PipelineStage
from tests.helpers.equivalence_harness import (
    SyntheticProject,
    assert_findings_equivalent,
    capture_inspect_index_snapshot,
    capture_production_findings,
    capture_review_changes,
    capture_review_index_snapshot,
    capture_variables_for_issue_kinds,
    compare_findings,
    config_for_project,
    filter_findings,
    write_equivalence_project,
)

pytestmark = pytest.mark.unit


@pytest.fixture
def project(tmp_path: Path) -> SyntheticProject:
    return write_equivalence_project(tmp_path / "equivalence")


def _mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return cast(dict[str, object], value)


def _records(payload: dict[str, object]) -> list[dict[str, object]]:
    raw = payload["records"]
    assert isinstance(raw, list)
    return [_mapping(item) for item in cast(list[object], raw)]


def _inspect_json(capsys: pytest.CaptureFixture[str], project: SyntheticProject, *arguments: str) -> dict[str, object]:
    code = run_cli(["inspect", *arguments, "--project", str(project.project_file), "--format", "json"])
    captured = capsys.readouterr()
    assert code == 0, captured.err
    return _mapping(json.loads(captured.out))


def test_fixture_findings_cover_requested_analyzers_and_are_deterministic(project: SyntheticProject) -> None:
    first = capture_production_findings(project)
    second = capture_production_findings(project)

    kinds = {finding.kind for finding in first.findings}
    assert {
        "reset_contamination",
        "unused",
        "never_read",
        "unused_datatype_field",
        "dataflow.condition_always_false",
        "dataflow.dead_overwrite",
        "same_cycle_parallel_read_write_hazard",
        "sfc_missing_initial_step",
    } <= kinds
    assert first.count_for("variables") > 0
    assert first.count_for("datatype-fields") > 0
    assert first.count_for("dataflow") > 0
    assert first.count_for("same-cycle") > 0
    assert first.count_for("sfc") > 0
    variables = {finding.variable for finding in first.findings if finding.analyzer == "variables"}
    assert {"LibrarySignal", "LibraryResult", "UnusedValue", "WriteOnly"} <= variables
    assert compare_findings(first, second).equivalent


def test_issue_kind_subset_matches_production_variables_filtering(project: SyntheticProject) -> None:
    full = capture_production_findings(project, analyzer_keys=["variables"])
    subset_kinds = [IssueKind.UNUSED, IssueKind.NEVER_READ]
    expected = filter_findings(full, issue_kinds=[kind.value for kind in subset_kinds])

    direct = capture_variables_for_issue_kinds(project, issue_kinds=subset_kinds)

    assert_findings_equivalent(expected, direct)
    assert expected.total > 0
    assert all(finding.kind in {"unused", "never_read"} for finding in direct.findings)


def test_analyzer_reuse_keeps_combined_and_isolated_findings_equivalent(project: SyntheticProject) -> None:
    combined = capture_production_findings(project, analyzer_keys=["variables", "datatype-fields"])
    variables = capture_production_findings(project, analyzer_keys=["variables"])
    datatype = capture_production_findings(project, analyzer_keys=["datatype-fields"])

    assert combined.count_for("variables") == variables.count_for("variables")
    assert combined.count_for("datatype-fields") == datatype.count_for("datatype-fields")
    combined_variables = tuple(finding for finding in combined.findings if finding.analyzer == "variables")
    combined_datatype = tuple(finding for finding in combined.findings if finding.analyzer == "datatype-fields")
    assert combined_variables == variables.findings
    assert combined_datatype == datatype.findings
    diff = compare_findings(variables, datatype)
    assert not diff.equivalent
    with pytest.raises(AssertionError, match="finding inventories differ"):
        assert_findings_equivalent(variables, datatype)


def test_reset_analyzer_keeps_variable_findings_and_order_equivalent(project: SyntheticProject) -> None:
    cfg = config_for_project(project)
    target = load_inspect_target(cfg, project.program_target)
    analyzer = VariablesAnalyzer(target.base_picture, analyzed_target_is_library=False)

    first = analyzer.run()
    second = analyzer.run()

    assert first
    assert list(first) == list(second)


def test_inspect_and_review_use_the_same_index_order_locations_and_signatures(project: SyntheticProject) -> None:
    inspect_snapshot = capture_inspect_index_snapshot(project)
    review_snapshot = capture_review_index_snapshot(project)

    assert inspect_snapshot == review_snapshot
    assert len(inspect_snapshot.definitions) > 0
    assert [record.order for record in inspect_snapshot.definitions] == list(range(len(inspect_snapshot.definitions)))
    duplicate_names = [record for record in inspect_snapshot.definitions if record.name == "CommonFlag"]
    assert len({record.file for record in duplicate_names}) >= 2
    assert any(record.field_path for record in inspect_snapshot.definitions)
    assert any(record.line is not None and record.column is not None for record in inspect_snapshot.definitions)
    assert inspect_snapshot.references
    assert all(
        record.target_key is not None or record.unresolved_reason is not None for record in inspect_snapshot.references
    )
    calls = [record for record in inspect_snapshot.calls if record.name == "ABS"]
    assert calls and calls[0].signature is not None
    assert calls[0].signature[0].name == "Argument"


def test_inspect_output_contracts_stay_ordered_and_match_index_facts(
    project: SyntheticProject,
    capsys: pytest.CaptureFixture[str],
) -> None:
    snapshot = capture_inspect_index_snapshot(project)
    modules = _inspect_json(
        capsys,
        project,
        "modules",
        "--target",
        project.program_target,
        "--module",
        f"{project.program_target}.FirstOuter.*",
        "--limit",
        "4",
    )
    assert modules["command"] == "inspect modules"
    assert modules["module_filter"] == [f"{project.program_target}.FirstOuter.*"]
    module_records = _records(modules)
    assert module_records
    assert modules["count"] == len(module_records)
    assert modules == _inspect_json(
        capsys,
        project,
        "modules",
        "--target",
        project.program_target,
        "--module",
        f"{project.program_target}.FirstOuter.*",
        "--limit",
        "4",
    )

    mappings = _inspect_json(capsys, project, "mappings", "--target", project.program_target, "--limit", "3")
    assert mappings["count"] == 3
    assert len(_records(mappings)) == 3

    symbol = _inspect_json(
        capsys,
        project,
        "symbol",
        "--target",
        project.program_target,
        "--name",
        "LocalData",
        "--limit",
        "1",
    )
    symbol_records = _records(symbol)
    assert len(symbol_records) == 1
    symbol_record = symbol_records[0]
    definition = next(
        record for record in snapshot.definitions if record.name == "LocalData" and record.kind == "variable"
    )
    assert symbol_record["canonical_path"] == definition.canonical_path
    assert symbol_record["line"] == definition.line
    assert symbol_record["column"] == definition.column

    references = _inspect_json(
        capsys,
        project,
        "references",
        "--target",
        project.program_target,
        "--name",
        "SharedValue",
        "--limit",
        "5",
    )
    reference_records = _records(references)
    assert reference_records
    reference_record = reference_records[0]
    shared_definition = next(
        record for record in snapshot.definitions if record.name == "SharedValue" and record.kind == "variable"
    )
    assert reference_record["canonical_path"] == shared_definition.canonical_path

    calls = _inspect_json(
        capsys,
        project,
        "calls",
        "--target",
        project.program_target,
        "--name",
        "ABS",
    )
    call_records = _records(calls)
    assert len(call_records) == 1
    call_record = call_records[0]
    call_snapshot = next(record for record in snapshot.calls if record.name == "ABS")
    assert call_record["name"] == call_snapshot.name
    assert call_record["call_kind"] == call_snapshot.call_kind
    assert call_record["module_path"] == list(call_snapshot.module_path)
    parameters_raw = call_record["parameters"]
    assert isinstance(parameters_raw, list)
    parameters = [_mapping(item) for item in cast(list[object], parameters_raw)]
    assert parameters
    parameter = parameters[0]
    assert call_snapshot.signature is not None
    assert parameter["name"] == call_snapshot.signature[0].name
    assert parameter["datatype"] == call_snapshot.signature[0].datatype
    assert parameter["direction"] == call_snapshot.signature[0].direction


def test_review_changes_are_stable_and_review_records_stage_timings(
    project: SyntheticProject,
    tmp_path: Path,
) -> None:
    cfg = config_for_project(project)
    first = generate_change_review(cfg, project.program_target, output_dir=tmp_path / "first")
    second = generate_change_review(cfg, project.program_target, output_dir=tmp_path / "second")

    assert first.html_path.is_file()
    first_changes = capture_review_changes(first)
    assert first_changes
    assert capture_review_changes(second) == first_changes
    assert any(change.kind == "expression_changed" for change in first_changes)
    stages = first.stage_timings.to_dict()
    assert {
        "load",
        "parser_load",
        "validate",
        "index",
        "snapshot_query_build",
        "references_off_build",
        "references_on_build",
        "code_model",
        "diff",
        "relevance",
        "artifact_write",
        "ast_cache_decode",
        "ast_cache_freeze",
    } <= set(stages)
    assert all(duration >= 0.0 for duration in stages.values())
    assert first.stage_timings.duration_ms(PipelineStage.LOAD) >= 0.0
    assert first.counters.parser_cache_enabled is True
    assert first.counters.entries_stated > 0
    assert first.counters.root_listings > 0
    assert first.counters.ast_cache_hits + first.counters.ast_cache_misses > 0

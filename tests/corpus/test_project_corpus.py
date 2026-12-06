"""Execute the project corpus manifests through the production pipeline.

The workspace family loads one ``.s`` fixture per case. A project case names a
checked-in ``.slproj`` instead, so the run covers what a single file cannot:
several library roots, a library that depends on another library that a program
depends on, a library target whose reverse consumers join the picture, and a
dependency that is absent.

For every case the runner asserts:

- the project loaded without warnings;
- the selected analyzers are exactly the manifest list and the project file's
  list, in that order;
- the non-pseudo targets, their order, and which are libraries;
- each target's loaded unit closure and unavailable libraries;
- each target's exact rule counts, finding count, and the run's total;
- the declared load failures;
- the forbidden finding ids and module-path prefixes;
- the exit status a declared case must produce.

Counts are exact rather than "at least" on purpose. The project family has no
subset escape hatch, so a change that adds, drops, or moves a finding is
visible as a failing case.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from sattlint.application.checks_results import ChecksRunResult
from tests.corpus.corpus_rules import analyzer_id_for_label
from tests.corpus.project_harness import (
    ProjectCorpusRun,
    ProjectExpectation,
    ProjectFailureExpectation,
    ProjectManifest,
    ProjectTargetExpectation,
    all_finding_records,
    finding_count_for_target,
    loaded_units,
    resolve_project_path,
    rule_counts_for_target,
    run_project,
    target_result,
    total_finding_count,
    unavailable_libraries,
)

MANIFESTS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "manifests"


def _load_project_manifests() -> list[tuple[Path, ProjectManifest]]:
    manifests: list[tuple[Path, ProjectManifest]] = []
    for path in sorted(MANIFESTS_DIR.glob("*.json")):
        payload: ProjectManifest = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("mode") != "project":
            continue
        manifests.append((path, payload))
    return manifests


_PROJECT_MANIFESTS = _load_project_manifests()


def _expected_rule_counts(rule_counts: dict[str, int]) -> Counter[str]:
    """Resolve a manifest's corpus labels to the analyzer finding ids."""
    return Counter({analyzer_id_for_label(label): count for label, count in rule_counts.items()})


def _assert_target(run: ProjectCorpusRun, expected: ProjectTargetExpectation) -> None:
    name = expected["name"]
    actual = target_result(run, name)
    assert actual.is_library is expected["is_library"], f"{name}: library classification changed"
    assert loaded_units(run, name) == tuple(expected["loaded_units"]), f"{name}: loaded unit closure changed"
    assert unavailable_libraries(run, name) == tuple(expected["missing_dependencies"]), (
        f"{name}: unavailable library set changed"
    )
    assert rule_counts_for_target(run, name) == _expected_rule_counts(expected["rule_counts"]), (
        f"{name}: exact rule counts changed"
    )
    assert finding_count_for_target(run, name) == expected["finding_count"], f"{name}: finding count changed"


def _assert_failures(result: ChecksRunResult, expected: list[ProjectFailureExpectation]) -> None:
    actual = result.failures
    assert len(actual) == len(expected), f"load failure count {len(actual)} != expected {len(expected)}"
    for actual_failure, expected_failure in zip(actual, expected, strict=True):
        assert actual_failure.target_name == expected_failure["target"]
        assert actual_failure.kind == expected_failure["kind"]
        assert actual_failure.line == expected_failure["line"]
        assert actual_failure.column == expected_failure["column"]
        assert expected_failure["message_contains"] in actual_failure.message, (
            f"{actual_failure.target_name}: failure message {actual_failure.message!r} does not contain "
            f"{expected_failure['message_contains']!r}"
        )


def _assert_exit_status(result: ChecksRunResult, expected: int) -> None:
    """Assert the result fields the headless analyze exit mapping reads.

    The CLI maps a cancelled run to 130, and any partial load failure or
    analyzer failure to 2. Otherwise it applies the findings threshold, which a
    corpus run keeps at ``none`` so only the failure dimension can decide the
    status. The mapping lives in a private CLI helper; importing it would add a
    private-use suppression this change does not own, so the fields it reads
    are asserted directly.
    """
    if expected == 0:
        assert not result.cancelled
        assert not result.failures
        assert not result.analyzer_failures
        return
    assert expected == 2, f"unsupported project case exit status {expected}"
    assert result.failures or result.analyzer_failures


def _assert_forbidden(run: ProjectCorpusRun, expectation: ProjectExpectation) -> None:
    records = all_finding_records(run)
    emitted = {record.finding_id for record in records}
    forbidden = {analyzer_id_for_label(label) for label in expectation["forbidden_finding_ids"]}
    assert not (emitted & forbidden), f"forbidden finding ids were emitted: {sorted(emitted & forbidden)}"

    for raw_prefix in expectation["forbidden_paths"]:
        prefix = tuple(raw_prefix)
        assert prefix, "a forbidden module-path prefix must not be empty"
        for record in records:
            assert record.module_path[: len(prefix)] != prefix, (
                f"finding {record.finding_id!r} sits under forbidden path {prefix!r}"
            )


@pytest.mark.parametrize(
    "manifest_path,manifest",
    [pytest.param(path, manifest, id=manifest["case_id"]) for path, manifest in _PROJECT_MANIFESTS],
)
def test_project_manifest_run(manifest_path: Path, manifest: ProjectManifest) -> None:
    """A project case matches its pinned targets, findings, failures, and status."""
    run = run_project(resolve_project_path(manifest_path, manifest))
    expectation = manifest["expectation"]

    # Checked-in corpus projects keep relative paths so they run from any
    # checkout. The loader resolves them and warns that a save would rewrite
    # them as absolute paths; that migration notice is the only accepted one.
    assert all("will be written as an absolute path on the next save" in warning for warning in run.project.warnings), (
        f"project load produced unexpected warnings: {run.project.warnings}"
    )
    assert list(run.result.selected_analyzers) == expectation["selected_analyzers"]
    assert list(run.project.analyzers) == expectation["selected_analyzers"]

    actual_targets = [target for target in run.result.targets if not target.is_pseudo]
    assert [target.target_name for target in actual_targets] == [
        expected["name"] for expected in expectation["targets"]
    ]

    for expected_target in expectation["targets"]:
        _assert_target(run, expected_target)

    if not expectation["targets"]:
        # A target whose load fails has no analyzed result and no completeness
        # entry, so its failure record is the whole outcome for it.
        assert run.result.completeness == ()

    assert total_finding_count(run) == expectation["total_finding_count"]
    _assert_forbidden(run, expectation)
    _assert_failures(run.result, expectation.get("failures", []))
    _assert_exit_status(run.result, expectation["exit_status"])


def test_project_manifest_inventory_is_complete() -> None:
    """Every project manifest is collected, uniquely named, and points at a project."""
    assert _PROJECT_MANIFESTS, "expected at least one project corpus manifest"

    case_ids = [manifest["case_id"] for _path, manifest in _PROJECT_MANIFESTS]
    assert len(case_ids) == len(set(case_ids)), f"duplicate project case ids: {case_ids}"

    for path, manifest in _PROJECT_MANIFESTS:
        assert path.stem == manifest["case_id"], f"{path.name}: case id does not match the file name"
        project_path = resolve_project_path(path, manifest)
        assert project_path.is_file(), f"{manifest['case_id']}: project file missing: {project_path}"

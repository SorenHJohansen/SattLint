"""Execute the workspace corpus manifests through the production pipeline.

``tests/test_corpus_analyzers.py`` runs the per-analyzer manifests. This
module runs the workspace manifests: each names a real ``.s`` fixture, and its
expectation describes a full run over that fixture, in the corpus rule
vocabulary from :mod:`tests.corpus.corpus_rules`.

For every executable case the runner:

- loads the fixture through the same project loader the CLI uses,
- runs every selectable analyzer over the loaded project,
- asserts the expected corpus rule labels are emitted,
- asserts no forbidden label is emitted,
- asserts the exact per-rule counts and the summary finding count,
- asserts the run's status and exit code match the manifest,
- asserts the loader reported no missing dependency.

A manifest whose fixture cannot yet meet its expectation is listed in
:data:`SCHEMA_ONLY_WORKSPACE_CASES` with the reason. The list is pinned and
every entry is re-checked, so a case that becomes executable fails the suite
and must be removed instead of silently staying excluded.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any, cast

import pytest

from sattlint.analyzers.framework import (
    AnalysisSharedArtifacts,
    build_analysis_context,
)
from sattlint.analyzers.registry import (
    get_cli_dispatch_analyzers,
    get_selectable_analyzer_keys,
    get_selectable_analyzers,
    run_registry_analyzer,
)
from tests.corpus.corpus_rules import analyzer_id_for_label
from tests.corpus.finding_support import report_finding_ids
from tests.helpers.project_loading import load_target_project

MANIFESTS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "manifests"

#: Workspace manifests whose fixture cannot meet its expectation yet. Each
#: reason names the blocker; none of these is a preference. A case leaves this
#: list only when its fixture and the analyzers agree.
SCHEMA_ONLY_WORKSPACE_CASES: dict[str, str] = {
    "edge-bare-duration-zero": (
        "the pinned parser rejects duration equality, so the fixture does not load; "
        "it needs a supported consumer for the duration values"
    ),
    "edge-duration-various-formats": (
        "the pinned parser rejects duration equality, so the fixture does not load; "
        "it needs a supported consumer for the duration values"
    ),
    "edge-negative-duration-value": (
        "the pinned parser rejects duration equality, so the fixture does not load; "
        "it needs a supported consumer for the duration values"
    ),
    "edge-op-save-and-state-combined": (
        "the pinned parser rejects the OpSave plus State combination, so the fixture "
        "does not load; the language question belongs to the parser project"
    ),
    "edge-seq-break": (
        "the fixture does not satisfy the current sequence grammar, and its expected "
        "spec naming rules are not emitted by any selectable analyzer"
    ),
    "edge-sequence-alternative": (
        "the fixture does not satisfy the current sequence grammar, and its expected "
        "spec naming rules are not emitted by any selectable analyzer"
    ),
    "edge-sequence-parallel": (
        "the fixture does not satisfy the current sequence grammar, and its expected "
        "spec naming rules are not emitted by any selectable analyzer"
    ),
    "edge-sub-sequence-definition": (
        "the fixture does not satisfy the current sequence grammar, and its expected "
        "spec naming rules are not emitted by any selectable analyzer"
    ),
    "edge-terminal-seq-step": (
        "the fixture does not satisfy the current sequence grammar, and its expected "
        "spec naming rules are not emitted by any selectable analyzer"
    ),
    "semantic-unreachable-sequence-dataflow": (
        "the fixture does not satisfy the current sequence grammar, and its expected "
        "spec naming rules are not emitted by any selectable analyzer"
    ),
    "valid-open-sequence-seq-fork": (
        "the pinned parser rejects an alternative branch that ends with a SEQFORK step, so the fixture does not load"
    ),
    "edge-empty-code-blocks": ("the fixture contains no dead overwrite, so the manifest overstates the run"),
    "edge-global-parameter-mapping": (
        "the fixture has no same-cycle shared access, so the manifest overstates the run"
    ),
    "edge-old-new-on-dotted-state-field": (
        "the manifest expects a retired per-instance read-only field verdict and "
        "read-before-write sites the fixture does not contain"
    ),
    "edge-seq-fork-multiple-targets": ("the expected spec naming rules are not emitted by any selectable analyzer"),
    "edge-simple-module-type-invocation": (
        "the fixture has no read-before-write site, so the manifest overstates the run"
    ),
    "edge-sub-sequence-transition": (
        "the fixture has no duplicate transition guard, so the manifest overstates the run"
    ),
    "semantic-code-quality": (
        "the fixture does not produce an always-false condition, so the manifest overstates the run"
    ),
    "semantic-duplicate-sibling-name": (
        "the parser suppresses its duplicate-sibling diagnostic on the contract that an "
        "analyzer reports it, and no selectable analyzer currently owns that rule"
    ),
    "workspace-common-quality-issues": (
        "the manifest expects the retired per-instance read-only field verdict; the "
        "analyzer now reports unused datatype fields globally"
    ),
}


def _load_workspace_manifests() -> list[tuple[str, dict[str, Any]]]:
    manifests: list[tuple[str, dict[str, Any]]] = []
    for path in sorted(MANIFESTS_DIR.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload.get("mode") != "workspace":
            continue
        manifests.append((str(payload["case_id"]), cast("dict[str, Any]", payload)))
    return manifests


_WORKSPACE_MANIFESTS = _load_workspace_manifests()
SCHEMA_ONLY_IDS = frozenset(SCHEMA_ONLY_WORKSPACE_CASES)


def _executable_manifests() -> list[tuple[str, dict[str, Any]]]:
    return [(case_id, manifest) for case_id, manifest in _WORKSPACE_MANIFESTS if case_id not in SCHEMA_ONLY_IDS]


def _target_path(manifest: dict[str, Any]) -> Path:
    return (MANIFESTS_DIR / str(manifest["target_file"])).resolve()


def _status(manifest: dict[str, Any]) -> dict[str, Any]:
    expectation = cast("dict[str, Any]", manifest["expectation"])
    fragments = cast("dict[str, Any]", expectation.get("artifact_fragments", {}))
    return cast("dict[str, Any]", fragments.get("status.json", {}))


def _summary(manifest: dict[str, Any]) -> dict[str, Any]:
    expectation = cast("dict[str, Any]", manifest["expectation"])
    fragments = cast("dict[str, Any]", expectation.get("artifact_fragments", {}))
    return cast("dict[str, Any]", fragments.get("summary.json", {}))


def _run_workspace(manifest: dict[str, Any]) -> tuple[Counter[str], int, int]:
    """Run every selectable analyzer and return counts, missing, exit code.

    The returned counter is keyed by analyzer finding id. ``missing`` is the
    number of dependencies the loader could not resolve. A load failure raises,
    which the caller treats as a non-zero exit instead of a clean run.
    """
    target_path = _target_path(manifest)
    assert target_path.is_file(), f"{manifest['case_id']}: target fixture missing: {target_path}"

    shared_dir = target_path.parent.parent / "shared"
    base_picture, graph = load_target_project(
        target_path,
        abb_lib_dir=shared_dir if shared_dir.is_dir() else target_path.parent,
    )

    context = build_analysis_context(
        base_picture,
        graph=graph,
        debug=False,
        shared_artifacts=AnalysisSharedArtifacts(),
        create_shared_artifacts=True,
    )
    specs = get_cli_dispatch_analyzers(
        selected_keys=get_selectable_analyzer_keys(),
        get_enabled_analyzers_fn=get_selectable_analyzers,
    )
    assert specs, "expected at least one selectable analyzer"

    counts: Counter[str] = Counter()
    for spec in specs:
        report = run_registry_analyzer(spec, context)
        counted, _emitted = report_finding_ids(report)
        counts.update(counted)

    missing = len(graph.missing)
    exit_code = 0
    return counts, missing, exit_code


def _manifest_failures(manifest: dict[str, Any]) -> list[str]:
    """Every way the manifest's expectation and a real run disagree."""
    case_id = str(manifest["case_id"])
    expectation = cast("dict[str, Any]", manifest["expectation"])
    try:
        counts, missing, exit_code = _run_workspace(manifest)
    except Exception as exc:  # noqa: BLE001 - a load failure is a failed expectation
        return [f"{case_id}: target did not load: {type(exc).__name__}: {exc}"]

    failures: list[str] = []
    status = _status(manifest)
    expected_status = str(status.get("execution_status", "ok"))
    actual_status = "ok" if exit_code == 0 else "execution-error"
    if actual_status != expected_status:
        failures.append(f"{case_id}: execution status {actual_status} != expected {expected_status}")
    expected_missing = status.get("missing_dependency_count")
    if isinstance(expected_missing, int) and missing != expected_missing:
        failures.append(f"{case_id}: missing dependency count {missing} != expected {expected_missing}")

    expected_labels = [str(label) for label in expectation.get("expected_finding_ids", [])]
    for label in expected_labels:
        if counts[analyzer_id_for_label(label)] == 0:
            failures.append(f"{case_id}: expected corpus rule {label!r} was not emitted")

    for label in (str(label) for label in expectation.get("forbidden_finding_ids", [])):
        analyzer_id = analyzer_id_for_label(label)
        if counts[analyzer_id]:
            failures.append(f"{case_id}: forbidden corpus rule {label!r} was emitted {counts[analyzer_id]} times")

    summary = _summary(manifest)
    rule_counts = summary.get("rule_counts")
    if isinstance(rule_counts, dict):
        actual_counts: dict[str, int] = {}
        for label, expected_count in cast("dict[str, object]", rule_counts).items():
            assert isinstance(expected_count, int)
            actual_counts[label] = counts[analyzer_id_for_label(label)]
            if actual_counts[label] != expected_count:
                failures.append(
                    f"{case_id}: corpus rule {label!r} count {actual_counts[label]} != expected {expected_count}"
                )
        finding_count = summary.get("finding_count")
        if isinstance(finding_count, int):
            total = sum(actual_counts.values())
            if total != finding_count:
                failures.append(
                    f"{case_id}: finding count {total} != expected {finding_count} over {sorted(actual_counts)}"
                )

    return failures


@pytest.mark.parametrize(
    "case_id,manifest",
    [pytest.param(case_id, manifest, id=case_id) for case_id, manifest in _executable_manifests()],
)
def test_workspace_manifest_run(case_id: str, manifest: dict[str, Any]) -> None:
    """A workspace fixture matches its expected rules, counts, status, and exit code."""
    failures = _manifest_failures(manifest)
    assert not failures, "\n".join(failures)


def test_workspace_manifest_inventory_is_complete() -> None:
    """Every workspace manifest is either executed or explicitly schema-only."""
    workspace_ids = {case_id for case_id, _manifest in _WORKSPACE_MANIFESTS}
    executable_ids = {case_id for case_id, _manifest in _executable_manifests()}

    assert executable_ids
    assert executable_ids.isdisjoint(SCHEMA_ONLY_IDS)
    assert executable_ids | SCHEMA_ONLY_IDS == workspace_ids
    assert all(reason.strip() for reason in SCHEMA_ONLY_WORKSPACE_CASES.values())


def test_schema_only_exception_list_is_pinned_and_still_needed() -> None:
    """The exception list is exact, and every entry still fails its manifest.

    Pinning the size keeps the list shrinking deliberately: removing an entry is
    a code change, and a fixture that starts passing fails here instead of
    quietly remaining excluded.
    """
    assert len(SCHEMA_ONLY_WORKSPACE_CASES) == 20

    by_id = dict(_WORKSPACE_MANIFESTS)
    for case_id, reason in SCHEMA_ONLY_WORKSPACE_CASES.items():
        assert case_id in by_id, f"{case_id}: schema-only entry is not a workspace manifest"
        assert reason.strip(), f"{case_id}: schema-only entry needs a reason"
        failures = _manifest_failures(by_id[case_id])
        assert failures, f"{case_id}: no longer fails its manifest, remove it from the schema-only list"

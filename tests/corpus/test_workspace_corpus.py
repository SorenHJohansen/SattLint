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
- asserts the exact per-rule counts and the full run finding count,
- asserts the loader reported no missing dependency.

The rule comparison is exact: every finding the run emits must be named in
``rule_counts`` or listed in ``unpinned_finding_ids``. The unpinned list is a
documented subset decision, not a loophole. Every id it names must actually be
emitted, so a stale entry fails, and its count is still asserted through the
finding total.

A manifest whose fixture cannot yet meet its expectation is listed in
:data:`SCHEMA_ONLY_WORKSPACE_CASES` with a blocked category and a reason. The
list is pinned and every entry is re-checked against the observed failure
category, so a case that becomes executable or fails for a different reason
fails the suite instead of silently staying excluded.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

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
from tests.corpus.manifest_support import is_object_table, object_table, string_list
from tests.helpers.project_loading import load_target_project

MANIFESTS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "manifests"

#: The observed failure classes a parked case can report. A parked case names
#: the class it is blocked by, and the suite fails if the real run reports a
#: different class.
FailureCategory = Literal["load", "missing-dependency", "finding-expectation"]


@dataclass(frozen=True)
class ManifestFailure:
    """One way a manifest's expectation and a real run disagree."""

    category: FailureCategory
    detail: str


@dataclass(frozen=True)
class SchemaOnlyCase:
    """A workspace manifest that cannot execute yet, and why it is blocked."""

    blocked_by: FailureCategory
    reason: str


#: Workspace manifests whose fixture cannot meet its expectation yet. Each
#: reason names the blocker; none of these is a preference. A case leaves this
#: list only when its fixture and the analyzers agree.
SCHEMA_ONLY_WORKSPACE_CASES: dict[str, SchemaOnlyCase] = {
    "edge-op-save-and-state-combined": SchemaOnlyCase(
        blocked_by="load",
        reason=(
            "the parser rejects the OpSave plus State variable combination, so the "
            "fixture does not load; the language question belongs to the parser project"
        ),
    ),
    "edge-terminal-seq-step": SchemaOnlyCase(
        blocked_by="load",
        reason=(
            "the grammar requires a sequence to close with a transition, so a "
            "terminal SEQSTEP does not load; the terminal step is the edge and "
            "cannot be replaced without losing it"
        ),
    ),
    "semantic-unreachable-sequence-dataflow": SchemaOnlyCase(
        blocked_by="load",
        reason=(
            "the sequence grammar requires steps and transitions to alternate, so the "
            "fixture does not load before any finding is produced"
        ),
    ),
    "edge-global-parameter-mapping": SchemaOnlyCase(
        blocked_by="finding-expectation",
        reason=(
            "no selectable analyzer distinguishes a GLOBAL-mapped source from a normal "
            "mapping, so the intended hidden-global-coupling finding is absent and "
            "removing the GLOBAL keyword changes no finding"
        ),
    ),
    "semantic-code-quality": SchemaOnlyCase(
        blocked_by="finding-expectation",
        reason=(
            "the fixture produces no always-false condition, and its "
            "condition-always-true count is 1 rather than the expected 2"
        ),
    ),
    "semantic-duplicate-sibling-name": SchemaOnlyCase(
        blocked_by="finding-expectation",
        reason=(
            "the parser suppresses its duplicate-sibling diagnostic on the contract that "
            "an analyzer reports it, and no selectable analyzer currently owns that rule"
        ),
    ),
    "workspace-common-quality-issues": SchemaOnlyCase(
        blocked_by="finding-expectation",
        reason=(
            "the manifest expects the retired per-instance read-only field verdict, "
            "while the analyzer now reports unused datatype fields globally"
        ),
    ),
}


@dataclass(frozen=True)
class WorkspaceRun:
    """What one completed workspace run observed."""

    counts: Counter[str]
    missing_dependency_count: int


def _load_workspace_manifests() -> list[tuple[str, dict[str, object]]]:
    manifests: list[tuple[str, dict[str, object]]] = []
    for path in sorted(MANIFESTS_DIR.glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not is_object_table(payload) or payload.get("mode") != "workspace":
            continue
        manifests.append((str(payload["case_id"]), payload))
    return manifests


_WORKSPACE_MANIFESTS = _load_workspace_manifests()
SCHEMA_ONLY_IDS = frozenset(SCHEMA_ONLY_WORKSPACE_CASES)


def _executable_manifests() -> list[tuple[str, dict[str, object]]]:
    return [(case_id, manifest) for case_id, manifest in _WORKSPACE_MANIFESTS if case_id not in SCHEMA_ONLY_IDS]


def _target_path(manifest: dict[str, object]) -> Path:
    return (MANIFESTS_DIR / str(manifest["target_file"])).resolve()


def _status(manifest: dict[str, object]) -> dict[str, object]:
    expectation = object_table(manifest["expectation"], context="manifest expectation")
    fragments = object_table(expectation.get("artifact_fragments", {}), context="artifact fragments")
    return object_table(fragments.get("status.json", {}), context="status artifact")


def _summary(manifest: dict[str, object]) -> dict[str, object]:
    expectation = object_table(manifest["expectation"], context="manifest expectation")
    fragments = object_table(expectation.get("artifact_fragments", {}), context="artifact fragments")
    return object_table(fragments.get("summary.json", {}), context="summary artifact")


def _unpinned_labels(manifest: dict[str, object]) -> list[str]:
    expectation = object_table(manifest["expectation"], context="manifest expectation")
    return string_list(expectation.get("unpinned_finding_ids", []), context="unpinned_finding_ids")


def _run_workspace(manifest: dict[str, object]) -> WorkspaceRun:
    """Run every selectable analyzer and return the observed result.

    The returned counter is keyed by analyzer finding id. A load failure raises,
    which the caller reports as a load failure instead of a clean run, so the
    runner never claims a status it did not observe.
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

    return WorkspaceRun(counts=counts, missing_dependency_count=len(graph.diagnostics.missing))


def _declared_counts(
    manifest: dict[str, object],
    failures: list[ManifestFailure],
) -> tuple[Counter[str], dict[str, str]]:
    """Resolve the manifest's rule labels to one expected count per finding id."""
    case_id = str(manifest["case_id"])
    rule_counts = _summary(manifest).get("rule_counts")
    declared: Counter[str] = Counter()
    labels: dict[str, str] = {}
    if not is_object_table(rule_counts):
        return declared, labels

    for label, expected_count in rule_counts.items():
        if not isinstance(expected_count, int) or isinstance(expected_count, bool):
            failures.append(
                ManifestFailure("finding-expectation", f"{case_id}: corpus rule {label!r} count is not an integer")
            )
            continue
        finding_id = analyzer_id_for_label(label)
        if finding_id in declared:
            failures.append(
                ManifestFailure(
                    "finding-expectation",
                    f"{case_id}: corpus rules {labels[finding_id]!r} and {label!r} both resolve to {finding_id!r}",
                )
            )
            continue
        declared[finding_id] = expected_count
        labels[finding_id] = label
    return declared, labels


def _finding_failures(manifest: dict[str, object], run: WorkspaceRun) -> list[ManifestFailure]:
    """Every finding expectation the run disagrees with."""
    case_id = str(manifest["case_id"])
    expectation = object_table(manifest["expectation"], context="manifest expectation")
    failures: list[ManifestFailure] = []

    for label in string_list(expectation.get("expected_finding_ids", []), context="expected_finding_ids"):
        if run.counts[analyzer_id_for_label(label)] == 0:
            failures.append(
                ManifestFailure("finding-expectation", f"{case_id}: expected corpus rule {label!r} was not emitted")
            )

    for label in string_list(expectation.get("forbidden_finding_ids", []), context="forbidden_finding_ids"):
        finding_id = analyzer_id_for_label(label)
        if run.counts[finding_id]:
            failures.append(
                ManifestFailure(
                    "finding-expectation",
                    f"{case_id}: forbidden corpus rule {label!r} was emitted {run.counts[finding_id]} times",
                )
            )

    unpinned_ids = [analyzer_id_for_label(label) for label in _unpinned_labels(manifest)]
    if not is_object_table(_summary(manifest).get("rule_counts")) and not unpinned_ids:
        failures.append(
            ManifestFailure(
                "finding-expectation",
                f"{case_id}: manifest names no rule counts and no unpinned findings",
            )
        )
        return failures

    declared, labels = _declared_counts(manifest, failures)

    for finding_id in unpinned_ids:
        if finding_id in declared:
            failures.append(
                ManifestFailure(
                    "finding-expectation",
                    f"{case_id}: unpinned finding {finding_id!r} is also named in rule_counts",
                )
            )
        if run.counts[finding_id] == 0:
            failures.append(
                ManifestFailure(
                    "finding-expectation",
                    f"{case_id}: unpinned finding {finding_id!r} was not emitted, remove the stale entry",
                )
            )

    allowed = set(declared) | set(unpinned_ids)
    for finding_id, actual_count in sorted(run.counts.items()):
        if finding_id not in allowed:
            failures.append(
                ManifestFailure(
                    "finding-expectation",
                    f"{case_id}: unexpected finding {finding_id!r} was emitted {actual_count} times; "
                    "name it in rule_counts or unpinned_finding_ids",
                )
            )

    for finding_id, expected_count in declared.items():
        actual_count = run.counts[finding_id]
        if actual_count != expected_count:
            failures.append(
                ManifestFailure(
                    "finding-expectation",
                    f"{case_id}: corpus rule {labels[finding_id]!r} count {actual_count} != expected {expected_count}",
                )
            )

    summary = _summary(manifest)
    finding_count = summary.get("finding_count")
    if finding_count is None:
        failures.append(ManifestFailure("finding-expectation", f"{case_id}: manifest declares no finding_count"))
    elif not isinstance(finding_count, int) or isinstance(finding_count, bool):
        failures.append(ManifestFailure("finding-expectation", f"{case_id}: finding_count is not an integer"))
    else:
        expected_total = sum(declared.values()) + sum(run.counts[finding_id] for finding_id in set(unpinned_ids))
        if expected_total != finding_count:
            failures.append(
                ManifestFailure(
                    "finding-expectation",
                    f"{case_id}: finding count {expected_total} != expected {finding_count}",
                )
            )
    return failures


def _manifest_failures(manifest: dict[str, object]) -> list[ManifestFailure]:
    """Every way the manifest's expectation and a real run disagree."""
    case_id = str(manifest["case_id"])
    try:
        run = _run_workspace(manifest)
    except Exception as exc:  # noqa: BLE001 - a load failure is a failed expectation
        return [ManifestFailure("load", f"{case_id}: target did not load: {type(exc).__name__}: {exc}")]

    failures: list[ManifestFailure] = []
    expected_missing = _status(manifest).get("missing_dependency_count")
    if (
        isinstance(expected_missing, int)
        and not isinstance(expected_missing, bool)
        and run.missing_dependency_count != expected_missing
    ):
        failures.append(
            ManifestFailure(
                "missing-dependency",
                f"{case_id}: missing dependency count {run.missing_dependency_count} != expected {expected_missing}",
            )
        )

    failures.extend(_finding_failures(manifest, run))
    return failures


@pytest.mark.parametrize(
    "case_id,manifest",
    [pytest.param(case_id, manifest, id=case_id) for case_id, manifest in _executable_manifests()],
)
def test_workspace_manifest_run(case_id: str, manifest: dict[str, object]) -> None:
    """A workspace fixture matches its exact rule counts, total, and dependencies."""
    failures = _manifest_failures(manifest)
    assert not failures, "\n".join(failure.detail for failure in failures)


def test_workspace_manifest_inventory_is_complete() -> None:
    """Every workspace manifest is either executed or explicitly schema-only."""
    workspace_ids = {case_id for case_id, _manifest in _WORKSPACE_MANIFESTS}
    executable_ids = {case_id for case_id, _manifest in _executable_manifests()}

    assert executable_ids
    assert executable_ids.isdisjoint(SCHEMA_ONLY_IDS)
    assert executable_ids | SCHEMA_ONLY_IDS == workspace_ids
    assert all(case.reason.strip() for case in SCHEMA_ONLY_WORKSPACE_CASES.values())


def test_schema_only_exception_list_is_pinned_and_still_needed() -> None:
    """The exception list is exact, and every entry still fails for its named reason.

    Pinning the size keeps the list shrinking deliberately: removing an entry is
    a code change, and a fixture that starts passing fails here instead of
    quietly remaining excluded. A case that starts failing in a different class
    also fails here, so a new regression cannot hide behind a stale reason.
    """
    assert len(SCHEMA_ONLY_WORKSPACE_CASES) == 7

    by_id = dict(_WORKSPACE_MANIFESTS)
    for case_id, schema_case in SCHEMA_ONLY_WORKSPACE_CASES.items():
        assert case_id in by_id, f"{case_id}: schema-only entry is not a workspace manifest"
        assert schema_case.reason.strip(), f"{case_id}: schema-only entry needs a reason"
        failures = _manifest_failures(by_id[case_id])
        assert failures, f"{case_id}: no longer fails its manifest, remove it from the schema-only list"
        observed = {failure.category for failure in failures}
        assert observed == {schema_case.blocked_by}, (
            f"{case_id}: blocked by {sorted(observed)}, expected {schema_case.blocked_by!r}:\n"
            + "\n".join(failure.detail for failure in failures)
        )

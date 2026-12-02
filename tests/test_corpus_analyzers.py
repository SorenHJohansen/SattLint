"""Re-execute analyzer corpus manifests to verify analyzer correctness.

SattLint keeps a corpus of per-analyzer manifests under
``tests/fixtures/corpus/manifests``. A manifest is executable when its
``mode`` starts with ``analyzer-``. Each executable manifest pins a target
``.s`` fixture plus the finding ids an analyzer is expected to emit (and the
ids it must never emit), together with the summary counts a stored run would
report. This harness loads every executable manifest, runs the matching
analyzer over its target, and asserts the findings agree with the manifest
expectations.

The workspace manifests run in ``tests/corpus/test_workspace_corpus.py``; the
schema checks for every family live in ``tests/corpus/test_manifest_schema.py``.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from sattlint.analyzers.framework import (
    AnalysisContext,
    AnalysisSharedArtifacts,
    Report,
    build_analysis_context,
)
from sattlint.analyzers.registry import (
    get_registry_analyzer_spec,
    run_registry_analyzer,
)
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture
from tests.corpus.finding_support import analyzer_finding_id, report_finding_ids
from tests.corpus.manifest_support import is_object_table, object_table, string_list
from tests.helpers.project_loading import load_target_project

MANIFESTS_DIR = Path(__file__).resolve().parent / "fixtures" / "corpus" / "manifests"


def _load_manifests() -> list[tuple[str, dict[str, object]]]:
    manifests: list[tuple[str, dict[str, object]]] = []
    for path in sorted(MANIFESTS_DIR.glob("*.json")):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if not is_object_table(manifest) or not str(manifest.get("mode", "")).startswith("analyzer-"):
            continue
        manifests.append((str(manifest["case_id"]), manifest))
    return manifests


_MANIFESTS = _load_manifests()


def _target_path(manifest: dict[str, object]) -> Path:
    return (MANIFESTS_DIR / str(manifest["target_file"])).resolve()


def _analyzer_key(manifest: dict[str, object]) -> str:
    """The analyzer key the manifest pins.

    Analyzer manifests carry it on the ``status`` artifact; fall back to a
    top-level key or the analyzer-prefixed mode so a manifest cannot silently
    run the wrong analyzer.
    """
    expectation = object_table(manifest["expectation"], context="manifest expectation")
    fragments = object_table(expectation.get("artifact_fragments", {}), context="artifact fragments")
    status = object_table(fragments.get("status.json", {}), context="status artifact")
    key = status.get("analyzer_key")
    if not key:
        key = manifest.get("analyzer_key")
    if not key:
        key = str(manifest.get("mode", "")).removeprefix("analyzer-")
    return str(key)


def _load_target(manifest: dict[str, object]) -> tuple[BasePicture, ProjectGraph]:
    """Load the manifest's target fixture into ``(base_picture, graph)``."""
    target_path = _target_path(manifest)
    assert target_path.is_file(), f"{manifest['case_id']}: target fixture missing: {target_path}"

    shared_dir = target_path.parent.parent / "shared"
    return load_target_project(
        target_path,
        abb_lib_dir=shared_dir if shared_dir.is_dir() else target_path.parent,
    )


def _build_context(
    base_picture: BasePicture,
    graph: ProjectGraph,
    shared_artifacts: AnalysisSharedArtifacts,
) -> AnalysisContext:
    return build_analysis_context(
        base_picture,
        graph=graph,
        debug=False,
        shared_artifacts=shared_artifacts,
        create_shared_artifacts=True,
    )


def test_finding_id_prefers_the_rule_over_a_coarse_kind() -> None:
    """A rule-backed finding is matched by its rule id, never by its kind."""
    rule = SimpleNamespace(id="alarm.duplicate_tag")
    assert analyzer_finding_id(SimpleNamespace(rule=rule, kind="alarm")) == "alarm.duplicate_tag"
    assert analyzer_finding_id(SimpleNamespace(rule_id="read_before_write", kind="variables")) == "read_before_write"
    assert analyzer_finding_id(SimpleNamespace(kind="comment_code")) == "comment_code"


def _collect_findings(report: Report, case_id: str) -> tuple[set[str], list[str]]:
    """Return every emitted id plus one counted id per finding."""
    counted, emitted = report_finding_ids(report)
    for issue in report.issues:
        assert analyzer_finding_id(issue), f"{case_id}: finding has no rule id or kind: {issue!r}"
    return emitted, counted


def _run_analyzer(manifest: dict[str, object]) -> tuple[set[str], list[str]]:
    """Run the manifest's analyzer and return the emitted and counted ids."""
    base_picture, graph = _load_target(manifest)
    shared = AnalysisSharedArtifacts()
    spec = get_registry_analyzer_spec(_analyzer_key(manifest))

    context = _build_context(base_picture, graph, shared)
    report = run_registry_analyzer(spec, context)
    return _collect_findings(report, str(manifest["case_id"]))


@pytest.mark.parametrize(
    "case_id,manifest",
    [pytest.param(case_id, manifest, id=case_id) for case_id, manifest in _MANIFESTS],
)
def test_corpus_manifest_analyzer_run(case_id: str, manifest: dict[str, object]) -> None:
    """The analyzer matches the manifest's finding ids and summary counts."""
    expectation = object_table(manifest["expectation"], context="manifest expectation")
    expected = set(string_list(expectation.get("expected_finding_ids", []), context="expected_finding_ids"))
    forbidden = set(string_list(expectation.get("forbidden_finding_ids", []), context="forbidden_finding_ids"))

    emitted, counted = _run_analyzer(manifest)

    assert not (expected - emitted), f"{case_id}: expected finding ids not emitted: {sorted(expected - emitted)}"
    assert not (forbidden & emitted), f"{case_id}: forbidden finding ids emitted: {sorted(forbidden & emitted)}"

    fragments = object_table(expectation.get("artifact_fragments", {}), context="artifact fragments")
    summary = object_table(fragments.get("summary.json", {}), context="summary artifact")

    if "finding_count" in summary:
        assert len(counted) == summary["finding_count"], (
            f"{case_id}: finding count {len(counted)} != expected {summary['finding_count']}: {sorted(counted)}"
        )

    rule_counts = summary.get("rule_counts")
    if is_object_table(rule_counts):
        actual_counts = Counter(counted)
        assert dict(actual_counts) == rule_counts, (
            f"{case_id}: rule counts {dict(actual_counts)} != expected {rule_counts}"
        )

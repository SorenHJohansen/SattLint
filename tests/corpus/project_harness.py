"""Load a real multi-unit ``.slproj`` through the production analysis pipeline.

The project corpus family exists for behaviour a single-file fixture cannot
express: a library that depends on another library that a program depends on,
several library roots, a library target whose reverse consumers join the
picture, and a dependency that is absent. Each case names a checked-in
``.slproj`` and pins the exact run.

The harness uses the same seams the headless CLI uses:

- :func:`sattlint.project.io.load_project` reads the project file;
- :meth:`SattLintProjectFile.to_default_merged_config_dict` merges the project
  over the built-in defaults, so a developer's user configuration never enters
  a corpus run;
- :func:`sattlint.application.analyze.collect_checks_result` runs the selected
  analyzers with the cache and stored history off.

It never builds a parallel loader or a hand-assembled AST, because a corpus
result has to describe the production pipeline rather than a test copy of it.
The loaded unit closure is read from a second production load of the same
target, which is the only public seam that exposes the parser's closure without
re-implementing dependency traversal.

Exact counts are pinned on purpose. A case is a contract: a finding that
appears, disappears, or moves to another target fails the case instead of
silently widening what the suite accepts. The family deliberately has no
subset escape hatch.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict

from sattlint.application.analyze import collect_checks_result
from sattlint.application.checks_results import ChecksRunResult, ChecksTargetResult, TargetCompleteness
from sattlint.application.findings import AnalysisFinding
from sattlint.application.project import load_project as load_analyzed_target
from sattlint.config.types import ConfigDict
from sattlint.project.io import load_project
from sattlint.project.models import SattLintProjectFile
from sattlint.utils.casefolding import unit_equal
from tests.corpus.finding_support import FindingRecord, analysis_finding_records


class ProjectTargetExpectation(TypedDict):
    """The pinned behaviour of one loaded target."""

    name: str
    is_library: bool
    loaded_units: list[str]
    missing_dependencies: list[str]
    rule_counts: dict[str, int]
    finding_count: int


class ProjectFailureExpectation(TypedDict):
    """The pinned shape of one target load failure."""

    target: str
    kind: str
    line: int | None
    column: int | None
    message_contains: str


class ProjectExpectation(TypedDict):
    """Everything a project manifest pins about one run."""

    exit_status: int
    selected_analyzers: list[str]
    targets: list[ProjectTargetExpectation]
    total_finding_count: int
    forbidden_finding_ids: list[str]
    forbidden_paths: list[list[str]]
    failures: NotRequired[list[ProjectFailureExpectation]]


class ProjectManifest(TypedDict):
    """One corpus manifest in the project family."""

    case_id: str
    mode: str
    project_file: str
    expectation: ProjectExpectation


@dataclass(frozen=True, slots=True)
class ProjectCorpusRun:
    """A project file plus the run the production pipeline produced from it."""

    project: SattLintProjectFile
    config: ConfigDict
    result: ChecksRunResult

    @property
    def project_path(self) -> Path:
        return self.project.path


def resolve_project_path(manifest_path: Path, manifest: ProjectManifest) -> Path:
    """The project file a manifest names, relative to the manifest itself."""
    return (manifest_path.parent / manifest["project_file"]).resolve()


def run_project(project_path: Path) -> ProjectCorpusRun:
    """Run one checked-in project through the production analysis pipeline."""
    project = load_project(project_path)
    config = project.to_default_merged_config_dict()
    result = collect_checks_result(
        config,
        list(project.analyzers),
        use_cache=False,
        refresh_ast=True,
        persist_run=False,
        project_path=str(project.path),
    )
    return ProjectCorpusRun(project=project, config=config, result=result)


def target_result(run: ProjectCorpusRun, target_name: str) -> ChecksTargetResult:
    """The analyzed result for one target, matched case-insensitively."""
    for target in run.result.targets:
        if not target.is_pseudo and unit_equal(target.target_name, target_name):
            return target
    raise LookupError(f"{run.project.path}: target {target_name!r} has no analyzed result")


def target_completeness(run: ProjectCorpusRun, target_name: str) -> TargetCompleteness:
    """The load completeness record for one loaded target."""
    for completeness in run.result.completeness:
        if unit_equal(completeness.target_name, target_name):
            return completeness
    raise LookupError(f"{run.project.path}: target {target_name!r} has no completeness record")


def unavailable_libraries(run: ProjectCorpusRun, target_name: str) -> tuple[str, ...]:
    """The libraries the parser could not resolve for one loaded target."""
    return target_completeness(run, target_name).unavailable_libraries


def target_findings(run: ProjectCorpusRun, target_name: str) -> tuple[AnalysisFinding, ...]:
    """Every finding any selected analyzer produced for one target."""
    target = target_result(run, target_name)
    return tuple(finding for analyzer in target.analyzers for finding in analyzer.findings)


def target_finding_records(run: ProjectCorpusRun, target_name: str) -> tuple[FindingRecord, ...]:
    """One target's findings in the corpus assertion shape."""
    return analysis_finding_records(target_findings(run, target_name))


def all_finding_records(run: ProjectCorpusRun) -> tuple[FindingRecord, ...]:
    """Every finding in the run, including per-run analyzer results."""
    findings = tuple(
        finding for target in run.result.targets for analyzer in target.analyzers for finding in analyzer.findings
    )
    return analysis_finding_records(findings)


def rule_counts_for_target(run: ProjectCorpusRun, target_name: str) -> Counter[str]:
    """The exact finding-id counts for one target."""
    return Counter(record.finding_id for record in target_finding_records(run, target_name))


def finding_count_for_target(run: ProjectCorpusRun, target_name: str) -> int:
    """The number of findings one target produced."""
    return len(target_findings(run, target_name))


def total_finding_count(run: ProjectCorpusRun) -> int:
    """The number of findings the whole run produced."""
    return len(all_finding_records(run))


def loaded_units(run: ProjectCorpusRun, target_name: str) -> tuple[str, ...]:
    """The units one target's load closure contains, sorted by name.

    The closure comes from a second production load of the same target with
    ``refresh_ast`` set, so it never reads a developer's cached graph. The
    graph's parsed-program index is the loader's own record of every unit the
    target picture contains, including reverse library consumers for a library
    target.
    """
    _base_picture, graph = load_analyzed_target(
        run.config,
        target_name,
        refresh_ast=True,
        status_update_fn=lambda _line: None,
    )
    return tuple(sorted(graph.view.program_names()))


__all__ = [
    "ProjectCorpusRun",
    "ProjectExpectation",
    "ProjectFailureExpectation",
    "ProjectManifest",
    "ProjectTargetExpectation",
    "all_finding_records",
    "finding_count_for_target",
    "loaded_units",
    "resolve_project_path",
    "rule_counts_for_target",
    "run_project",
    "target_completeness",
    "target_finding_records",
    "target_findings",
    "target_result",
    "total_finding_count",
    "unavailable_libraries",
]

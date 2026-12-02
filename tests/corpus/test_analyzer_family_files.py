"""Real-file coverage for every selectable analyzer family.

Most analyzer tests build AST values by factory. A parser change that stops a
reference from lowering to the expected node shape can leave those tests green
while the analyzer never sees a real file. This module closes that gap with one
real ``.s`` fixture per file-driven family and one shared clean control:

- the clean control must produce no finding for the family (negative control);
- the violating fixture must produce exactly the pinned finding ids and counts
  when the family analyzer runs over the production-loaded project.

The ``icf`` family is driven by ``.icf`` configuration files rather than source
files, so it is recorded as non-file-driven instead of being given a misleading
``.s`` fixture. The inventory test keeps the two groups equal to the registry's
selectable set, so a new analyzer must be classified.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from sattlint.analyzers.framework import AnalysisSharedArtifacts, build_analysis_context
from sattlint.analyzers.registry import (
    get_registry_analyzer_spec,
    get_selectable_analyzer_keys,
    run_registry_analyzer,
)
from tests.corpus.finding_support import report_finding_ids
from tests.helpers.project_loading import load_target_project

ANALYZER_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "semantic" / "analyzer"
CLEAN_FIXTURE = ANALYZER_FIXTURES / "AnalyzerClean.s"

#: Analyzer key -> (violating fixture name, exact finding counts).
FILE_DRIVEN_FAMILIES: dict[str, tuple[str, Counter[str]]] = {
    "alarm-integrity": ("AlarmNeverCleared.s", Counter({"alarm.never_cleared": 1})),
    "comment-code": ("CommentedCode.s", Counter({"comment_code": 1})),
    "cyclomatic-complexity": (
        "ComplexModule.s",
        Counter({"equation.cyclomatic_complexity": 1, "module.cyclomatic_complexity": 1}),
    ),
    "dataflow": ("DataflowOverwrite.s", Counter({"dataflow.dead_overwrite": 1})),
    "datatype-fields": ("UnusedDatatypeField.s", Counter({"unused_datatype_field": 1})),
    "library-contracts": (
        "LibraryContracts.s",
        Counter({"library.io_name_mismatch": 1, "library.usage_value_invalid": 1}),
    ),
    "module-layout": ("OffGridModule.s", Counter({"module_layout.position_off_grid": 1})),
    "moduletype-usage": ("UnusedModuleType.s", Counter({"module.unused_type": 1})),
    "picture-display-paths": ("TestStringsDisplay.s", Counter({"picture_display_paths.unresolved": 1})),
    "same-cycle": ("SameCycRdWr.s", Counter({"same_cycle_parallel_read_write_hazard": 1})),
    "sfc": ("DuplicateGuard.s", Counter({"sfc_duplicate_transition_guard": 1})),
    "string-capacity": ("StringCapacity.s", Counter({"string_capacity.procedure_overflow": 1})),
    "string-style": ("StringStyle.s", Counter({"string_style.generic_copy": 1})),
    "variables": (
        "VariableNeverRead.s",
        Counter({"magic_number": 1, "never_read": 1, "read_only_non_const": 1}),
    ),
}

#: Analyzer key -> why the family is not driven by a ``.s`` fixture.
NON_FILE_DRIVEN_FAMILIES: dict[str, str] = {
    "icf": (
        "the analyzer runs once per session over configured .icf files and the programs "
        "they reference, so an .s file is not its input"
    ),
}


def _run_family(key: str, fixture: Path) -> tuple[Counter[str], int]:
    """Run one analyzer over one file through the production loader."""
    assert fixture.is_file(), f"{key}: fixture missing: {fixture}"
    shared_dir = fixture.parent.parent / "shared"
    base_picture, graph = load_target_project(
        fixture,
        abb_lib_dir=shared_dir if shared_dir.is_dir() else fixture.parent,
    )
    context = build_analysis_context(
        base_picture,
        graph=graph,
        debug=False,
        shared_artifacts=AnalysisSharedArtifacts(),
        create_shared_artifacts=True,
    )
    report = run_registry_analyzer(get_registry_analyzer_spec(key), context)
    counted, _emitted = report_finding_ids(report)
    return Counter(counted), len(counted)


def test_analyzer_family_inventory_is_complete() -> None:
    """Every selectable analyzer is either file-driven or explicitly classified."""
    selectable = set(get_selectable_analyzer_keys())
    classified = set(FILE_DRIVEN_FAMILIES) | set(NON_FILE_DRIVEN_FAMILIES)

    assert classified == selectable
    assert not (set(FILE_DRIVEN_FAMILIES) & set(NON_FILE_DRIVEN_FAMILIES))
    assert all(reason.strip() for reason in NON_FILE_DRIVEN_FAMILIES.values())
    assert len(FILE_DRIVEN_FAMILIES) == len(selectable) - len(NON_FILE_DRIVEN_FAMILIES)


@pytest.mark.parametrize("key", sorted(FILE_DRIVEN_FAMILIES), ids=sorted(FILE_DRIVEN_FAMILIES))
def test_family_clean_file_reports_nothing(key: str) -> None:
    """The negative control produces no finding for the family."""
    counts, total = _run_family(key, CLEAN_FIXTURE)

    assert total == 0, f"{key}: clean control emitted {dict(counts)}"


@pytest.mark.parametrize("key", sorted(FILE_DRIVEN_FAMILIES), ids=sorted(FILE_DRIVEN_FAMILIES))
def test_family_violating_file_reports_exact_counts(key: str) -> None:
    """The violating fixture produces exactly the pinned family findings."""
    fixture_name, expected = FILE_DRIVEN_FAMILIES[key]
    counts, total = _run_family(key, ANALYZER_FIXTURES / fixture_name)

    assert total == sum(expected.values())
    assert counts == expected

"""Real-file coverage for the ICF analyzer's scope and library-chain behavior.

The fixture is a small project: a program instances a module type declared in
``MiddleLib``, which itself holds an instance of a type declared in
``InnerLib``. Both units sit in one library root, and the ICF paths cross both
of them before they reach a variable, so a path can only resolve when the
parser loaded the whole chain.

The tests cover three things the fixture exists for:

- the analyzer asks for the ICF-referenced program only, and the parser's
  dependency closure brings both units;
- an in-scope program is validated against its full path;
- a program that is not an analysis target is never loaded, while the checks
  that do not need the AST still run.
"""

# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from pathlib import Path

import sattlint.analyzers.icf.analyzer as analyzer_module
from sattlint.analyzers.framework import SimpleReport
from sattlint.analyzers.icf.analyzer import analyze_icf_configuration
from sattlint.config.io import _merged_effective_config
from sattlint.config.types import ConfigDict
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture
from sattlint.project.io import load_project as load_project_file
from sattlint.project.loading import load_program_ast, load_program_asts
from sattlint.reporting.icf_report import ICFEntry
from sattlint.utils.casefolding import identifier_key, unit_key

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "semantic" / "analyzer" / "icf"
GAP_FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "corpus" / "semantic" / "analyzer" / "icf_cases"

_IN_SCOPE_TARGETS = ["IcfProgram", "MiddleLib", "InnerLib"]
_GAP_TARGETS = ["GapProgram", "GapLib"]


def _config_for(
    fixture_dir: Path,
    *,
    targets: list[str],
    include_library_root: bool = True,
) -> ConfigDict:
    return _merged_effective_config(
        {
            "program_dir": str(fixture_dir / "programs"),
            "other_lib_dirs": [str(fixture_dir / "libraries")] if include_library_root else [],
            "ABB_lib_dir": "",
            "mode": "draft",
            "debug": False,
            "analyzed_programs_and_libraries": targets,
            "icf_dir": str(fixture_dir / "channels"),
        }
    )


def _config(*, targets: list[str], include_library_root: bool = True) -> ConfigDict:
    return _config_for(FIXTURE_DIR, targets=targets, include_library_root=include_library_root)


def _analyze_with_recording(
    config: ConfigDict,
) -> tuple[SimpleReport, list[str], ProjectGraph | None]:
    requested: list[str] = []
    loaded_graph: list[ProjectGraph] = []

    def _batch_loader(cfg: ConfigDict, program_names: Sequence[str]) -> tuple[dict[str, BasePicture], ProjectGraph]:
        requested.extend(program_names)
        pictures, graph = load_program_asts(cfg, program_names)
        loaded_graph.append(graph)
        return pictures, graph

    report = analyze_icf_configuration(
        None,
        config=config,
        program_ast_loader=load_program_ast,
        program_ast_batch_loader=_batch_loader,
    )
    return report, requested, loaded_graph[0] if loaded_graph else None


def test_icf_fixture_loads_the_referenced_program_and_its_library_chain() -> None:
    report, requested, graph = _analyze_with_recording(_config(targets=_IN_SCOPE_TARGETS))

    # The analyzer names only the program the ICF lines reference. Both
    # units are dependencies, not extra requested programs.
    assert requested == ["IcfProgram"]
    assert graph is not None
    assert {"IcfProgram", "MiddleLib", "InnerLib"} <= set(graph.view.program_names())
    assert {"IcfProgram.s", "MiddleLib.s", "InnerLib.s"} <= {path.name for path in graph.view.source_files()}

    # The module types and the record are indexed from both hops.
    moduletype_names = {unit_key(item.name) for item in graph.view.loaded_moduletype_defs()}
    assert {unit_key("OuterType"), unit_key("InnerType")} <= moduletype_names
    assert unit_key("InnerStatus") in {unit_key(item.name) for item in graph.view.loaded_datatype_defs()}

    # The fixture cannot silently stop being a multi-library test.
    assert "MiddleLib" in (FIXTURE_DIR / "programs" / "IcfProgram.l").read_text(encoding="utf-8").split()
    assert "InnerLib" in (FIXTURE_DIR / "libraries" / "MiddleLib.l").read_text(encoding="utf-8").split()

    assert not any(issue.kind in {"icf.program_load_failed", "icf.unresolved_path"} for issue in report.issues)
    assert Counter(issue.kind for issue in report.issues) == Counter(
        {
            "icf.invalid_field_path": 1,
            "icf.unit_structure_drift": 1,
            "icf.value_prefix_inconsistency": 1,
            "icf.missing_journal_field": 2,
            "icf.unit_tag_mismatch": 1,
            "icf.group_tag_mismatch": 1,
        }
    )


def test_out_of_scope_lines_keep_only_the_checks_that_need_no_ast() -> None:
    # No loader is passed, so this also proves nothing in the file needs to be
    # loaded when every referenced program is out of scope.
    report = analyze_icf_configuration(
        None,
        config=_config(targets=["SomeOtherTarget"]),
    )

    counts = Counter(issue.kind for issue in report.issues)
    assert counts == Counter(
        {
            "icf.unit_tag_mismatch": 1,
            "icf.group_tag_mismatch": 1,
            "icf.missing_journal_field": 2,
            "icf.value_prefix_inconsistency": 1,
        }
    )
    # Path and structure checks need the program's AST, so they are absent.
    assert not any(
        issue.kind in {"icf.invalid_field_path", "icf.unit_structure_drift", "icf.unresolved_path"}
        for issue in report.issues
    )


def test_in_scope_program_without_its_library_root_reports_a_load_failure() -> None:
    report, requested, graph = _analyze_with_recording(_config(targets=_IN_SCOPE_TARGETS, include_library_root=False))

    assert requested == ["IcfProgram"]
    assert graph is None
    load_failures = [issue for issue in report.issues if issue.kind == "icf.program_load_failed"]
    assert [issue.module_path for issue in load_failures] == [["IcfProgram"]]


def test_scope_filter_is_case_insensitive() -> None:
    report, requested, _graph = _analyze_with_recording(_config(targets=["icfprogram"]))

    assert requested == ["IcfProgram"]
    assert report.issues
    assert all(issue.kind != "icf.program_load_failed" for issue in report.issues)


def test_in_scope_fixture_has_no_out_of_scope_findings_attributed_to_the_program() -> None:
    report, _requested, _graph = _analyze_with_recording(_config(targets=_IN_SCOPE_TARGETS))

    out_of_scope_issues = [issue for issue in report.issues if issue.module_path == ["ExternalProgram"]]
    assert {issue.kind for issue in out_of_scope_issues} == {
        "icf.unit_tag_mismatch",
        "icf.group_tag_mismatch",
        "icf.missing_journal_field",
    }


def test_fixture_project_file_matches_the_test_layout() -> None:
    project = load_project_file(FIXTURE_DIR / "icf_fixture.slproj")

    assert project.data["analyzed_programs_and_libraries"] == _IN_SCOPE_TARGETS
    assert project.data["program_dir"] == "programs"
    assert project.data["icf_dir"] == "channels"
    assert project.data["other_lib_dirs"] == ["libraries"]
    assert project.data["analyzers"] == ["icf"]


def test_gap_fixture_reports_unresolved_path_and_reference_case_mismatch() -> None:
    report, requested, graph = _analyze_with_recording(_config_for(GAP_FIXTURE_DIR, targets=_GAP_TARGETS))

    assert requested == ["GapProgram"]
    assert graph is not None
    assert {"GapProgram", "GapLib"} <= set(graph.view.program_names())

    assert Counter(issue.kind for issue in report.issues) == Counter(
        {
            "icf.unresolved_path": 1,
            "icf.reference_case_mismatch": 1,
        }
    )
    mismatch = next(issue for issue in report.issues if issue.kind == "icf.reference_case_mismatch")
    assert "OPR_ID" in mismatch.message
    assert "opr_id" in mismatch.message


def test_gap_fixture_project_file_matches_the_test_layout() -> None:
    project = load_project_file(GAP_FIXTURE_DIR / "icf_cases.slproj")

    assert project.data["analyzed_programs_and_libraries"] == _GAP_TARGETS
    assert project.data["program_dir"] == "programs"
    assert project.data["icf_dir"] == "channels"
    assert project.data["other_lib_dirs"] == ["libraries"]
    assert project.data["analyzers"] == ["icf"]


def test_private_partition_keeps_first_seen_program_order() -> None:
    entries = [
        ICFEntry(file_path=Path("X.icf"), line_no=1, section=None, key="A", value="First:M.V"),
        ICFEntry(file_path=Path("X.icf"), line_no=2, section=None, key="B", value="Outside:M.V"),
        ICFEntry(file_path=Path("X.icf"), line_no=3, section=None, key="C", value="FIRST:M.W"),
    ]

    in_scope, out_of_scope = analyzer_module._partition_icf_entries(entries, frozenset({identifier_key("First")}))

    assert list(in_scope) == ["First"]
    assert [entry.line_no for entry in in_scope["First"]] == [1, 3]
    assert list(out_of_scope) == ["Outside"]
    assert [entry.line_no for entry in out_of_scope["Outside"]] == [2]

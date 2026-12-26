"""The analysis cache keys a target by the parser's language identity."""

from __future__ import annotations

from sattline_parser.models.ast_model import BasePicture, ModuleHeader

from sattlint.cache import compute_cache_key
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import SattLineProgram, SattLineProject


def test_ascii_case_variants_share_one_cache_entry() -> None:
    cfg: dict[str, object] = {"program_dir": ".", "mode": "program"}

    assert compute_cache_key(cfg, analysis_target="Library") == compute_cache_key(cfg, analysis_target="library")
    assert compute_cache_key(cfg, analysis_target="LIBRARY") == compute_cache_key(cfg, analysis_target="Library")


def test_casefold_colliding_targets_keep_separate_cache_entries() -> None:
    cfg: dict[str, object] = {"program_dir": ".", "mode": "program"}

    # The parser keeps Straße and STRASSE apart, so their cache entries must
    # not collapse into one.
    assert compute_cache_key(cfg, analysis_target="Straße") != compute_cache_key(cfg, analysis_target="STRASSE")


def test_target_identity_matches_the_program_index() -> None:
    program = BasePicture(
        header=ModuleHeader(name="Library", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        program_name="Library",
    )
    project = SattLineProject.from_programs({"Library": SattLineProgram(name="Library", code=program)})
    graph = ProjectGraph(project=project)

    cfg: dict[str, object] = {"program_dir": ".", "mode": "program"}
    assert compute_cache_key(cfg, analysis_target="Library") == compute_cache_key(cfg, analysis_target="library")
    assert graph.program_for("library") is project.get("library").code

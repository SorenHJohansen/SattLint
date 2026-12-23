"""Program lookups accept any spelling of the same unit name."""

from collections.abc import Callable
from pathlib import Path

import pytest
from sattline_parser.models.ast_model import BasePicture, ModuleHeader

from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.core.syntax import CodeMode
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import SattLineProgram, SattLineProject
from sattlint.project import loading as loading_module
from sattlint.project.parser_adapter import ParserProjectBinding


def _config() -> ConfigDict:
    return ConfigDict(**DEFAULT_CONFIG)


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _graph_indexed_as(spelling: str) -> tuple[ProjectGraph, BasePicture]:
    picture = BasePicture(header=_header("BasePicture"), name=spelling, program_name=spelling)
    project = SattLineProject.from_programs({spelling: SattLineProgram(name=spelling, code=picture)})
    graph = ProjectGraph(project=project)
    code = graph.program_for(spelling)
    assert code is not None
    return graph, code


def _fake_binding(*_args: object, **_kwargs: object) -> ParserProjectBinding:
    return ParserProjectBinding(
        program_dir=Path("/tmp/programs"),
        other_lib_dirs=(),
        abb_lib_dir=None,
        mode=CodeMode.DRAFT,
    )


def _parser_graph_factory(graph: ProjectGraph) -> Callable[..., ProjectGraph]:
    def _load(*_args: object, **_kwargs: object) -> ProjectGraph:
        return graph

    return _load


def _no_dependency_path(*_args: object, **_kwargs: object) -> None:
    return None


def _no_dependency_names(*_args: object, **_kwargs: object) -> list[str]:
    return []


def _no_manifest(*_args: object, **_kwargs: object) -> frozenset[Path]:
    return frozenset()


@pytest.fixture
def loader_stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loading_module, "build_parser_binding", _fake_binding)
    monkeypatch.setattr(loading_module.cache_module, "get_cache_dir_or_none", lambda: None)
    monkeypatch.setattr(loading_module, "find_dependency_path", _no_dependency_path)
    monkeypatch.setattr(loading_module, "read_dependency_names", _no_dependency_names)
    monkeypatch.setattr(loading_module, "cache_manifest_files", _no_manifest)


@pytest.mark.usefixtures("loader_stubs")
def test_project_load_resolves_a_mixed_spelling_target(monkeypatch: pytest.MonkeyPatch) -> None:
    graph, _picture = _graph_indexed_as("MixedTarget")
    monkeypatch.setattr(loading_module, "_load_parser_graph", _parser_graph_factory(graph))

    root_bp, _ = loading_module.load_project(
        _config(),
        "mixedtarget",
        require_analyzed_targets_fn=lambda _cfg: ["MixedTarget"],
        cache_key_for_target_fn=lambda _cfg, _target: "cache-key",
        target_load_error_factory=None,
        get_cache_dir_fn=lambda: None,
    )

    assert root_bp is not None
    assert root_bp.program_name == "MixedTarget"


@pytest.mark.usefixtures("loader_stubs")
def test_single_program_load_resolves_a_mixed_spelling(monkeypatch: pytest.MonkeyPatch) -> None:
    graph, picture = _graph_indexed_as("MixedTarget")
    monkeypatch.setattr(loading_module, "_load_parser_graph", _parser_graph_factory(graph))

    program_bp, _ = loading_module.load_program_ast(_config(), "mixedtarget")

    assert program_bp is picture


@pytest.mark.usefixtures("loader_stubs")
def test_program_batch_load_resolves_a_mixed_spelling(monkeypatch: pytest.MonkeyPatch) -> None:
    graph, picture = _graph_indexed_as("MixedTarget")
    monkeypatch.setattr(loading_module, "_load_parser_graph", _parser_graph_factory(graph))

    asts, _ = loading_module.load_program_asts(_config(), ["mixedtarget"])

    assert asts == {"mixedtarget": picture}


def test_single_program_load_rejects_a_name_that_only_folds_in_unicode(monkeypatch: pytest.MonkeyPatch) -> None:
    graph, _ = _graph_indexed_as("Straße")
    monkeypatch.setattr(loading_module, "build_parser_binding", _fake_binding)
    monkeypatch.setattr(loading_module.cache_module, "get_cache_dir_or_none", lambda: None)
    monkeypatch.setattr(loading_module, "_load_parser_graph", _parser_graph_factory(graph))

    with pytest.raises(RuntimeError, match="Program 'STRASSE' not parsed"):
        loading_module.load_program_ast(_config(), "STRASSE")

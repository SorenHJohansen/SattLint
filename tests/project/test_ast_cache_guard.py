# pyright: reportPrivateUsage=false
"""A load must not persist a graph built from bytes it no longer describes.

The parser does not report which bytes it read, so the loader captures an
instant before the parse and the AST cache refuses a save when a manifest file
was touched after it. These are loader-level tests of that handshake.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

import pytest

from sattlint.cache import ASTCache, compute_cache_key
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture, LoadValidation
from sattlint.project import loading as loading_module
from sattlint.project.parser_adapter import ParserProjectBinding
from sattlint.project.support import cache_key_for_target, require_analyzed_targets

_SOURCE = """
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Acc: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""

_EDITED_SOURCE = _SOURCE.replace("Acc: integer := 0;", "Acc: integer := 1;")


def _write_project(root: Path, targets: Sequence[str]) -> None:
    (root / "programs").mkdir(parents=True)
    (root / "libs").mkdir()
    for name in targets:
        (root / "libs" / f"{name}.s").write_text(
            _SOURCE.format(name=name),
            encoding="utf-8",
            newline="\n",
        )


def _config(root: Path, targets: Sequence[str]) -> ConfigDict:
    cfg = ConfigDict(**DEFAULT_CONFIG)
    cfg["program_dir"] = str(root / "programs")
    cfg["ABB_lib_dir"] = str(root / "libs")
    cfg["icf_dir"] = ""
    cfg["other_lib_dirs"] = []
    cfg["mode"] = "draft"
    cfg["debug"] = False
    cfg["analyzed_programs_and_libraries"] = list(targets)
    return cfg


def _load(
    cfg: ConfigDict, cache_dir: Path, *, target_name: str = "TargetA", refresh_ast: bool = False
) -> tuple[BasePicture, ProjectGraph]:
    return loading_module.load_project(
        cfg,
        target_name,
        refresh_ast=refresh_ast,
        collect_stage_timings=False,
        require_analyzed_targets_fn=require_analyzed_targets,
        cache_key_for_target_fn=lambda key_cfg, name: cache_key_for_target(
            key_cfg,
            name,
            compute_cache_key_fn=compute_cache_key,
        ),
        target_load_error_factory=None,
        get_cache_dir_fn=lambda: cache_dir,
        ast_cache_cls=ASTCache,
    )


def _key(cfg: ConfigDict, target_name: str = "TargetA") -> str:
    return cache_key_for_target(cfg, target_name, compute_cache_key_fn=compute_cache_key)


def _has_artifact(cache_dir: Path, key: str) -> bool:
    return ASTCache(cache_dir).has_cache_artifact(key)


def _fail_load(*_args: object, **_kwargs: object) -> NoReturn:
    pytest.fail("the parser ran although a warmed AST entry should have been served")


def test_an_edit_after_the_parse_blocks_the_ast_write_and_the_next_run_repairs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_project(tmp_path, ("TargetA",))
    cfg = _config(tmp_path, ("TargetA",))
    cache_dir = tmp_path / "cache"
    source = tmp_path / "libs" / "TargetA.s"
    key = _key(cfg)
    real_load = loading_module._load_parser_graph
    edited: list[bool] = []

    def load_then_edit(
        binding: ParserProjectBinding,
        target_name: str,
        *,
        lib_names: dict[str, str],
        validate: LoadValidation = LoadValidation.INVOKED,
        index_program_view: bool = True,
        extra_roots: Sequence[str] = (),
    ) -> ProjectGraph:
        graph = real_load(
            binding,
            target_name,
            lib_names=lib_names,
            validate=validate,
            index_program_view=index_program_view,
            extra_roots=extra_roots,
        )
        if not edited:
            # The parse has read the old bytes; this edit lands before the save.
            source.write_text(_EDITED_SOURCE.format(name="TargetA"), encoding="utf-8", newline="\n")
            edited.append(True)
        return graph

    monkeypatch.setattr(loading_module, "_load_parser_graph", load_then_edit)

    _bp, graph = _load(cfg, cache_dir)

    assert graph.program_for("TargetA") is not None
    assert _has_artifact(cache_dir, key) is False

    # The next run starts from the bytes on disk, writes a coherent entry, and
    # a warm run serves it without parsing again.
    _bp, repaired = _load(cfg, cache_dir)
    assert repaired.program_for("TargetA") is not None
    assert _has_artifact(cache_dir, key) is True

    monkeypatch.setattr(loading_module, "_load_parser_graph", _fail_load)
    _bp, warm = _load(cfg, cache_dir)
    assert warm.cache_provenance.loaded_from_cache is True
    assert warm.program_for("TargetA") is not None


def test_a_normal_load_writes_an_entry_and_a_warm_run_serves_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_project(tmp_path, ("TargetA",))
    cfg = _config(tmp_path, ("TargetA",))
    cache_dir = tmp_path / "cache"
    key = _key(cfg)

    _bp, graph = _load(cfg, cache_dir)

    assert graph.program_for("TargetA") is not None
    assert _has_artifact(cache_dir, key) is True

    monkeypatch.setattr(loading_module, "_load_parser_graph", _fail_load)
    _bp, warm = _load(cfg, cache_dir)
    assert warm.cache_provenance.loaded_from_cache is True
    assert warm.program_for("TargetA") is not None


def test_a_file_the_parser_never_read_blocks_the_write_when_it_appears_during_the_parse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_project(tmp_path, ("TargetA",))
    cfg = _config(tmp_path, ("TargetA",))
    cache_dir = tmp_path / "cache"
    key = _key(cfg)
    real_load = loading_module._load_parser_graph
    added: list[bool] = []

    def load_then_add(
        binding: ParserProjectBinding,
        target_name: str,
        *,
        lib_names: dict[str, str],
        validate: LoadValidation = LoadValidation.INVOKED,
        index_program_view: bool = True,
        extra_roots: Sequence[str] = (),
    ) -> ProjectGraph:
        graph = real_load(
            binding,
            target_name,
            lib_names=lib_names,
            validate=validate,
            index_program_view=index_program_view,
            extra_roots=extra_roots,
        )
        if not added:
            # A sibling source that this parse never read. It changes the root
            # directory entry, which is part of the manifest.
            (tmp_path / "libs" / "Late.s").write_text(_SOURCE.format(name="Late"), encoding="utf-8", newline="\n")
            added.append(True)
        return graph

    monkeypatch.setattr(loading_module, "_load_parser_graph", load_then_add)

    _bp, graph = _load(cfg, cache_dir)

    assert graph.program_for("TargetA") is not None
    assert _has_artifact(cache_dir, key) is False

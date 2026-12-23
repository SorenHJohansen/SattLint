# pyright: reportPrivateUsage=false
"""Reverse-consumer discovery across every configured root."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest

from sattlint.config.defaults import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import BasePicture, ModuleHeader
from sattlint.project import loading as loading_module
from sattlint.project import loading_support as loading_support_module
from sattlint.project.loader_config import build_parser_binding


def _config(**overrides: object) -> ConfigDict:
    values: dict[str, object] = {**deepcopy(DEFAULT_CONFIG), "mode": "official"}
    values.update(overrides)
    return cast(ConfigDict, values)


def _picture(name: str = "Selected") -> BasePicture:
    return BasePicture(
        header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        origin_file=None,
        modulecode=None,
        moduledef=None,
    )


def test_a_library_only_project_scans_other_library_roots(tmp_path: Path) -> None:
    libraries = tmp_path / "libraries"
    libraries.mkdir()
    sidecar = libraries / "Consumer.z"
    sidecar.write_text("Selected\n", encoding="utf-8")

    cfg = _config(program_dir="", other_lib_dirs=[str(libraries)], ABB_lib_dir="")

    assert list(loading_support_module._workspace_dependency_files(cfg, session=None)) == [("Consumer", sidecar)]


def test_a_library_only_project_scans_the_abb_root(tmp_path: Path) -> None:
    abb = tmp_path / "abb"
    abb.mkdir()
    sidecar = abb / "Consumer.z"
    sidecar.write_text("Selected\n", encoding="utf-8")

    cfg = _config(program_dir="", other_lib_dirs=[], ABB_lib_dir=str(abb))

    assert list(loading_support_module._workspace_dependency_files(cfg, session=None)) == [("Consumer", sidecar)]


def test_a_library_only_project_loads_a_consumer_from_other_library_roots(tmp_path: Path) -> None:
    libraries = tmp_path / "libraries"
    libraries.mkdir()
    sidecar = libraries / "Consumer.z"
    sidecar.write_text("Selected\n", encoding="utf-8")
    cfg = _config(program_dir="", other_lib_dirs=[str(libraries)], ABB_lib_dir="")
    visits: list[tuple[str, Path | None]] = []
    binding = build_parser_binding(cfg, parser_cache_dir=None)
    session = loading_module._new_project_session(binding.roots, binding.parser_mode())
    try:
        loading_support_module._include_reverse_library_consumers(
            cfg,
            selected_target="Selected",
            root_bp=_picture(),
            graph=ProjectGraph(),
            session=session,
            visit_targets_fn=visits.extend,
            require_analyzed_targets_fn=lambda _cfg: ["Selected"],
        )
    finally:
        session.close()

    assert visits == [("Consumer", libraries)]


def test_the_consumer_scan_honors_root_shadowing(tmp_path: Path) -> None:
    first = tmp_path / "first" / "libraries"
    second = tmp_path / "second" / "libraries"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    first_sidecar = first / "Consumer.z"
    first_sidecar.write_text("Selected\n", encoding="utf-8")
    (second / "Consumer.z").write_text("Selected\n", encoding="utf-8")

    cfg = _config(program_dir="", other_lib_dirs=[str(first), str(second)], ABB_lib_dir="")

    assert list(loading_support_module._workspace_dependency_files(cfg, session=None)) == [("Consumer", first_sidecar)]


def test_the_consumer_scan_expands_a_home_relative_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    # Windows expands ~ from USERPROFILE (and HOMEDRIVE/HOMEPATH), not HOME.
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    libraries = tmp_path / "libraries"
    libraries.mkdir()
    sidecar = libraries / "Consumer.z"
    sidecar.write_text("Selected\n", encoding="utf-8")

    cfg = _config(program_dir="", other_lib_dirs=["~/libraries"], ABB_lib_dir="")

    assert list(loading_support_module._workspace_dependency_files(cfg, session=None)) == [("Consumer", sidecar)]

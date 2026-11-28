# pyright: reportPrivateUsage=false
from __future__ import annotations

from typing import Any

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
)

import sattlint.analyzers.reset_contamination as reset_module
from sattlint.analyzers.reset_contamination import detect_reset_contamination


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def test_reset_contamination_passes_file_and_source_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    real_resolve = reset_module.resolve_moduletype_def_strict

    def record_call(*args: Any, **kwargs: Any) -> ModuleTypeDef:
        calls.append(dict(kwargs))
        return real_resolve(*args, **kwargs)

    monkeypatch.setattr(reset_module, "resolve_moduletype_def_strict", record_call)

    definition = ModuleTypeDef(name="SharedType", origin_lib="ProjectLib", origin_file="AlphaUnitA.x")
    instance = ModuleTypeInstance(header=_header("Shared"), moduletype_name="SharedType")
    bp = BasePicture(
        header=_header("Root"),
        origin_lib="ProjectLib",
        origin_file="AlphaUnitC.x",
        moduletype_defs=[definition],
        submodules=[instance],
    )

    detect_reset_contamination(bp, [], source_dependencies={"alphaunitc": {"alphaunita"}})

    assert calls
    assert calls[0]["current_file"] == "AlphaUnitC.x"
    assert calls[0]["current_library"] == "ProjectLib"
    assert calls[0]["source_dependencies"] == {"alphaunitc": {"alphaunita"}}

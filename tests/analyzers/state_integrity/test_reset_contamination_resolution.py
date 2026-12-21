from __future__ import annotations

from collections.abc import Iterable, Mapping

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
)

import sattlint.analyzers.reset_contamination as reset_module
from sattlint.analyzers.reset_contamination import detect_reset_contamination
from sattlint.reporting.variables_report import VariableIssue


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def test_reset_contamination_passes_file_and_source_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []
    real_resolve = reset_module.resolve_moduletype_def_strict

    def record_call(
        bp: BasePicture,
        moduletype_name: str,
        *,
        current_library: str | None = None,
        current_file: str | None = None,
        unavailable_libraries: set[str] | None = None,
        moduletype_index: dict[str, list[ModuleTypeDef]] | None = None,
        library_dependencies: Mapping[str, Iterable[str]] | None = None,
        source_dependencies: Mapping[str, Iterable[str]] | None = None,
    ) -> ModuleTypeDef:
        calls.append(
            {
                "current_file": current_file,
                "current_library": current_library,
                "source_dependencies": source_dependencies,
            }
        )
        return real_resolve(
            bp,
            moduletype_name,
            current_library=current_library,
            current_file=current_file,
            unavailable_libraries=unavailable_libraries,
            moduletype_index=moduletype_index,
            library_dependencies=library_dependencies,
            source_dependencies=source_dependencies,
        )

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


def test_reset_contamination_skips_an_instance_whose_resolver_rejects_the_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def reject_missing_type(
        bp: BasePicture,
        moduletype_name: str,
        **kwargs: object,
    ) -> ModuleTypeDef:
        del bp, kwargs
        calls.append(moduletype_name)
        raise ValueError("missing module type")

    monkeypatch.setattr(reset_module, "resolve_moduletype_def_strict", reject_missing_type)

    instance = ModuleTypeInstance(header=_header("Missing"), moduletype_name="AbsentType")
    bp = BasePicture(header=_header("Root"), submodules=[instance])
    issues: list[VariableIssue] = []

    detect_reset_contamination(bp, issues)

    assert calls == ["AbsentType"]
    assert issues == []

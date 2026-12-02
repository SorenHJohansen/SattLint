"""Behavior contracts for the shared module-code walk."""

from __future__ import annotations

from sattlint.analyzers.shared.module_code_walk import iter_modulecodes
from sattlint.parser_api import BasePicture, ModuleHeader, ModuleTypeDef


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _moduletype(name: str) -> ModuleTypeDef:
    return ModuleTypeDef(name=name, moduleparameters=[], localvariables=[], origin_file="Root.s")


def test_iter_modulecodes_applies_the_origin_filter_to_moduletypes() -> None:
    keep = _moduletype("Keep")
    skip = _moduletype("Skip")
    base_picture = BasePicture(
        header=_hdr("BasePicture"),
        moduletype_defs=[keep, skip],
        submodules=[],
    )

    yielded = list(iter_modulecodes(base_picture, moduletype_filter=lambda moduletype: moduletype is keep))

    assert [path for path, _code in yielded] == [["BasePicture"], ["BasePicture", "TypeDef:Keep"]]

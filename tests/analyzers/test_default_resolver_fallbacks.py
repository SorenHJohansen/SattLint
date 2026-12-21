# pyright: reportPrivateUsage=false
"""Behaviour of the default strict module-type resolvers in analyzer modules.

Each analyzer keeps a module-level resolver seam so tests and plugins can
replace the parser lookup. When the seam is left at its default, it resolves a
declared module type from the picture and turns an unknown name into a
``ValueError`` carrying the parser diagnostic.
"""

from __future__ import annotations

import pytest
from sattline_parser.models.ast_model import BasePicture, ModuleHeader, ModuleTypeDef

from sattlint.analyzers import alarm_integrity, icf
from sattlint.analyzers import reset_contamination as reset_contamination_module
from sattlint.analyzers.variables import (
    _variable_issue_collection as issue_collection_module,
)
from sattlint.analyzers.variables import (
    _variables_contracts as variables_contracts_module,
)
from sattlint.analyzers.variables import (
    _variables_picture_display_support as picture_display_module,
)
from sattlint.analyzers.variables import (
    _variables_submodules as variables_submodules_module,
)


def _header(name: str = "Root") -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


@pytest.mark.parametrize(
    ("module", "resolver_name"),
    [
        pytest.param(alarm_integrity, "_default_resolve_moduletype_def_strict", id="alarm-integrity"),
        pytest.param(icf, "resolve_moduletype_def_strict", id="icf"),
        pytest.param(
            reset_contamination_module,
            "_default_resolve_moduletype_def_strict",
            id="reset-contamination",
        ),
        pytest.param(
            issue_collection_module,
            "_default_resolve_moduletype_def_strict",
            id="variable-issue-collection",
        ),
        pytest.param(
            variables_contracts_module,
            "_default_resolve_moduletype_def_strict",
            id="variables-contracts",
        ),
        pytest.param(
            picture_display_module,
            "_default_resolve_moduletype_def_strict",
            id="variables-picture-display",
        ),
        pytest.param(
            variables_submodules_module,
            "_default_resolve_moduletype_def_strict",
            id="variables-submodules",
        ),
    ],
)
def test_default_strict_resolver_returns_the_declared_moduletype_and_rejects_unknown_names(
    module: object,
    resolver_name: str,
) -> None:
    definition = ModuleTypeDef(name="KnownType")
    picture = BasePicture(header=_header(), moduletype_defs=[definition])
    resolve = getattr(module, resolver_name)

    assert resolve(picture, "KnownType", current_library=None, current_file=None) is definition
    with pytest.raises(ValueError, match="MissingType"):
        resolve(picture, "MissingType", current_library=None, current_file=None)

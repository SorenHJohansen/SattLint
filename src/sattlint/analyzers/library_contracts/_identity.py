"""Identity contract checks for library hardware and display headers."""

from __future__ import annotations

from collections.abc import Sequence

from sattlint.parser_api import BasePicture, FrameModule, ModuleTypeDef, ModuleTypeInstance, SingleModule

from ...utils.casefolding import identifier_key
from ..framework import Issue
from ..shared._walk_utils import walk_nested_modules_with_state
from ._mappings import ContractResolver

#: PBIOLib hardware modules that document their ``Name`` parameter as the
#: module instance name. The rack lookup uses that name.
_PBIOLIB_IO_MODULE_TYPES: frozenset[str] = frozenset(
    identifier_key(name)
    for name in {
        "dim16",
        "dom08",
        "dom08_blind",
        "aim08",
        "dim08",
        "dom16",
        "aim16",
    }
)
_DISPHEADER_MODULETYPE = identifier_key("dispheader")
#: Only recipe headers carry a usage; an empty value is valid for the rest.
_DISPHEADER_USAGE_VALUES: frozenset[str] = frozenset({"", "control", "master"})

type NestedModule = SingleModule | FrameModule | ModuleTypeInstance


class LibraryContractIdentityChecker:
    """Walk the parsed target and report identity contract violations."""

    def __init__(self, base_picture: BasePicture, resolver: ContractResolver) -> None:
        self._base_picture = base_picture
        self._resolver = resolver
        self._issues: list[Issue] = []

    @property
    def issues(self) -> list[Issue]:
        return self._issues

    def run(self) -> list[Issue]:
        root_path = [self._base_picture.header.name]
        self._walk(
            self._base_picture.submodules or [],
            parent_path=root_path,
            current_library=self._base_picture.origin_lib,
        )
        for moduletype in self._base_picture.moduletype_defs or ():
            type_path = [*root_path, f"TypeDef:{moduletype.name}"]
            self._walk(
                moduletype.submodules or [],
                parent_path=type_path,
                current_library=moduletype.origin_lib or self._base_picture.origin_lib,
            )
        return self._issues

    def _walk(
        self,
        children: Sequence[NestedModule],
        *,
        parent_path: list[str],
        current_library: str | None,
    ) -> None:
        walk_nested_modules_with_state(
            children,
            parent_path=parent_path,
            state=current_library,
            build_single_state=lambda _module, _path, library: library,
            visit_instance=self._visit_instance,
        )

    def _visit_instance(
        self,
        instance: ModuleTypeInstance,
        module_path: list[str],
        current_library: str | None,
    ) -> None:
        type_key = identifier_key(instance.moduletype_name)
        checks_io_name = type_key in _PBIOLIB_IO_MODULE_TYPES
        checks_dispheader = type_key == _DISPHEADER_MODULETYPE
        if not checks_io_name and not checks_dispheader:
            return

        moduletype = self._resolver.resolve_moduletype(instance, current_library)
        if moduletype is None:
            return

        if checks_io_name:
            self._check_io_name(instance, module_path, moduletype)
        if checks_dispheader:
            self._check_dispheader_usage(instance, module_path, moduletype)

    def _check_io_name(
        self,
        instance: ModuleTypeInstance,
        module_path: list[str],
        moduletype: ModuleTypeDef,
    ) -> None:
        value = self._resolver.parameter_value(instance, moduletype, "Name", module_path=module_path)
        if not value.is_literal:
            return
        instance_name = instance.header.name
        if value.value is not None and identifier_key(value.value) == identifier_key(instance_name):
            return
        self._issues.append(
            Issue(
                kind="library.io_name_mismatch",
                message=(
                    f"I/O module name {value.display!r} does not match the instance name {instance_name!r}; "
                    "the rack will not find this module under that name."
                ),
                module_path=list(module_path),
                data={
                    "parameter": "Name",
                    "value": value.display,
                    "instance_name": instance_name,
                    "site": ".".join(module_path),
                    "context": value.display,
                },
            )
        )

    def _check_dispheader_usage(
        self,
        instance: ModuleTypeInstance,
        module_path: list[str],
        moduletype: ModuleTypeDef,
    ) -> None:
        value = self._resolver.parameter_value(instance, moduletype, "Usage", module_path=module_path)
        if not value.is_literal:
            return
        if value.value in _DISPHEADER_USAGE_VALUES:
            return
        self._issues.append(
            Issue(
                kind="library.usage_value_invalid",
                message=(
                    f"DispHeader Usage {value.display!r} is not one of the documented values 'Control' or 'Master'."
                ),
                module_path=list(module_path),
                data={
                    "parameter": "Usage",
                    "value": value.display,
                    "site": ".".join(module_path),
                    "context": value.display,
                },
            )
        )


__all__ = ["LibraryContractIdentityChecker"]

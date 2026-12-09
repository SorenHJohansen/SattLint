from __future__ import annotations

from . import _alias_utils as alias_utils
from . import _moduletype_resolution as _moduletype_resolution
from . import paths as _paths

find_all_aliases = alias_utils.find_all_aliases
find_all_aliases_upstream = alias_utils.find_all_aliases_upstream
varname_base = alias_utils.varname_base
varname_full = alias_utils.varname_full
ResolvedModulePath = _moduletype_resolution.ResolvedModulePath
ModuleTypeResolutionCache = _moduletype_resolution.ModuleTypeResolutionCache
dedupe_moduletype_defs = _moduletype_resolution.dedupe_moduletype_defs
format_moduletype_label = _moduletype_resolution.format_moduletype_label
narrow_matches_by_source_preference = _moduletype_resolution.narrow_matches_by_source_preference
preferred_source_extensions = _moduletype_resolution.preferred_source_extensions
resolve_module_by_strict_path = _moduletype_resolution.resolve_module_by_strict_path
resolve_moduletype_def_strict = _moduletype_resolution.resolve_moduletype_def_strict
select_moduletype_def_strict = _moduletype_resolution.select_moduletype_def_strict


def path_startswith_casefold(location: list[str], prefix: list[str]) -> bool:
    return _paths.path_startswith_casefold(location, prefix)


def is_external_to_module(location_path: list[str], module_path: list[str]) -> bool:
    return _paths.is_external_to_module(location_path, module_path)

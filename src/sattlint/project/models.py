"""Runtime representation of a SattLint project."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict, TypeIs, cast

from ..config.analysis import BYTE_LIMIT_CEILINGS, byte_limit_ceilings
from ..config.defaults import DEFAULT_CONFIG
from ..config.types import ConfigDict, ConfigMode, ConfigPathValue
from ..config.validation import deep_merge_dict
from ..types import JsonObject
from .types import ProjectDict


class ProjectConfigDict(TypedDict):
    """The runtime configuration a project file overrides.

    Application settings (run history, output retention, review output) stay in
    the user configuration, so this mapping is a partial configuration rather
    than a complete ``ConfigDict``.
    """

    analyzed_programs_and_libraries: list[str]
    mode: ConfigMode
    program_dir: ConfigPathValue
    ABB_lib_dir: ConfigPathValue
    icf_dir: ConfigPathValue
    other_lib_dirs: list[ConfigPathValue]
    string_capacities: dict[str, int]
    analysis: JsonObject


def _is_object_mapping(value: object) -> TypeIs[dict[object, object]]:
    """Whether a value is a dict, with ``object`` keys and values."""
    return isinstance(value, dict)


@dataclass(frozen=True)
class SattLintProjectFile:
    path: Path
    data: ProjectDict = field(repr=False)
    warnings: tuple[str, ...] = ()

    @property
    def root(self) -> Path:
        return self.path.parent.resolve()

    @property
    def analyzers(self) -> tuple[str, ...]:
        """The analyzer keys this project selects, in declaration order."""
        return tuple(self.data.get("analyzers", ()))

    def _resolve(self, raw: str) -> Path:
        candidate = Path(raw.strip())
        return candidate.resolve() if candidate.is_absolute() else (self.root / candidate).resolve()

    def _maybe_resolve(self, raw: str) -> str | Path:
        if not raw:
            return ""
        return self._resolve(raw)

    def to_config_dict(self) -> ProjectConfigDict:
        """The project's settings as a partial runtime configuration mapping.

        Application settings (run history, output retention, review output) are
        user configuration, not project settings, so this mapping carries only
        what the project file owns. Callers merge it over the user defaults.
        """
        d = self.data
        # Ceilings are a user-configuration bound, not a project setting. A
        # project that declares one is ignored, so no code path that reads the
        # project config alone can widen its own bound.
        return {
            "analyzed_programs_and_libraries": list(d["analyzed_programs_and_libraries"]),
            "mode": d["mode"],
            "program_dir": self._maybe_resolve(d["program_dir"]),
            "ABB_lib_dir": self._maybe_resolve(d["ABB_lib_dir"]),
            "icf_dir": self._maybe_resolve(d["icf_dir"]),
            "other_lib_dirs": [self._resolve(p) for p in d["other_lib_dirs"] if p.strip()],
            "string_capacities": {
                "identstring": d["string_capacities"]["identstring"],
                "tagstring": d["string_capacities"]["tagstring"],
                "string": d["string_capacities"]["string"],
                "linestring": d["string_capacities"]["linestring"],
                "maxstring": d["string_capacities"]["maxstring"],
            },
            "analysis": {
                key: deepcopy(value) for key, value in d["analysis"].items() if key not in BYTE_LIMIT_CEILINGS
            },
        }

    def to_default_merged_config_dict(self, base: Mapping[str, object] | None = None) -> ConfigDict:
        """Merge defaults, an optional user config, and this project file.

        Application settings (run history, output retention, review output)
        live in the user config, so opening a project must not reset them to
        the built-in defaults. The project always wins over the base config.
        """
        base_config: dict[str, object] = deepcopy(DEFAULT_CONFIG)
        if base is not None:
            base_config = deep_merge_dict(base_config, dict(base))
        merged = deep_merge_dict(base_config, dict(self.to_config_dict()))
        merged_analysis = merged.get("analysis")
        if _is_object_mapping(merged_analysis):  # pragma: no branch - to_config_dict always supplies analysis
            # The ceilings belong to the user configuration. Copying them over
            # the merged table keeps a project file from raising its own bound.
            for key, value in byte_limit_ceilings(base).items():
                merged_analysis[key] = value
        return cast(ConfigDict, merged)


__all__ = [
    "SattLintProjectFile",
]

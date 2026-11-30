"""Runtime representation of a SattLint project."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from ..config.analysis import BYTE_LIMIT_CEILINGS, byte_limit_ceilings
from ..config.defaults import DEFAULT_CONFIG
from ..config.types import ConfigDict
from ..config.validation import deep_merge_dict
from .types import ProjectDict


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
        candidate = Path(raw)
        return candidate.resolve() if candidate.is_absolute() else (self.root / candidate).resolve()

    def _maybe_resolve(self, raw: str) -> str | Path:
        if not raw:
            return ""
        return self._resolve(raw)

    def to_config_dict(self) -> ConfigDict:
        d = self.data
        # Ceilings are a user-configuration bound, not a project setting. A
        # project that declares one is ignored, so no code path that reads the
        # project config alone can widen its own bound.
        project_analysis = cast(dict[str, object], d.get("analysis", {}))
        cfg = cast(
            ConfigDict,
            {
                "analyzed_programs_and_libraries": list(d["analyzed_programs_and_libraries"]),
                "mode": d["mode"],
                "program_dir": self._maybe_resolve(d["program_dir"]),
                "ABB_lib_dir": self._maybe_resolve(d["ABB_lib_dir"]),
                "icf_dir": self._maybe_resolve(d["icf_dir"]),
                "other_lib_dirs": [self._resolve(p) for p in d["other_lib_dirs"] if p.strip()],
                "string_capacities": dict(d["string_capacities"]),
                "analysis": {
                    key: deepcopy(value) for key, value in project_analysis.items() if key not in BYTE_LIMIT_CEILINGS
                },
            },
        )
        return cfg

    def to_default_merged_config_dict(self, base: Mapping[str, object] | None = None) -> ConfigDict:
        """Merge defaults, an optional user config, and this project file.

        Application settings (run history, output retention, review output)
        live in the user config, so opening a project must not reset them to
        the built-in defaults. The project always wins over the base config.
        """
        base_config = cast(dict[str, object], deepcopy(DEFAULT_CONFIG))
        if base is not None:
            base_config = deep_merge_dict(base_config, dict(base))
        merged = deep_merge_dict(base_config, cast(dict[str, object], self.to_config_dict()))
        merged_analysis = merged.get("analysis")
        if isinstance(merged_analysis, dict):
            # The ceilings belong to the user configuration. Copying them over
            # the merged table keeps a project file from raising its own bound.
            cast(dict[str, object], merged_analysis).update(byte_limit_ceilings(base))
        return cast(ConfigDict, merged)


__all__ = [
    "SattLintProjectFile",
]

"""Load measurements owned by one project graph.

The loader records how long each stage and graphics phase took while it works,
and the caller reports the totals once the load finishes. Keeping the four
dictionaries in a value of their own lets a reader carry the measurements around
without also reaching into the parsed index or the dependency graph.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


def _timings_factory() -> dict[str, float]:
    return {}


def _timings_by_program_factory() -> dict[str, dict[str, float]]:
    return {}


@dataclass
class LoadTimings:
    """Mutable load-stage and graphics-phase durations for one project graph."""

    #: Stage name -> total seconds across the whole load.
    load_stage_timings: dict[str, float] = field(default_factory=_timings_factory)
    #: Program name -> stage name -> seconds.
    load_stage_timings_by_program: dict[str, dict[str, float]] = field(default_factory=_timings_by_program_factory)
    #: Graphics phase name -> total seconds across the whole load.
    graphics_load_timings: dict[str, float] = field(default_factory=_timings_factory)
    #: Program name -> graphics phase name -> seconds.
    graphics_load_timings_by_program: dict[str, dict[str, float]] = field(default_factory=_timings_by_program_factory)

    def record(
        self,
        *,
        stages: Mapping[str, float],
        stages_by_program: Mapping[str, Mapping[str, float]],
        graphics: Mapping[str, float],
        graphics_by_program: Mapping[str, Mapping[str, float]],
    ) -> None:
        """Store one load's measurements as independent dictionaries.

        Every input is copied, so the accumulator the caller filled during the
        load can be discarded without changing what the graph reports. The
        dictionaries are updated in place, so a caller that already holds one
        sees the same measurements.
        """
        self.load_stage_timings.clear()
        self.load_stage_timings.update(stages)
        self.load_stage_timings_by_program.clear()
        self.load_stage_timings_by_program.update({name: dict(entries) for name, entries in stages_by_program.items()})
        self.graphics_load_timings.clear()
        self.graphics_load_timings.update(graphics)
        self.graphics_load_timings_by_program.clear()
        self.graphics_load_timings_by_program.update(
            {name: dict(entries) for name, entries in graphics_by_program.items()}
        )


__all__ = ["LoadTimings"]

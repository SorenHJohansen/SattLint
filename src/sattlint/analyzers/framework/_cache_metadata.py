"""Analyzer cache metadata: input scope, output granularity, and input artifacts.

These enums describe how an analyzer reads the project and how its findings
map back to units. They are metadata only: changing them does not change what
an analyzer reports, so this module is excluded from the implementation
digest that pins report cache versions.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = [
    "AnalyzerInputArtifact",
    "AnalyzerInputScope",
    "AnalyzerOutputGranularity",
]


class AnalyzerInputScope(StrEnum):
    """How much of the project an analyzer reads to produce its findings."""

    UNIT = "unit"  # reads only the target unit's own AST + shared artifacts
    CLOSURE = "closure"  # reads the target unit plus its dependency closure
    TARGET_GRAPH = "target-graph"  # reads the full target invocation graph
    PROJECT = "project"  # reads across targets (current per-run scope)


class AnalyzerOutputGranularity(StrEnum):
    """How findings map back to units."""

    PER_UNIT = "per-unit"  # findings attributable to one unit
    PER_TARGET = "per-target"  # findings aggregated across the target


class AnalyzerInputArtifact(StrEnum):
    """External artifacts an analyzer reads beyond the unit's own AST."""

    SIDECAR = "sidecar"  # .l/.z dependency files
    GRAPHICS = "graphics"  # .g/.y companion files
    DISTRIBUTION = "distribution"  # distribution companion files
    ICF = "icf"  # .icf connection files
    ROOT_LISTING = "root-listing"  # directory contents of configured roots
    INVOCATION_PATHS = "invocation-paths"  # module type invocation paths/parameter mappings

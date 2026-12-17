"""Load diagnostics owned by one project graph.

The loader records what it could not read, which parser diagnostics it accepted,
and which libraries were unavailable. Keeping them in a value of their own makes
the outcomes of a load addressable without the parsed index, the dependency
graph, or the timing measurements.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..utils.casefolding import unit_key

if TYPE_CHECKING:
    from .project_graph import ProjectFailure


def _string_list_factory() -> list[str]:
    return []


def _string_set_factory() -> set[str]:
    return set()


def _failure_map_factory() -> dict[str, ProjectFailure]:
    return {}


def _count_map_factory() -> dict[str, int]:
    return {}


@dataclass(frozen=True, slots=True)
class SuppressedParserDiagnostic:
    """One parser diagnostic SattLint accepted without turning into a finding.

    The record keeps the parser's public diagnostic name and the program it
    came from, so an opt-in report can show the site without reclassifying the
    diagnostic as an analyzer finding.
    """

    code: str
    message: str
    program: str
    file: str | None = None
    library: str | None = None
    line: int | None = None
    column: int | None = None


@dataclass
class LoadDiagnostics:
    """Everything a load reported about what it could not fully process."""

    #: Human messages for a target, dependency, or program that did not load.
    missing: list[str] = field(default_factory=_string_list_factory)
    #: Validation notices the load accepted without failing.
    warnings: list[str] = field(default_factory=_string_list_factory)
    #: Typed failure records, keyed by the program's language identity.
    failures: dict[str, ProjectFailure] = field(default_factory=_failure_map_factory)
    #: Libraries whose code file could not be resolved, by language identity.
    unavailable_libraries: set[str] = field(default_factory=_string_set_factory)
    #: Parser diagnostics SattLint accepted without failing the load, by name.
    suppressed_diagnostics: dict[str, int] = field(default_factory=_count_map_factory)
    #: Parser diagnostics found on the target program itself, by name.
    root_diagnostics: dict[str, int] = field(default_factory=_count_map_factory)
    #: Detailed records for the suppressed diagnostics, in load order.
    suppressed_diagnostic_details: tuple[SuppressedParserDiagnostic, ...] = ()

    def record_suppressed_diagnostic(self, diagnostic: SuppressedParserDiagnostic) -> None:
        """Keep one suppressed diagnostic beside its counted code."""
        self.suppressed_diagnostic_details = (*self.suppressed_diagnostic_details, diagnostic)

    def record_failure(self, failure: ProjectFailure) -> None:
        """Record one failure's human message and typed entry together."""
        self.missing.append(failure.message)
        self.failures[unit_key(failure.name)] = failure

    def record_unavailable_library(self, failure: ProjectFailure) -> None:
        """Record a dependency whose code file is missing.

        The message and the typed entry describe the same event, so they are
        written together. An entry an earlier failure already recorded keeps its
        richer detail.
        """
        self.missing.append(failure.message)
        self.unavailable_libraries.add(unit_key(failure.name))
        self.failures.setdefault(unit_key(failure.name), failure)


__all__ = ["LoadDiagnostics", "SuppressedParserDiagnostic"]

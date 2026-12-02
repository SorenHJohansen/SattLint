"""Library module contract checks."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from sattlint.parser_api import BasePicture

from ...models.project_graph import ProjectGraph
from ..framework import AnalysisContext, Issue, empty_issues, format_report_header
from ._identity import LibraryContractIdentityChecker
from ._mappings import ContractResolver

#: The finding kinds this analyzer reports, in summary order.
_ISSUE_KINDS: tuple[str, ...] = (
    "library.io_name_mismatch",
    "library.usage_value_invalid",
)


@dataclass
class LibraryContractsReport:
    basepicture_name: str
    issues: list[Issue] = field(default_factory=empty_issues)

    @property
    def name(self) -> str:
        return self.basepicture_name

    def summary(self) -> str:
        if not self.issues:
            lines = format_report_header("Library contracts", self.basepicture_name, status="ok")
            lines.append("No library contract issues found.")
            return "\n".join(lines)

        counts = Counter(issue.kind for issue in self.issues)
        lines = format_report_header("Library contracts", self.basepicture_name, status="issues")
        lines.append(f"Issues: {len(self.issues)}")
        lines.append("")
        lines.append("Kinds:")
        for kind in _ISSUE_KINDS:
            count = counts.get(kind, 0)
            if count:
                lines.append(f"  - {kind}: {count}")

        lines.append("")
        lines.append("Findings:")
        for issue in sorted(
            self.issues,
            key=lambda item: (
                item.kind,
                item.module_path or [],
                item.message,
            ),
        ):
            location = ".".join(issue.module_path or [self.basepicture_name])
            lines.append(f"  - [{location}] {issue.message}")
        return "\n".join(lines)


def analyze_library_contracts(
    base_picture: BasePicture,
    *,
    graph: ProjectGraph | None = None,
    unavailable_libraries: set[str] | None = None,
    analyzed_target_is_library: bool = False,
) -> LibraryContractsReport:
    """Check the configured parameters of library module types."""
    # Both checks read serialized identity parameters, which mean the same thing
    # whether the analyzed target is a program or a library.
    del analyzed_target_is_library
    resolver = ContractResolver(base_picture, graph, unavailable_libraries)
    checker = LibraryContractIdentityChecker(base_picture, resolver)
    return LibraryContractsReport(basepicture_name=base_picture.header.name, issues=checker.run())


def run(context: AnalysisContext) -> LibraryContractsReport:
    """Run the analyzer from the registry's single context contract."""
    return analyze_library_contracts(
        context.base_picture,
        graph=context.graph,
        unavailable_libraries=context.unavailable_libraries,
        analyzed_target_is_library=context.target_is_library,
    )


__all__ = ["LibraryContractsReport", "analyze_library_contracts", "run"]

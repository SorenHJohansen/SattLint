"""Entry-point targets with ownership and failure scenarios for plugin tests."""

from __future__ import annotations

from sattlint.analyzers.framework import AnalysisContext, SimpleReport
from sattlint.analyzers.plugin import FindingKindMetadata, register_analyzer


def register_owned() -> None:
    """Register two analyzers owned by one installed distribution."""

    @register_analyzer(
        key="owned-one",
        version="1.0.0",
        name="Owned one",
        description="First analyzer from the fixture distribution.",
        category="heuristic",
        scope="per-target",
        kinds=("managed.one",),
        kind_metadata={"managed.one": FindingKindMetadata("warning", "Managed one")},
        settings_namespaces=("my-plugin",),
    )
    def first(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name=context.base_picture.header.name)

    @register_analyzer(
        key="owned-two",
        version="1.0.0",
        name="Owned two",
        description="Second analyzer from the fixture distribution.",
        category="style",
        scope="per-run",
        slow=True,
        kinds=("managed.two",),
        kind_metadata={"managed.two": FindingKindMetadata("info", "Managed two")},
        settings_namespaces=("my-plugin", "second-plugin"),
    )
    def second(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name=context.base_picture.header.name)


def register_partial_failure() -> None:
    """Register one analyzer, then fail so rollback is exercised."""

    @register_analyzer(
        key="partial-failure",
        version="1.0.0",
        kinds=("partial.kind",),
        kind_metadata={"partial.kind": FindingKindMetadata("error", "Partial failure")},
    )
    def partial(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name=context.base_picture.header.name)

    raise RuntimeError("late registration failure")


def register_nothing() -> None:
    """Load successfully without contributing analyzers."""

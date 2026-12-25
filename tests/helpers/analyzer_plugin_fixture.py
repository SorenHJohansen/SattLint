"""Entry-point fixtures for analyzer plugin tests."""

from __future__ import annotations

from sattlint.analyzers.framework import AnalysisContext, SharedArtifactKey, SimpleReport
from sattlint.analyzers.plugin import FindingKindMetadata, register_analyzer, shared_artifact

register_calls = 0
NOT_CALLABLE = 42
FIXTURE_ARTIFACT_KEY: SharedArtifactKey[list[str]] = SharedArtifactKey("tests.analyzer_plugin_fixture")


def register_call_count() -> int:
    """How many times the registration function has run in this process."""
    return register_calls


def _new_names() -> list[str]:
    return []


def register() -> None:
    """Register the fixture plugin analyzer."""
    global register_calls
    register_calls += 1

    @register_analyzer(
        key="fixture-plugin",
        version="1.2.3",
        name="Fixture plugin",
        description="An analyzer installed through an entry point.",
        category="heuristic",
        scope="per-target",
        slow=True,
        kinds=("fixture.kind",),
        kind_metadata={"fixture.kind": FindingKindMetadata("info", "Fixture finding")},
    )
    def run(context: AnalysisContext) -> SimpleReport:
        seen = shared_artifact(context, FIXTURE_ARTIFACT_KEY, _new_names)
        seen.append(context.base_picture.header.name)
        return SimpleReport(name=context.base_picture.header.name)


def register_that_raises() -> None:
    """Simulate a plugin whose registration function fails."""
    raise RuntimeError("plugin registration failed")

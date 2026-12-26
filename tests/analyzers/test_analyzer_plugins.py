"""Analyzer plugin discovery, metadata, settings, and shared-data contract."""

from __future__ import annotations

from collections.abc import Iterator
from importlib.metadata import EntryPoint, EntryPoints
from typing import cast

import pytest
from sattline_parser.models.ast_model import BasePicture, ModuleHeader

import tests.helpers.analyzer_plugin_fixture as analyzer_plugin_fixture
from sattlint.analyzers import plugin as plugin_module
from sattlint.analyzers import registry as registry_module
from sattlint.analyzers.framework import (
    AnalysisContext,
    AnalysisSharedArtifacts,
    AnalyzerCategory,
    AnalyzerScope,
    SharedArtifactKey,
    SimpleReport,
    build_analysis_context,
)
from sattlint.analyzers.plugin import (
    ANALYZER_ENTRY_POINT_GROUP,
    clear_registered_plugin_analyzers,
    get_registered_plugin_analyzers,
    iter_shared_modulecodes,
    peek_plugin_runtime_snapshot,
    plugin_settings,
    register_analyzer,
    shared_artifact,
    shared_published_variable_analyzer,
    shared_variable_analysis,
)
from sattlint.analyzers.shared.foundation import build_variable_analysis_artifacts
from sattlint.application.findings import (
    finding_kind_for_label,
    finding_severity,
    kind_human_label,
    known_finding_kinds,
)
from sattlint.config.analysis import all_plugin_settings, effective_analysis_settings
from sattlint.config.analysis import plugin_settings as config_plugin_settings
from sattlint.config.validation import validate_config
from sattlint.findings.kinds import FindingKindMetadata, register_finding_kinds
from sattlint.models.severity import Severity


def _no_entry_points(*, group: str) -> EntryPoints:
    del group
    return EntryPoints()


@pytest.fixture(autouse=True)
def _clean_plugin_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(plugin_module, "entry_points", _no_entry_points)
    clear_registered_plugin_analyzers()
    yield None
    clear_registered_plugin_analyzers()


def _base_picture() -> BasePicture:
    return BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )


def _entry_point(value: str, name: str = "fixture") -> EntryPoint:
    return EntryPoint(name=name, value=value, group=ANALYZER_ENTRY_POINT_GROUP)


def _install_entry_points(monkeypatch: pytest.MonkeyPatch, *items: EntryPoint) -> None:
    discovered = EntryPoints(items)

    def _entry_points(*, group: str) -> EntryPoints:
        return discovered if group == ANALYZER_ENTRY_POINT_GROUP else EntryPoints()

    monkeypatch.setattr(plugin_module, "entry_points", _entry_points)


def test_entry_point_plugin_joins_the_catalog_and_registers_kind_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_entry_points(monkeypatch, _entry_point("tests.helpers.analyzer_plugin_fixture:register"))

    catalog = registry_module.get_default_analyzer_catalog()
    metadata = next(item for item in catalog.analyzers if item.spec.key == "fixture-plugin")

    assert metadata.spec.version == "1.2.3"
    assert metadata.spec.category == "heuristic"
    assert metadata.spec.scope == "per-target"
    assert metadata.spec.slow is True
    assert metadata.to_dict()["category"] == "heuristic"
    assert metadata.to_dict()["slow"] is True
    assert "fixture-plugin" in registry_module.get_selectable_analyzer_keys()
    assert finding_severity("fixture.kind") == "info"
    assert kind_human_label("fixture.kind") == "Fixture finding"
    assert finding_kind_for_label("Fixture finding") == "fixture.kind"
    assert "fixture.kind" in known_finding_kinds()


def test_entry_point_plugin_analyzer_runs_with_shared_artifacts(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_entry_points(monkeypatch, _entry_point("tests.helpers.analyzer_plugin_fixture:register"))
    spec = registry_module.get_registry_analyzer_spec("fixture-plugin")
    context = build_analysis_context(_base_picture(), create_shared_artifacts=True)

    report = spec.run(context)

    assert report.summary().splitlines()[1] == "Target: Root"
    shared = context.shared_artifacts
    assert shared is not None
    assert shared.artifacts[analyzer_plugin_fixture.FIXTURE_ARTIFACT_KEY] == ["Root"]


def test_entry_point_discovery_runs_once_until_state_is_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_entry_points(monkeypatch, _entry_point("tests.helpers.analyzer_plugin_fixture:register"))
    before = analyzer_plugin_fixture.register_call_count()

    get_registered_plugin_analyzers()
    get_registered_plugin_analyzers()
    assert before + 1 == analyzer_plugin_fixture.register_call_count()

    clear_registered_plugin_analyzers()
    get_registered_plugin_analyzers()
    assert before + 2 == analyzer_plugin_fixture.register_call_count()


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("tests.helpers.missing_plugin:register", "could not be loaded"),
        ("tests.helpers.analyzer_plugin_fixture:NOT_CALLABLE", "must point to a callable"),
        ("tests.helpers.analyzer_plugin_fixture:register_that_raises", "failed to register analyzers"),
    ],
)
def test_broken_entry_point_is_recorded_without_blocking_discovery(
    monkeypatch: pytest.MonkeyPatch,
    value: str,
    message: str,
) -> None:
    _install_entry_points(monkeypatch, _entry_point(value))

    assert get_registered_plugin_analyzers() == ()
    snapshot = peek_plugin_runtime_snapshot()
    assert len(snapshot.failures) == 1
    assert message in snapshot.failures[0].message
    assert get_registered_plugin_analyzers() == ()
    assert len(peek_plugin_runtime_snapshot().failures) == 1


def test_entry_point_discovery_surfaces_metadata_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise_metadata_error(*, group: str) -> EntryPoints:
        del group
        raise RuntimeError("metadata unavailable")

    monkeypatch.setattr(plugin_module, "entry_points", _raise_metadata_error)

    assert get_registered_plugin_analyzers() == ()
    failures = peek_plugin_runtime_snapshot().failures
    assert len(failures) == 1
    assert "Could not read analyzer plugin entry points: RuntimeError" in failures[0].message
    assert registry_module.get_default_analyzer_catalog().analyzers


def test_register_analyzer_validates_plugin_contract() -> None:
    with pytest.raises(ValueError, match="must be non-empty"):

        @register_analyzer(key="  ", version="1")
        def empty_key(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    with pytest.raises(ValueError, match="non-empty version"):

        @register_analyzer(key="empty-version", version=" ")
        def empty_version(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    with pytest.raises(ValueError, match="unsupported category"):

        @register_analyzer(key="bad-category", version="1", category=cast(AnalyzerCategory, "unknown"))
        def bad_category(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    with pytest.raises(ValueError, match="unsupported scope"):

        @register_analyzer(key="bad-scope", version="1", scope=cast(AnalyzerScope, "everywhere"))
        def bad_scope(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    with pytest.raises(ValueError, match="invalid default severity"):

        @register_analyzer(key="bad-default", version="1", default_severity=cast(Severity, "fatal"))
        def bad_default(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    with pytest.raises(ValueError, match="empty finding kind"):

        @register_analyzer(key="empty-kind", version="1", kinds=("",))
        def empty_kind(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    with pytest.raises(ValueError, match="undeclared kind"):

        @register_analyzer(
            key="undeclared-kind",
            version="1",
            kinds=("other.kind",),
            kind_metadata={"missing.kind": FindingKindMetadata("info", "Missing")},
        )
        def undeclared_kind(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    assert get_registered_plugin_analyzers() == ()


def test_finding_kind_registration_rejects_conflicts_and_bad_metadata() -> None:
    with pytest.raises(ValueError, match="reserved by a built-in analyzer"):
        register_finding_kinds({"unused": FindingKindMetadata("warning")})

    register_finding_kinds(
        {
            "plugin.kind": FindingKindMetadata("info", "Plugin kind"),
            "plugin.unlabeled": FindingKindMetadata("warning"),
        }
    )
    with pytest.raises(ValueError, match="already registered"):
        register_finding_kinds({"plugin.kind": FindingKindMetadata("info")})
    with pytest.raises(ValueError, match="repeats the label"):
        register_finding_kinds({"plugin.other": FindingKindMetadata("info", "plugin kind")})
    with pytest.raises(ValueError, match="invalid severity"):
        register_finding_kinds({"plugin.bad": FindingKindMetadata(cast(Severity, "fatal"))})
    with pytest.raises(ValueError, match="empty label"):
        register_finding_kinds({"plugin.label": FindingKindMetadata("info", "  ")})
    with pytest.raises(ValueError, match="non-empty strings"):
        register_finding_kinds({"": FindingKindMetadata("info")})
    assert get_registered_plugin_analyzers() == ()


def test_plugin_kind_metadata_is_atomic() -> None:
    with pytest.raises(ValueError, match="repeats the label"):
        register_finding_kinds(
            {
                "plugin.first": FindingKindMetadata("info", "First"),
                "plugin.second": FindingKindMetadata("info", "first"),
            }
        )

    assert finding_severity("plugin.first") is None
    assert finding_kind_for_label("First") is None


def test_shared_artifact_builds_once_per_target_holder() -> None:
    shared = AnalysisSharedArtifacts()
    context = build_analysis_context(_base_picture(), shared_artifacts=shared)
    key: SharedArtifactKey[list[str]] = SharedArtifactKey("tests.shared_artifact")
    builds = 0

    def _build() -> list[str]:
        nonlocal builds
        builds += 1
        return ["value"]

    first = shared_artifact(context, key, _build)
    second = shared_artifact(context, key, _build)
    standalone_context = build_analysis_context(_base_picture())
    third = shared_artifact(standalone_context, key, _build)
    fourth = shared_artifact(standalone_context, key, _build)

    assert first is second
    assert third == ["value"]
    assert fourth == ["value"]
    assert first is not third
    assert builds == 3


def test_shared_artifact_key_requires_a_name() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        SharedArtifactKey("   ")


def test_shared_artifact_keys_with_the_same_name_do_not_collide() -> None:
    shared = AnalysisSharedArtifacts()
    context = build_analysis_context(_base_picture(), shared_artifacts=shared)
    first_key: SharedArtifactKey[str] = SharedArtifactKey("tests.shared_name")
    second_key: SharedArtifactKey[str] = SharedArtifactKey("tests.shared_name")
    builds: list[str] = []

    def _build_first() -> str:
        builds.append("first")
        return "first"

    def _build_second() -> str:
        builds.append("second")
        return "second"

    first = shared_artifact(context, first_key, _build_first)
    second = shared_artifact(context, second_key, _build_second)

    assert first == "first"
    assert second == "second"
    assert shared.artifacts[first_key] == "first"
    assert shared.artifacts[second_key] == "second"
    assert builds == ["first", "second"]


def test_shared_variable_analysis_reuses_the_built_in_foundation() -> None:
    shared = AnalysisSharedArtifacts()
    context = build_analysis_context(_base_picture(), shared_artifacts=shared)
    prebuilt = build_variable_analysis_artifacts(context.base_picture)
    shared.variable_analysis = prebuilt

    assert shared_variable_analysis(context) is prebuilt
    assert shared.counters.variable_foundation_builds == 0

    fresh_shared = AnalysisSharedArtifacts()
    fresh_context = build_analysis_context(_base_picture(), shared_artifacts=fresh_shared)
    first = shared_variable_analysis(fresh_context)
    second = shared_variable_analysis(fresh_context)
    standalone = shared_variable_analysis(build_analysis_context(_base_picture()))

    assert first is second
    assert fresh_shared.counters.variable_foundation_builds == 1
    assert standalone.type_graph is not None


class _PublishedAnalyzer:
    def __init__(self) -> None:
        self.param_reads_by_typedef: dict[tuple[str, str, str], set[str]] = {}
        self.param_writes_by_typedef: dict[tuple[str, str, str], set[str]] = {}
        self.field_usage_only = False


def test_shared_variable_analyzer_exposes_the_published_analyzer() -> None:
    shared = AnalysisSharedArtifacts()
    context = build_analysis_context(_base_picture(), shared_artifacts=shared)
    assert shared_published_variable_analyzer(context) is None
    assert shared_published_variable_analyzer(build_analysis_context(_base_picture())) is None

    published = _PublishedAnalyzer()
    shared.variable_analyzer = published
    assert shared_published_variable_analyzer(context) is published


def test_shared_modulecode_iterator_uses_the_target_index() -> None:
    shared = AnalysisSharedArtifacts()
    context = build_analysis_context(_base_picture(), shared_artifacts=shared)

    assert list(iter_shared_modulecodes(context)) == [(["Root"], None)]
    assert list(iter_shared_modulecodes(context)) == [(["Root"], None)]
    assert shared.counters.modulecode_index_builds == 1
    assert list(iter_shared_modulecodes(build_analysis_context(_base_picture()))) == [(["Root"], None)]


def test_plugin_settings_are_validated_and_read_from_config() -> None:
    config = {
        "analysis": {
            "plugin_settings": {
                "my-plugin": {
                    "names": ["alpha", "beta"],
                    "threshold": 2,
                    "ratio": 0.5,
                    "enabled": True,
                    "nested": {"mode": "strict"},
                }
            }
        }
    }

    validation = validate_config(config)

    assert validation.passed, validation.errors
    assert all_plugin_settings(config) == {"my-plugin": config["analysis"]["plugin_settings"]["my-plugin"]}
    assert config_plugin_settings(config, "my-plugin")["threshold"] == 2
    assert config_plugin_settings(config, "missing") == {}
    assert effective_analysis_settings(config)["plugin_settings"] == all_plugin_settings(config)

    context = build_analysis_context(_base_picture(), config=config)
    assert plugin_settings(context, "my-plugin")["names"] == ["alpha", "beta"]
    assert plugin_settings(build_analysis_context(_base_picture()), "my-plugin") == {}


@pytest.mark.parametrize(
    ("plugin_settings_value", "key_path"),
    [
        (["bad"], "analysis.plugin_settings"),
        ({"": {"value": 1}}, "analysis.plugin_settings."),
        ({"my-plugin": ["bad"]}, "analysis.plugin_settings.my-plugin"),
        ({"my-plugin": {"value": {1, 2}}}, "analysis.plugin_settings.my-plugin.value"),
        ({"my-plugin": {"value": float("nan")}}, "analysis.plugin_settings.my-plugin.value"),
    ],
)
def test_plugin_settings_reject_invalid_shapes(plugin_settings_value: object, key_path: str) -> None:
    validation = validate_config({"analysis": {"plugin_settings": plugin_settings_value}})

    assert not validation.passed
    assert any(error.key_path == key_path for error in validation.errors)


def test_register_analyzer_registers_declared_kinds_with_default_severity_and_curated_metadata() -> None:
    @register_analyzer(
        key="kind-defaults",
        version="1",
        default_severity="error",
        kinds=("plugin.defaulted", "plugin.curated"),
        kind_metadata={"plugin.curated": FindingKindMetadata("info", "Curated kind")},
    )
    def run(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name=context.base_picture.header.name)

    assert finding_severity("plugin.defaulted") == "error"
    assert kind_human_label("plugin.defaulted") == "Defaulted"
    assert finding_severity("plugin.curated") == "info"
    assert kind_human_label("plugin.curated") == "Curated kind"


def test_register_analyzer_rejects_declared_kind_collisions_without_metadata() -> None:
    with pytest.raises(ValueError, match="reserved by a built-in analyzer"):

        @register_analyzer(key="builtin-kind-collision", version="1", kinds=("unused",))
        def builtin_collision(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    @register_analyzer(key="plugin-kind-owner", version="1", kinds=("plugin.shared",))
    def owner(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name=context.base_picture.header.name)

    with pytest.raises(ValueError, match="already registered"):

        @register_analyzer(key="plugin-kind-collider", version="1", kinds=("plugin.shared",))
        def collider(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    assert [spec.key for spec in get_registered_plugin_analyzers()] == ["plugin-kind-owner"]
    assert finding_severity("plugin.shared") == "warning"


def test_plugin_register_analyzer_carries_version_category_and_scope() -> None:
    @register_analyzer(
        key="plugin-fields",
        version="7",
        name="Plugin fields",
        description="Tests plugin spec fields.",
        category="style",
        scope="per-run",
        slow=True,
        kinds=("plugin.finding",),
        kind_metadata={"plugin.finding": FindingKindMetadata("warning", "Plugin finding")},
    )
    def run(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name=context.base_picture.header.name)

    (spec,) = get_registered_plugin_analyzers()
    assert spec.version == "7"
    assert spec.category == "style"
    assert spec.scope == "per-run"
    assert spec.slow is True
    assert spec.kinds == ("plugin.finding",)
    assert finding_severity("plugin.finding") == "warning"

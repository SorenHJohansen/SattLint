from collections.abc import Callable
from types import SimpleNamespace
from typing import (
    cast,
)

import pytest

from sattlint.analyzers import registry as registry_module
from sattlint.analyzers.framework import AnalysisContext, AnalyzerSpec, Report


def test_registry_catalog_metadata_and_key_helpers():
    catalog = registry_module.get_default_analyzer_catalog()

    entries = [metadata.to_dict() for metadata in catalog.analyzers]

    assert entries
    assert {entry["key"] for entry in entries} == set(registry_module.get_selectable_analyzer_keys())
    # Selection is per run, so the catalogue publishes no default or CLI flag.
    assert "cli_exposed" not in entries[0]
    # The public payload stays behaviour-backed: no fixture, acceptance, or
    # implementation bookkeeping leaks into it.
    expected_fields = {"key", "name", "description", "category", "severity"}
    assert set(entries[0]) == expected_fields


def test_removed_analyzers_are_neither_selectable_nor_catalogued():
    keys = set(registry_module.get_selectable_analyzer_keys())
    catalogued = {analyzer.spec.key for analyzer in registry_module.get_default_analyzer_catalog().analyzers}

    assert "spec-compliance" not in keys
    assert "version-drift" not in keys
    assert "spec-compliance" not in catalogued
    assert "version-drift" not in catalogued


def test_build_delivery_metadata_falls_back_for_unknown_analyzer_key():
    spec = AnalyzerSpec(
        key="custom-analyzer",
        name="Custom analyzer",
        description="Synthetic analyzer for fallback coverage.",
        run=lambda context: cast(Report, "custom-analyzer"),
    )

    delivery = registry_module.build_delivery_metadata(spec)

    assert delivery.severity == "warning"


def test_builtin_analyzer_delivery_severity_defaults():
    catalog = registry_module.get_default_analyzer_catalog()
    severity_by_key = {metadata.spec.key: metadata.delivery.severity for metadata in catalog.analyzers}

    assert severity_by_key == {
        "variables": "warning",
        "datatype-fields": "warning",
        "moduletype-usage": "warning",
        "module-layout": "warning",
        "picture-display-paths": "warning",
        "string-capacity": "warning",
        "string-style": "info",
        "icf": "warning",
        "sfc": "warning",
        "comment-code": "info",
        "alarm-integrity": "warning",
        "cyclomatic-complexity": "info",
        "same-cycle": "warning",
        "dataflow": "warning",
        "library-contracts": "warning",
    }


def test_default_runner_closures_reach_every_declared_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    from sattlint.analyzers import _registry_specs as registry_specs_module  # noqa: PLC0415
    from sattlint.analyzers._registry_spec_templates import default_spec_templates  # noqa: PLC0415

    calls: list[str] = []

    class _EntrypointModule:
        def __getattr__(self, name: str) -> Callable[..., str]:
            def _run(_context: AnalysisContext) -> str:
                calls.append(name)
                return name

            return _run

    def _import(_name: str) -> _EntrypointModule:
        return _EntrypointModule()

    monkeypatch.setattr(registry_specs_module, "import_module", _import)

    context = cast(AnalysisContext, SimpleNamespace(base_picture="bp"))
    specs = {spec.key: spec for spec in registry_module.get_default_analyzers()}
    templates = {template.key: template for template in default_spec_templates()}

    for key, template in templates.items():
        assert specs[key].run(context) == template.entrypoint

    assert set(calls) == {template.entrypoint for template in templates.values()}


def test_run_registry_analyzer_falls_back_to_spec_runner_without_registry_attr():
    from sattlint.analyzers._registry_dispatch import run_registry_analyzer  # noqa: PLC0415

    report = SimpleNamespace(issues=[])
    seen: dict[str, object] = {}

    def _run(context: AnalysisContext) -> Report:
        seen["context"] = context
        return cast(Report, report)

    context = cast(AnalysisContext, SimpleNamespace(base_picture="bp", shared_artifacts=None))
    spec = AnalyzerSpec(
        key="custom-analyzer",
        name="Custom analyzer",
        description="",
        run=_run,
    )

    assert run_registry_analyzer(spec, context) is report
    assert seen["context"] is context


def test_run_registry_analyzer_passes_shared_artifacts_to_dataflow():
    from sattlint.analyzers._registry_dispatch import run_registry_analyzer  # noqa: PLC0415
    from sattlint.analyzers.framework import AnalyzerSpec  # noqa: PLC0415

    report = SimpleNamespace(issues=[])
    seen: dict[str, object] = {}
    shared_artifacts = object()

    def _run(context: AnalysisContext) -> Report:
        seen["context"] = context
        return cast(Report, report)

    spec = AnalyzerSpec(
        key="dataflow",
        name="Dataflow",
        description="",
        run=_run,
    )
    context = cast(
        AnalysisContext,
        SimpleNamespace(
            base_picture="bp",
            graph=None,
            debug=False,
            target_is_library=True,
            config={"profile": "test"},
            shared_artifacts=shared_artifacts,
            unavailable_libraries={"MissingLib"},
            include_dependency_moduletype_usage=None,
        ),
    )

    assert run_registry_analyzer(spec, context) is report
    assert seen["context"] is context

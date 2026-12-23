# pyright: reportPrivateUsage=false
"""Selectable analyzer specs are cached by the plugin registry generation."""

from __future__ import annotations

import pytest

from sattlint.analyzers import plugin as plugin_module
from sattlint.analyzers import registry as registry_module
from sattlint.analyzers.framework import AnalysisContext, AnalyzerSpec, SimpleReport


def test_selectable_specs_reuse_one_build_until_a_plugin_changes_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_module._selectable_analyzers_for_generation.cache_clear()
    calls = 0
    real_default = registry_module.get_default_analyzers

    def counting_default() -> list[AnalyzerSpec]:
        nonlocal calls
        calls += 1
        return real_default()

    monkeypatch.setattr(registry_module, "get_default_analyzers", counting_default)

    try:
        first = registry_module.get_selectable_analyzers()
        second = registry_module.get_selectable_analyzers()
        assert calls == 1
        assert first[0] is second[0]

        @plugin_module.register_analyzer(
            key="cache-probe-plugin",
            version="test-1",
            category="heuristic",
            scope="per-target",
        )
        def run(context: AnalysisContext) -> SimpleReport:
            del context
            return SimpleReport(name="cache-probe-plugin")

        third = registry_module.get_selectable_analyzers()
        assert calls == 2
        assert "cache-probe-plugin" in [spec.key for spec in third]
    finally:
        plugin_module.clear_registered_plugin_analyzers()
        registry_module._selectable_analyzers_for_generation.cache_clear()

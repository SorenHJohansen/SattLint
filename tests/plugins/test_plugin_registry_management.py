# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false
"""Plugin ownership, disabled discovery, and failure isolation."""

from __future__ import annotations

from collections.abc import Iterator
from importlib.metadata import EntryPoint, EntryPoints
from pathlib import Path

import pytest

from sattlint.analyzers import plugin as plugin_module
from sattlint.analyzers.framework import AnalysisContext, SimpleReport
from sattlint.analyzers.plugin import (
    clear_registered_plugin_analyzers,
    entry_point_distribution_key,
    get_disabled_plugin_distributions,
    get_registered_plugin_analyzers,
    normalize_distribution_name,
    peek_plugin_runtime_snapshot,
    register_analyzer,
    set_disabled_plugin_distributions,
)
from sattlint.application.findings import finding_severity
from sattlint.findings.kinds import finding_kind_metadata
from tests.helpers.plugin_distribution import make_distribution


def _no_entry_points(*, group: str) -> EntryPoints:
    del group
    return EntryPoints()


@pytest.fixture(autouse=True)
def _clean_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(plugin_module, "entry_points", _no_entry_points)
    clear_registered_plugin_analyzers()
    yield
    clear_registered_plugin_analyzers()


def _install_entry_points(monkeypatch: pytest.MonkeyPatch, *items: EntryPoint) -> None:
    discovered = EntryPoints(items)

    def _entry_points(*, group: str) -> EntryPoints:
        return discovered if group == plugin_module.ANALYZER_ENTRY_POINT_GROUP else EntryPoints()

    monkeypatch.setattr(plugin_module, "entry_points", _entry_points)


def test_distribution_names_are_normalized() -> None:
    assert normalize_distribution_name("My_Plugin.Name") == "my-plugin-name"
    assert normalize_distribution_name("  ") == ""
    assert isinstance(entry_point_distribution_key(EntryPoint("x", "m:f", "sattlint.analyzers")), str)


def test_entry_point_plugins_keep_distribution_ownership_and_settings_namespaces(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    distribution = make_distribution(
        "My-Plugin",
        version="2.1.0",
        summary="Codebase checks.",
        entry_points=(("checks", "tests.helpers.plugin_management_fixture:register_owned"),),
        location="/plugins/site-packages",
    )
    _install_entry_points(monkeypatch, *distribution.entry_points)

    analyzers = get_registered_plugin_analyzers()
    by_key = {spec.key: spec for spec in analyzers}
    assert set(by_key) == {"owned-one", "owned-two"}
    first = by_key["owned-one"]
    assert first.plugin is not None
    assert first.plugin.distribution == "My-Plugin"
    assert first.plugin.distribution_key == "my-plugin"
    assert first.plugin.version == "2.1.0"
    assert first.plugin.entry_point_name == "checks"
    assert first.plugin.entry_point_value == "tests.helpers.plugin_management_fixture:register_owned"
    assert first.plugin.location == str(Path("/plugins/site-packages"))
    assert first.settings_namespaces == ("my-plugin",)
    assert first.slow is False
    assert by_key["owned-two"].settings_namespaces == ("my-plugin", "second-plugin")
    assert by_key["owned-two"].slow is True
    snapshot = peek_plugin_runtime_snapshot()
    assert snapshot.discovery_loaded is True
    assert snapshot.loaded_distribution_keys == frozenset({"my-plugin"})
    assert snapshot.failures == ()
    assert entry_point_distribution_key(distribution.entry_points[0]) == "my-plugin"


def test_disabled_distribution_is_not_loaded(monkeypatch: pytest.MonkeyPatch) -> None:
    distribution = make_distribution(
        "My-Plugin",
        entry_points=(("checks", "tests.helpers.plugin_management_fixture:register_owned"),),
    )
    _install_entry_points(monkeypatch, *distribution.entry_points)
    set_disabled_plugin_distributions(["MY_plugin"])

    assert get_disabled_plugin_distributions() == frozenset({"my-plugin"})
    assert get_registered_plugin_analyzers() == ()
    snapshot = peek_plugin_runtime_snapshot()
    assert snapshot.loaded_distribution_keys == frozenset()
    assert snapshot.failures == ()


def test_partial_plugin_failure_rolls_back_without_blocking_other_plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    failing = make_distribution(
        "A-Failing-Plugin",
        version="0.9.0",
        entry_points=(("broken", "tests.helpers.plugin_management_fixture:register_partial_failure"),),
    )
    healthy = make_distribution(
        "B-Healthy-Plugin",
        version="1.0.0",
        entry_points=(("checks", "tests.helpers.plugin_management_fixture:register_owned"),),
    )
    _install_entry_points(monkeypatch, *failing.entry_points, *healthy.entry_points)

    keys = {spec.key for spec in get_registered_plugin_analyzers()}

    assert keys == {"owned-one", "owned-two"}
    assert finding_severity("partial.kind") is None
    assert finding_kind_metadata("partial.kind") is None
    snapshot = peek_plugin_runtime_snapshot()
    assert snapshot.loaded_distribution_keys == frozenset({"b-healthy-plugin"})
    assert len(snapshot.failures) == 1
    failure = snapshot.failures[0]
    assert failure.distribution == "A-Failing-Plugin"
    assert failure.distribution_key == "a-failing-plugin"
    assert failure.version == "0.9.0"
    assert failure.entry_point_name == "broken"
    assert "late registration failure" in failure.message


def test_duplicate_analyzer_key_is_isolated_to_the_second_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    first = make_distribution(
        "First-Plugin",
        entry_points=(("checks", "tests.helpers.plugin_management_fixture:register_owned"),),
    )
    second = make_distribution(
        "Second-Plugin",
        entry_points=(("checks", "tests.helpers.plugin_management_fixture:register_owned"),),
    )
    _install_entry_points(monkeypatch, *first.entry_points, *second.entry_points)

    specs = get_registered_plugin_analyzers()
    snapshot = peek_plugin_runtime_snapshot()

    assert {spec.key for spec in specs} == {"owned-one", "owned-two"}
    assert all(spec.plugin is not None and spec.plugin.distribution_key == "first-plugin" for spec in specs)
    assert len(snapshot.failures) == 1
    assert snapshot.failures[0].distribution_key == "second-plugin"
    assert "already registered" in snapshot.failures[0].message


def test_register_analyzer_validates_and_stores_settings_namespaces() -> None:
    with pytest.raises(ValueError, match="empty settings namespace"):

        @register_analyzer(key="space-empty", version="1", settings_namespaces=(" ",))
        def empty_space(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    with pytest.raises(ValueError, match="duplicate settings namespace"):

        @register_analyzer(key="space-dup", version="1", settings_namespaces=("one", "one"))
        def duplicate_space(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name=context.base_picture.header.name)

    @register_analyzer(key="space-ok", version="1", settings_namespaces=("one", "two"))
    def valid_space(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name=context.base_picture.header.name)

    (spec,) = get_registered_plugin_analyzers()
    assert spec.plugin is None
    assert spec.settings_namespaces == ("one", "two")


def test_entry_point_ownership_fallbacks_and_zero_analyzer_plugin(monkeypatch: pytest.MonkeyPatch) -> None:
    class _OddDistribution:
        def __init__(self) -> None:
            self.metadata: dict[str, str] = {}
            self.name = ""
            self.version = ""

        def locate_file(self, path: str) -> object:
            del path
            raise OSError("gone")

    ep = EntryPoint("x", "m:f", plugin_module.ANALYZER_ENTRY_POINT_GROUP)
    ep._for(_OddDistribution())  # pyright: ignore[reportPrivateUsage]
    owner = plugin_module._entry_point_ownership(ep)
    assert owner is not None
    assert owner.distribution == "<unknown>"
    assert owner.distribution_key == "unknown"
    assert owner.location == ""

    zero = make_distribution(
        "Zero-Plugin",
        entry_points=(("empty", "tests.helpers.plugin_management_fixture:register_nothing"),),
    )
    _install_entry_points(monkeypatch, *zero.entry_points)
    assert get_registered_plugin_analyzers() == ()
    assert peek_plugin_runtime_snapshot().loaded_distribution_keys == frozenset({"zero-plugin"})

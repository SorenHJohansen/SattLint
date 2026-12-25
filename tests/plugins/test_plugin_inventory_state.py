"""Plugin state, inventory, provenance, and environment detection."""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from importlib import metadata
from pathlib import Path

import pytest

from sattlint.analyzers import plugin as plugin_module
from sattlint.analyzers.framework import AnalyzerSpec, PluginOwnership, SimpleReport
from sattlint.analyzers.plugin import PluginLoadFailure, PluginRuntimeSnapshot, clear_registered_plugin_analyzers
from sattlint.config import paths as _config_paths
from sattlint.plugins import inventory as inventory_module
from sattlint.plugins import state as state_module
from sattlint.plugins.environment import detect_environment
from sattlint.plugins.inventory import build_inventory, explain_missing_analyzers, redact_sensitive_text, redact_url
from sattlint.plugins.models import (
    ManagedInstallation,
    PluginAnalyzerInfo,
    PluginRecord,
    PluginSource,
    PluginState,
)
from tests.helpers.plugin_distribution import FakeDistribution, make_distribution, make_entry_point

_ORIGINAL_PLUGIN_STATE_PATH_LOCATION = _config_paths.plugin_state_path_location


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    clear_registered_plugin_analyzers()
    yield
    clear_registered_plugin_analyzers()


def _analyzer(
    key: str = "owned-one", *, namespaces: tuple[str, ...] = ("my-plugin",), slow: bool = False
) -> PluginAnalyzerInfo:
    return PluginAnalyzerInfo(
        key=key,
        name="Owned one",
        category="heuristic",
        description="Description.",
        scope="per-target",
        version="1.0.0",
        settings_namespaces=namespaces,
        slow=slow,
    )


def _spec(
    key: str, distribution: str, *, namespaces: tuple[str, ...] = ("my-plugin",), slow: bool = False
) -> AnalyzerSpec:
    normalized = plugin_module.normalize_distribution_name(distribution)
    return AnalyzerSpec(
        key=key,
        name="Owned one",
        description="Description.",
        run=lambda context: SimpleReport(name=context.base_picture.header.name),
        version="1.0.0",
        category="heuristic",
        scope="per-target",
        plugin=PluginOwnership(
            distribution=distribution,
            distribution_key=normalized,
            version="1.0.0",
            entry_point_name="checks",
            entry_point_value="fixture:register",
            location="/site-packages",
        ),
        settings_namespaces=namespaces,
        slow=slow,
    )


def _runtime(
    *,
    loaded: frozenset[str] = frozenset(),
    disabled: frozenset[str] = frozenset(),
    failures: tuple[PluginLoadFailure, ...] = (),
    analyzers: tuple[AnalyzerSpec, ...] = (),
) -> PluginRuntimeSnapshot:
    return PluginRuntimeSnapshot(
        discovery_loaded=True,
        loaded_distribution_keys=loaded,
        disabled_distribution_keys=disabled,
        failures=failures,
        plugin_analyzers=analyzers,
    )


def test_plugin_state_round_trip_and_mutations(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "plugins.json"
    installation = ManagedInstallation(
        distribution="My-Plugin",
        distribution_key="my-plugin",
        source=PluginSource(kind="git", value="https://example.test/my.git", requested="v1"),
        analyzers=(_analyzer(slow=True),),
        settings_namespaces=("my-plugin",),
    )
    state_module.save_plugin_state(
        PluginState(disabled=frozenset({"my-plugin"}), installations=(installation,)),
        path,
    )
    loaded = state_module.load_plugin_state(path)
    assert loaded.disabled == frozenset({"my-plugin"})
    assert loaded.installations == (installation,)
    assert loaded.installations[0].analyzers[0].slow is True

    state_module.set_distribution_disabled("my-plugin", False, path)
    updated = state_module.record_managed_installation(
        ManagedInstallation(
            distribution="Other",
            distribution_key="other",
            source=PluginSource(kind="wheel", value="/tmp/other.whl"),
            analyzers=(),
        ),
        path,
    )
    assert updated.disabled == frozenset()
    assert {item.distribution_key for item in updated.installations} == {"my-plugin", "other"}
    after_remove = state_module.remove_managed_installation("MY-PLUGIN", path)
    assert {item.distribution_key for item in after_remove.installations} == {"other"}
    before_empty = state_module.set_distribution_disabled("  ", True, path)
    assert before_empty.disabled == frozenset()


def test_corrupt_plugin_state_is_reported_and_preserved(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "plugins.json"
    path.write_text("{not json", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="SattLint"):
        loaded = state_module.load_plugin_state(path)

    assert loaded == PluginState()
    backup = tmp_path / "plugins.json.corrupt"
    assert backup.read_text(encoding="utf-8") == "{not json"
    assert not path.exists()
    assert any("corrupt" in record.getMessage() and str(path) in record.getMessage() for record in caplog.records)

    path.write_text("[]", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="SattLint"):
        assert state_module.load_plugin_state(path) == PluginState()
    assert (tmp_path / "plugins.json.corrupt.1").read_text(encoding="utf-8") == "[]"


def test_plugin_state_save_uses_unique_temp_files_and_cleans_up(tmp_path: Path) -> None:
    path = tmp_path / "plugins.json"
    fixed_temporary = tmp_path / "plugins.json.tmp"
    fixed_temporary.write_text("keep", encoding="utf-8")
    saved = PluginState(disabled=frozenset({"my-plugin"}))

    state_module.save_plugin_state(saved, path)

    assert fixed_temporary.read_text(encoding="utf-8") == "keep"
    assert state_module.load_plugin_state(path) == saved
    assert sorted(item.name for item in tmp_path.iterdir()) == ["plugins.json", "plugins.json.tmp"]


def test_plugin_state_concurrent_updates_keep_all_entries(tmp_path: Path) -> None:
    path = tmp_path / "plugins.json"
    keys = [f"plugin-{index}" for index in range(12)]

    def _disable(key: str) -> PluginState:
        return state_module.set_distribution_disabled(key, True, path)

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(_disable, keys))

    loaded = state_module.load_plugin_state(path)
    assert loaded.disabled == frozenset(keys)
    assert sorted(item.name for item in tmp_path.iterdir()) == ["plugins.json"]


def test_plugin_state_lock_retries_transient_permission_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "plugins.json"
    lock_path = tmp_path / "plugins.json.lock"
    original_open = state_module.os.open
    attempts = 0

    def _open(
        path_arg: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
    ) -> int:
        nonlocal attempts
        if path_arg == lock_path and attempts == 0:
            attempts += 1
            raise PermissionError("lock file is being deleted")
        return original_open(path_arg, flags, mode)

    monkeypatch.setattr(state_module.os, "open", _open)

    state_module.save_plugin_state(PluginState(disabled=frozenset({"my-plugin"})), path)

    assert attempts == 1
    assert not lock_path.exists()
    assert state_module.load_plugin_state(path).disabled == frozenset({"my-plugin"})


def test_plugin_state_read_and_decode_errors_are_reported(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    directory = tmp_path / "state-dir"
    directory.mkdir()
    with caplog.at_level(logging.WARNING, logger="SattLint"):
        assert state_module.load_plugin_state(directory) == PluginState()
    assert any("Could not read plugin state file" in record.getMessage() for record in caplog.records)

    invalid = tmp_path / "plugins.json"
    invalid.write_bytes(b"\xff\xfe")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="SattLint"):
        assert state_module.load_plugin_state(invalid) == PluginState()
    assert (tmp_path / "plugins.json.corrupt").read_bytes() == b"\xff\xfe"
    assert any("invalid UTF-8" in record.getMessage() for record in caplog.records)


def test_plugin_state_corrupt_backup_failure_is_reported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = tmp_path / "plugins.json"
    path.write_text("{not json", encoding="utf-8")

    def _fail_replace(self: Path, target: Path) -> Path:
        del self, target
        raise OSError("cannot move")

    monkeypatch.setattr(Path, "replace", _fail_replace)
    with caplog.at_level(logging.WARNING, logger="SattLint"):
        assert state_module.load_plugin_state(path) == PluginState()
    assert path.exists()
    assert any("could not be preserved" in record.getMessage() for record in caplog.records)


def test_plugin_state_lock_stale_cleanup_timeout_and_missing_stat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "plugins.json"
    lock_path = tmp_path / "plugins.json.lock"
    lock_path.write_text("stale", encoding="utf-8")
    stale_time = time.time() - 60
    os.utime(lock_path, (stale_time, stale_time))

    state_module.save_plugin_state(PluginState(disabled=frozenset({"my-plugin"})), path)
    assert not lock_path.exists()
    assert state_module.load_plugin_state(path).disabled == frozenset({"my-plugin"})

    lock_path.write_text("fresh", encoding="utf-8")
    monkeypatch.setattr("sattlint.plugins.state._LOCK_TIMEOUT_SECONDS", 0.0)
    with pytest.raises(OSError, match="Timed out waiting for the plugin state lock"):
        state_module.save_plugin_state(PluginState(), path)
    lock_path.unlink()

    lock_path.write_text("fresh", encoding="utf-8")
    original_stat = Path.stat

    def _stat_or_fail(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        if self == lock_path:
            raise OSError("stat failed")
        return original_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", _stat_or_fail)
    with pytest.raises(OSError, match="Timed out waiting for the plugin state lock"):
        state_module.save_plugin_state(PluginState(), path)
    lock_path.unlink()
    monkeypatch.setattr(Path, "stat", original_stat)


def test_plugin_state_save_failure_cleans_up_temporary_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "plugins.json"

    def _fail_replace(source: object, target: object) -> None:
        del source, target
        raise OSError("replace failed")

    monkeypatch.setattr(state_module.os, "replace", _fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        state_module.save_plugin_state(PluginState(), path)
    assert list(tmp_path.iterdir()) == []


def test_plugin_state_disable_with_unknown_source_keeps_installation(
    tmp_path: Path,
) -> None:
    path = tmp_path / "plugins.json"
    installation = ManagedInstallation(
        distribution="Fixture-Plugin",
        distribution_key="fixture-plugin",
        source=PluginSource(),
    )

    state_module.set_distribution_disabled("fixture-plugin", True, path, installation=installation)

    loaded = state_module.load_plugin_state(path)
    assert loaded.installations == (installation,)
    assert loaded.disabled == frozenset({"fixture-plugin"})


def test_plugin_state_parses_partial_and_malformed_documents(tmp_path: Path) -> None:
    path = tmp_path / "plugins.json"
    path.write_text("not json", encoding="utf-8")
    assert state_module.load_plugin_state(path) == PluginState()

    path.write_text("[]", encoding="utf-8")
    assert state_module.load_plugin_state(path) == PluginState()
    path.write_text(
        json.dumps(
            {
                "installations": [],
                "disabled": [],
            }
        ),
        encoding="utf-8",
    )
    assert state_module.load_plugin_state(path) == PluginState()
    path.write_text(
        json.dumps(
            {
                "installations": {
                    "my-plugin": {
                        "distribution": "My-Plugin",
                        "source": {"kind": 5},
                        "analyzers": "bad",
                        "settings_namespaces": ["one"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    parsed = state_module.load_plugin_state(path)
    assert parsed.installations[0].source.kind == "unknown"
    assert parsed.installations[0].settings_namespaces == ("one",)

    document = {
        "disabled": ["My_Plugin", 4, ""],
        "installations": {
            "my-plugin": {
                "distribution": "My-Plugin",
                "source": {"kind": "invalid", "value": 3, "requested": None, "editable": True},
                "analyzers": [
                    {
                        "key": "a",
                        "name": "A",
                        "category": 3,
                        "description": None,
                        "scope": 1,
                        "version": 2,
                        "slow": True,
                    },
                    {"key": "", "name": "skip"},
                    "not a mapping",
                ],
                "settings_namespaces": ["one", 2, ""],
            },
            "missing-name": {"distribution": ""},
            "bad-install": "not a mapping",
        },
    }
    path.write_text(json.dumps(document), encoding="utf-8")

    loaded = state_module.load_plugin_state(path)

    assert loaded.disabled == frozenset({"my-plugin"})
    assert len(loaded.installations) == 1
    installation = loaded.installations[0]
    assert installation.distribution == "My-Plugin"
    assert installation.source.kind == "unknown"
    assert installation.source.value == ""
    assert installation.source.editable is True
    assert [analyzer.key for analyzer in installation.analyzers] == ["a"]
    assert installation.analyzers[0].category == "correctness"
    assert installation.analyzers[0].scope == "per-target"
    assert installation.analyzers[0].version == ""
    assert installation.analyzers[0].slow is True
    assert installation.settings_namespaces == ("one",)


def test_plugin_state_installations_derive_namespaces_from_analyzers(tmp_path: Path) -> None:
    path = tmp_path / "plugins.json"
    document = {
        "installations": {
            "my-plugin": {
                "distribution": "My-Plugin",
                "analyzers": [{"key": "a", "name": "A", "settings_namespaces": ["beta", "alpha"]}],
            }
        }
    }
    path.write_text(json.dumps(document), encoding="utf-8")

    loaded = state_module.load_plugin_state(path)

    assert loaded.installations[0].settings_namespaces == ("alpha", "beta")
    assert loaded.installations[0].analyzers[0].slow is False


def test_configure_registry_disabled_plugins_applies_state(tmp_path: Path) -> None:
    path = tmp_path / "plugins.json"
    state_module.save_plugin_state(PluginState(disabled=frozenset({"my-plugin"})), path)

    result = state_module.configure_registry_disabled_plugins(path)

    assert result == frozenset({"my-plugin"})
    assert plugin_module.get_disabled_plugin_distributions() == frozenset({"my-plugin"})


@pytest.mark.parametrize(
    ("kwargs", "expected_type", "supported"),
    [
        (
            {
                "prefix": "/usr",
                "base_prefix": "/usr",
                "stdlib_dir": "/tmp/no-marker",
                "executable": "/usr/bin/python3",
                "site_packages": "/usr/lib/python3/site-packages",
                "python_version": "3.13.1",
            },
            "system",
            False,
        ),
        (
            {
                "prefix": "/home/user/.local/pipx/venvs/sattlint",
                "base_prefix": "/usr",
                "stdlib_dir": "/tmp/no-marker",
                "executable": "/home/user/.local/pipx/venvs/sattlint/bin/python",
                "site_packages": "/home/user/.local/pipx/venvs/sattlint/lib/site-packages",
            },
            "pipx",
            True,
        ),
        (
            {
                "prefix": "/home/user/.local/share/uv/tools/sattlint",
                "base_prefix": "/usr",
                "stdlib_dir": "/tmp/no-marker",
                "env": {"UV_TOOL_DIR": "/home/user/.local/share/uv/tools"},
            },
            "uv tool",
            True,
        ),
        (
            {
                "prefix": "/project/.venv",
                "base_prefix": "/usr",
                "stdlib_dir": "/tmp/no-marker",
            },
            "virtual environment",
            True,
        ),
    ],
)
def test_detect_environment_variants(
    tmp_path: Path,
    kwargs: dict[str, object],
    expected_type: str,
    supported: bool,
) -> None:
    values = dict(kwargs)
    values.setdefault("env", {})
    if "stdlib_dir" not in values or values["stdlib_dir"] == "/tmp/no-marker":
        values["stdlib_dir"] = str(tmp_path)
    environment = detect_environment(**values)  # type: ignore[arg-type]

    assert environment.environment_type == expected_type
    assert environment.install_supported is supported
    assert bool(environment.refusal_reason) is not supported


def test_detect_environment_allows_a_virtualenv_with_a_marked_base_stdlib(tmp_path: Path) -> None:
    (tmp_path / "EXTERNALLY-MANAGED").write_text("", encoding="utf-8")

    environment = detect_environment(
        prefix=tmp_path / "venv",
        base_prefix=tmp_path / "base",
        stdlib_dir=tmp_path,
        python_version="3.13.0",
    )

    assert environment.install_supported is True
    assert environment.refusal_reason == ""
    assert environment.python_version == "3.13.0"

    system = detect_environment(
        prefix=tmp_path / "system",
        base_prefix=tmp_path / "system",
        stdlib_dir=tmp_path,
    )
    assert system.install_supported is False
    assert "externally managed" in system.refusal_reason.lower()


def test_inventory_groups_entry_points_and_resolves_statuses(
    tmp_path: Path,
) -> None:
    active_dist = make_distribution(
        "Managed-Plugin",
        version="1.2.0",
        summary="Managed checks.",
        entry_points=(("checks", "fixture:register"), ("extra", "fixture:register_two")),
        location="/plugins/managed",
    )
    disabled_dist = make_distribution(
        "Disabled-Plugin",
        version="0.5.0",
        entry_points=(("checks", "fixture:disabled"),),
    )
    installed_dist = make_distribution(
        "Installed-Plugin",
        version="1.0.0",
        entry_points=(("checks", "fixture:installed"),),
        direct_url=json.dumps({"url": "file:///work/source", "dir_info": {"editable": True}}),
    )
    no_plugin_dist = make_distribution("Plain-Library")
    no_plugin_dist.entry_points = (make_entry_point("other", "fixture:other", group="console_scripts"),)
    stored = ManagedInstallation(
        distribution="Managed-Plugin",
        distribution_key="managed-plugin",
        source=PluginSource(kind="package-index", value="managed-plugin>=1"),
        analyzers=(_analyzer("stored"),),
    )
    state = PluginState(
        disabled=frozenset({"disabled-plugin"}),
        installations=(stored,),
    )
    runtime = _runtime(
        loaded=frozenset({"managed-plugin"}),
        analyzers=(_spec("owned-one", "Managed-Plugin", namespaces=("my-plugin", "second"), slow=True),),
    )

    records = build_inventory(
        state=state,
        runtime=runtime,
        distributions=[active_dist, disabled_dist, installed_dist, no_plugin_dist],
    )
    by_key = {record.distribution_key: record for record in records}

    assert set(by_key) == {"managed-plugin", "disabled-plugin", "installed-plugin"}
    active = by_key["managed-plugin"]
    assert active.status == "active"
    assert active.enabled is True
    assert active.loaded is True
    assert active.editable is False
    assert active.source.kind == "package-index"
    assert active.source.value == "managed-plugin>=1"
    assert active.location == str(Path("/plugins/managed"))
    assert [entry.name for entry in active.entry_points] == ["checks", "extra"]
    assert [analyzer.key for analyzer in active.analyzers] == ["owned-one"]
    assert active.analyzers[0].slow is True
    assert active.settings_namespaces == ("my-plugin", "second")
    disabled = by_key["disabled-plugin"]
    assert disabled.status == "disabled"
    assert disabled.enabled is False
    assert disabled.analyzers == ()
    installed = by_key["installed-plugin"]
    assert installed.status == "installed"
    assert installed.editable is True
    assert installed.source.kind == "local-directory"
    assert installed.source.value == "/work/source"

    restart_records = build_inventory(
        state=state,
        runtime=runtime,
        pending_restart_keys=("managed-plugin",),
        distributions=[active_dist, disabled_dist, installed_dist],
    )
    by_key = {record.distribution_key: record for record in restart_records}
    assert by_key["managed-plugin"].status == "restart-required"
    assert by_key["disabled-plugin"].status == "disabled"


def test_inventory_failures_unloaded_plugins_and_pending_removal() -> None:
    failed_dist = make_distribution(
        "Failed-Plugin",
        version="2.0.0",
        entry_points=(("broken", "fixture:broken"),),
    )
    unloaded_dist = make_distribution(
        "Unloaded-Plugin",
        version="1.0.0",
        entry_points=(("checks", "fixture:unloaded"),),
    )
    failure = PluginLoadFailure(
        distribution="Failed-Plugin",
        distribution_key="failed-plugin",
        version="2.0.0",
        entry_point_name="broken",
        entry_point_value="fixture:broken",
        message="boom",
    )
    state = PluginState(
        installations=(
            ManagedInstallation(
                distribution="Failed-Plugin",
                distribution_key="failed-plugin",
                source=PluginSource(kind="git", value="https://example.test/repo@main", requested="main"),
                analyzers=(_analyzer("failed-analyzer", slow=True),),
            ),
        )
    )
    removed = PluginRecord(
        distribution="Removed-Plugin",
        distribution_key="removed-plugin",
        version="1.0.0",
        summary="Removed",
        location="",
        editable=False,
        source=PluginSource(kind="wheel", value="/tmp/removed.whl"),
        entry_points=(),
        analyzers=(_analyzer("removed-analyzer"),),
        settings_namespaces=("removed",),
        status="active",
        enabled=True,
        loaded=True,
    )

    records = build_inventory(
        state=state,
        runtime=_runtime(failures=(failure,)),
        pending_removal=(removed,),
        distributions=[failed_dist, unloaded_dist],
    )
    by_key = {record.distribution_key: record for record in records}

    assert by_key["failed-plugin"].status == "failed"
    assert by_key["failed-plugin"].failure == "boom"
    assert by_key["failed-plugin"].source.kind == "git"
    assert [analyzer.key for analyzer in by_key["failed-plugin"].analyzers] == ["failed-analyzer"]
    assert by_key["failed-plugin"].analyzers[0].slow is True
    assert by_key["unloaded-plugin"].status == "installed"
    assert by_key["unloaded-plugin"].loaded is False
    assert by_key["removed-plugin"].status == "restart-required"


def test_inventory_default_state_runtime_and_removed_record_already_present() -> None:
    dist = make_distribution(
        "Present-Plugin",
        entry_points=(("checks", "fixture:present"),),
    )
    pending = PluginRecord(
        distribution="Present-Plugin",
        distribution_key="present-plugin",
        version="1.0.0",
        summary="",
        location="",
        editable=False,
        source=PluginSource(),
        entry_points=(),
        analyzers=(),
        settings_namespaces=(),
        status="active",
        enabled=True,
        loaded=True,
    )

    records = build_inventory(pending_removal=(pending,), distributions=[dist])

    assert len(records) == 1
    assert records[0].status == "installed"


def test_inventory_derives_sources_from_direct_url_metadata() -> None:
    git_dist = make_distribution(
        "Git-Plugin",
        entry_points=(("checks", "fixture:git"),),
        direct_url=json.dumps(
            {
                "url": "https://user:secret@example.test/repo.git?token=abc",
                "vcs_info": {"requested_revision": "v1.2.0"},
            }
        ),
    )
    wheel_dist = make_distribution(
        "Wheel-Plugin",
        entry_points=(("checks", "fixture:wheel"),),
        direct_url=json.dumps({"url": "file:///tmp/wheel_plugin-1.0-py3-none-any.whl"}),
    )
    broken_dist = make_distribution(
        "Broken-Plugin",
        entry_points=(("checks", "fixture:broken"),),
        direct_url="{bad json",
    )
    invalid_dist = make_distribution(
        "Invalid-Plugin",
        entry_points=(("checks", "fixture:invalid"),),
        direct_url="[]",
    )
    unknown_dist = make_distribution(
        "Unknown-Plugin",
        entry_points=(("checks", "fixture:unknown"),),
        direct_url=json.dumps({"url": "https://example.test/archive.tar.gz"}),
    )

    records = build_inventory(
        state=PluginState(),
        runtime=_runtime(),
        distributions=[git_dist, wheel_dist, broken_dist, invalid_dist, unknown_dist],
    )
    by_key = {record.distribution_key: record for record in records}

    git_source = by_key["git-plugin"].source
    assert git_source.kind == "git"
    assert "secret" not in git_source.value
    assert "abc" not in git_source.value
    assert git_source.requested == "v1.2.0"
    assert by_key["wheel-plugin"].source.kind == "wheel"
    assert by_key["wheel-plugin"].source.value == "/tmp/wheel_plugin-1.0-py3-none-any.whl"
    assert by_key["broken-plugin"].source.kind == "unknown"
    assert by_key["invalid-plugin"].source.kind == "unknown"
    assert by_key["unknown-plugin"].source.kind == "unknown"


def test_inventory_handles_missing_location_and_text() -> None:
    class _BrokenDistribution(FakeDistribution):
        def locate_file(self, path: str | Path) -> Path:
            del path
            raise OSError("gone")

        def read_text(self, filename: str) -> str | None:
            del filename
            raise OSError("unreadable")

    distribution = _BrokenDistribution(
        name="",
        entry_points=(),
    )
    entry_point = inventory_module.metadata.EntryPoint(
        name="checks",
        value="fixture:checks",
        group=plugin_module.ANALYZER_ENTRY_POINT_GROUP,
    )
    distribution.entry_points = (entry_point,)

    records = build_inventory(state=PluginState(), runtime=_runtime(), distributions=[distribution])

    assert records[0].distribution == "<unknown>"
    assert records[0].distribution_key == "unknown"
    assert records[0].location == ""
    assert records[0].source.kind == "unknown"


def test_redaction_helpers() -> None:
    assert redact_url("https://user:pass@example.test/repo?token=abc&x=1") == (
        "https://***@example.test/repo?token=***&x=1"
    )
    assert redact_sensitive_text("using ghp_abcdef123456 and https://u:p@host/repo") == (
        "using *** and https://***@host/repo"
    )


def test_explain_missing_analyzers_reports_plugin_reason() -> None:
    records = (
        PluginRecord(
            distribution="Broken-Plugin",
            distribution_key="broken-plugin",
            version="1.0.0",
            summary="",
            location="",
            editable=False,
            source=PluginSource(),
            entry_points=(),
            analyzers=(_analyzer("broken-key"),),
            settings_namespaces=(),
            status="failed",
            enabled=True,
            loaded=False,
            failure="failed to load",
        ),
        PluginRecord(
            distribution="Disabled-Plugin",
            distribution_key="disabled-plugin",
            version="1.0.0",
            summary="",
            location="",
            editable=False,
            source=PluginSource(),
            entry_points=(),
            analyzers=(_analyzer("disabled-key"),),
            settings_namespaces=(),
            status="disabled",
            enabled=False,
            loaded=False,
        ),
        PluginRecord(
            distribution="Restart-Plugin",
            distribution_key="restart-plugin",
            version="1.0.0",
            summary="",
            location="",
            editable=False,
            source=PluginSource(),
            entry_points=(),
            analyzers=(_analyzer("restart-key"),),
            settings_namespaces=(),
            status="restart-required",
            enabled=True,
            loaded=False,
        ),
        PluginRecord(
            distribution="Installed-Plugin",
            distribution_key="installed-plugin",
            version="1.0.0",
            summary="",
            location="",
            editable=False,
            source=PluginSource(),
            entry_points=(),
            analyzers=(_analyzer("inactive-key"),),
            settings_namespaces=(),
            status="installed",
            enabled=True,
            loaded=False,
        ),
    )

    explanations = explain_missing_analyzers(
        ["broken-key", "disabled-key", "restart-key", "inactive-key", "unknown-key"],
        records=records,
    )

    assert len(explanations) == 4
    assert "Broken-Plugin" in explanations[0] and "broken-key" in explanations[0]
    assert "disabled" in explanations[1]
    assert "restart" in explanations[2]
    assert "not active" in explanations[3]


def test_installed_requirements_reads_distribution_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    distributions = [
        make_distribution("My-Plugin", requires=("dep>=1",)),
        make_distribution(""),
    ]
    monkeypatch.setattr(metadata, "distributions", lambda: tuple(distributions))

    from sattlint.plugins.environment import installed_requirements  # noqa: PLC0415

    assert installed_requirements() == {"my-plugin": ("dep>=1",)}


def test_inventory_non_file_wheel_url() -> None:
    dist = make_distribution(
        "Wheel-Plugin",
        entry_points=(("checks", "fixture:wheel"),),
        direct_url=json.dumps({"url": "https://example.test/wheel_plugin-1.0.whl"}),
    )
    records = build_inventory(state=PluginState(), runtime=_runtime(), distributions=[dist])
    assert records[0].source.kind == "wheel"
    assert records[0].source.value == "https://example.test/wheel_plugin-1.0.whl"


def test_plugin_state_path_location_filename(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_config_paths, "_config_base_dir", lambda: Path("/tmp/config-base"))
    monkeypatch.setattr(_config_paths, "plugin_state_path_location", _ORIGINAL_PLUGIN_STATE_PATH_LOCATION)
    assert _config_paths.plugin_state_path_location() == Path("/tmp/config-base/plugins.json")

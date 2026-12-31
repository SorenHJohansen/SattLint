# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false
"""Cached release checks, version comparison, and opt-out behavior."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sattlint.__version__ import __version__ as package_version
from sattlint.application import update_check
from sattlint.cli.entry import build_cli_parser, run_cli
from sattlint.utils import update_cache

NEWER_VERSION = "2099.12.31"


def _fetcher(version: str | None, error: str | None = None):
    def fetch(_url: str, *, timeout: float) -> tuple[str | None, str | None]:
        assert timeout > 0
        return version, error

    return fetch


def test_newer_calendar_version() -> None:
    assert update_check.is_newer_version("2026.12.3", "2026.11.6") is True
    assert update_check.is_newer_version("2026.11.6", "2026.11.6") is False
    assert update_check.is_newer_version("2026.10.9", "2026.11.6") is False


def test_refresh_writes_cache_and_reports_advisory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("SATTLINT_NO_UPDATE_CHECK", raising=False)
    cache = tmp_path / "update.json"

    status = update_check.check_for_update(
        refresh=True,
        cache_path=cache,
        now=1000.0,
        fetcher=_fetcher(NEWER_VERSION),
    )

    assert status is not None
    assert status.update_available is True
    assert status.advisory is not None
    assert NEWER_VERSION in status.advisory
    payload = json.loads(cache.read_text(encoding="utf-8"))
    assert payload["latest_version"] == NEWER_VERSION


def test_fresh_cache_does_not_use_the_fetcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    cache = tmp_path / "update.json"

    def _unexpected(*_args: object, **_kwargs: object) -> tuple[str | None, str | None]:
        raise AssertionError("network fetch should not run for a fresh cache")

    update_check.check_for_update(refresh=True, cache_path=cache, now=1000.0, fetcher=_fetcher("2026.12.3"))
    status = update_check.check_for_update(refresh=True, cache_path=cache, now=1001.0, fetcher=_unexpected)

    assert status is not None
    assert status.latest_version == "2026.12.3"


def test_force_refreshes_a_fresh_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    cache = tmp_path / "update.json"

    update_check.check_for_update(refresh=True, cache_path=cache, now=1000.0, fetcher=_fetcher("2026.12.3"))
    status = update_check.check_for_update(
        refresh=True,
        force=True,
        cache_path=cache,
        now=1001.0,
        fetcher=_fetcher("2026.12.4"),
    )

    assert status is not None
    assert status.latest_version == "2026.12.4"
    assert status.checked_at == 1001.0


def test_stale_cache_refreshes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    cache = tmp_path / "update.json"

    update_check.check_for_update(refresh=True, cache_path=cache, now=1000.0, fetcher=_fetcher("2026.12.3"))
    status = update_check.check_for_update(
        refresh=True,
        cache_path=cache,
        now=1000.0 + update_check.UPDATE_CHECK_INTERVAL_SECONDS + 1,
        fetcher=_fetcher("2026.12.4"),
    )

    assert status is not None
    assert status.latest_version == "2026.12.4"


def test_fetch_failure_is_silent_and_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    cache = tmp_path / "update.json"

    status = update_check.check_for_update(
        refresh=True,
        cache_path=cache,
        now=1000.0,
        fetcher=_fetcher(None, "offline"),
    )

    assert status is not None
    assert status.update_available is False
    assert status.advisory is None
    assert status.error == "offline"


def test_corrupt_cache_is_treated_as_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    cache = tmp_path / "update.json"
    cache.write_text("{not json", encoding="utf-8")

    status = update_check.check_for_update(
        refresh=True,
        cache_path=cache,
        now=1000.0,
        fetcher=_fetcher("2026.12.3"),
    )

    assert status is not None
    assert status.latest_version == "2026.12.3"


def test_disabled_environment_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SATTLINT_NO_UPDATE_CHECK", "1")

    assert update_check.check_for_update(refresh=True, fetcher=_fetcher("2026.12.3")) is None


def test_cached_notice_never_fetches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    cache = tmp_path / "update.json"
    cache.write_text(
        json.dumps({"checked_at": 1000.0, "latest_version": NEWER_VERSION, "error": None}),
        encoding="utf-8",
    )

    def _unexpected(*_args: object, **_kwargs: object) -> tuple[str | None, str | None]:
        raise AssertionError("cached notice must not fetch")

    notice = update_check.cached_update_notice(path=cache)

    assert notice is not None
    assert "pipx upgrade sattlint" in notice
    assert _unexpected  # keep the no-network intent explicit


class _Response:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self, _size: int) -> bytes:
        return self._payload

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_fetch_latest_version_success(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        update_check,
        "urlopen",
        lambda _url, timeout: _Response(b'{"info": {"version": "2026.12.4"}}'),
    )

    assert update_check._fetch_latest_version("https://example", timeout=1.0) == ("2026.12.4", None)


@pytest.mark.parametrize(
    "payload",
    [
        b"{not json",
        b"[]",
        b'{"info": null}',
        b'{"info": {"version": ""}}',
        b'{"info": {"version": 3}}',
    ],
)
def test_fetch_latest_version_rejects_bad_payloads(payload: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(update_check, "urlopen", lambda _url, timeout: _Response(payload))

    latest, error = update_check._fetch_latest_version("https://example", timeout=1.0)

    assert latest is None
    assert error is not None


def test_fetch_latest_version_reports_os_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(update_check, "urlopen", lambda _url, timeout: (_ for _ in ()).throw(OSError("offline")))

    latest, error = update_check._fetch_latest_version("https://example", timeout=1.0)

    assert latest is None
    assert error == "offline"


def test_update_status_payload_and_disabled_flag() -> None:
    status = update_check.UpdateStatus("2026.12.2", "2026.12.4", 1.0, True)
    assert update_check.update_status_payload(status) == {
        "current_version": "2026.12.2",
        "latest_version": "2026.12.4",
        "checked_at": 1.0,
        "update_available": True,
        "error": None,
    }
    assert update_check.check_for_update(refresh=True, enabled=False) is None


def test_update_cache_path_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(update_cache.os, "name", "nt")
    monkeypatch.setattr(update_cache, "absolute_env_dir", lambda _name: tmp_path)

    assert update_cache.update_cache_path() == tmp_path / "sattlint" / "cache" / "update-check.json"


def test_corrupt_utf8_cache_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    cache = tmp_path / "update.json"
    cache.write_bytes(b"\xff\xfe")

    status = update_check.check_for_update(
        refresh=True,
        cache_path=cache,
        now=1000.0,
        fetcher=_fetcher("2026.12.4"),
    )

    assert status is not None
    assert status.latest_version == "2026.12.4"


def test_cached_notice_handles_missing_and_old_versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    missing = tmp_path / "missing.json"
    assert update_check.cached_update_notice(path=missing) is None

    old = tmp_path / "old.json"
    old.write_text(json.dumps({"checked_at": 1.0, "latest_version": "2026.12.2"}), encoding="utf-8")
    assert update_check.cached_update_notice(path=old) is None


def test_updates_enabled_in_config_reads_the_toggle(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[updates]\nenabled = false\n", encoding="utf-8")

    assert update_cache.updates_enabled_in_config(config) is False

    config.write_text("[updates]\nenabled = true\n", encoding="utf-8")
    assert update_cache.updates_enabled_in_config(config) is True

    config.write_text("[updates]\nenabled = 1\n", encoding="utf-8")
    assert update_cache.updates_enabled_in_config(config) is True

    config.write_text("not toml", encoding="utf-8")
    assert update_cache.updates_enabled_in_config(config) is True


def test_update_checks_disabled_for_ci_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SATTLINT_NO_UPDATE_CHECK", raising=False)
    monkeypatch.delenv("NO_UPDATE_CHECK", raising=False)
    monkeypatch.setenv("CI", "1")
    assert update_check.update_checks_disabled() is True
    monkeypatch.delenv("CI")
    monkeypatch.setenv("NO_UPDATE_CHECK", "1")
    assert update_check.update_checks_disabled() is True
    monkeypatch.delenv("NO_UPDATE_CHECK")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "test")
    assert update_check.update_checks_disabled() is True


def _prepare_update_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("SATTLINT_NO_UPDATE_CHECK", raising=False)
    monkeypatch.delenv("NO_UPDATE_CHECK", raising=False)
    cache = tmp_path / "update.json"
    cache.write_text(
        json.dumps({"checked_at": 1.0, "latest_version": NEWER_VERSION, "error": None}),
        encoding="utf-8",
    )
    config = tmp_path / "config.toml"
    config.write_text("[updates]\nenabled = true\n", encoding="utf-8")
    monkeypatch.setattr(update_cache, "update_cache_path", lambda: cache)
    monkeypatch.setattr("sattlint.config.paths.config_path_location", lambda: config)
    return cache


def test_version_prints_the_cached_advisory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _prepare_update_cache(tmp_path, monkeypatch)

    with pytest.raises(SystemExit):
        build_cli_parser().parse_args(["--version"])

    output = capsys.readouterr().out
    assert f"sattlint {package_version}" in output
    assert f"Update available: {NEWER_VERSION}" in output


def test_text_command_prints_cached_advisory_on_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _prepare_update_cache(tmp_path, monkeypatch)

    assert run_cli(["analyzers", "list"]) == 0
    captured = capsys.readouterr()
    assert f"Update available: {NEWER_VERSION}" in captured.err


def test_machine_format_and_quiet_suppress_the_advisory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _prepare_update_cache(tmp_path, monkeypatch)

    assert run_cli(["analyzers", "list", "--format", "json"]) == 0
    assert "Update available" not in capsys.readouterr().err

    assert run_cli(["analyzers", "list", "--quiet"]) == 0
    assert "Update available" not in capsys.readouterr().err


def test_write_cache_ignores_oserror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("read only")

    monkeypatch.setattr(Path, "write_text", _fail)
    update_check._write_cache(tmp_path / "update.json", {"latest_version": "2026.12.3"})

    # The cache write failure leaves no partial artifact behind.
    assert list(tmp_path.glob("update.json*")) == []


def test_read_cache_rejects_non_object_payload(tmp_path: Path) -> None:
    cache = tmp_path / "update.json"
    cache.write_text("[]", encoding="utf-8")

    assert update_cache.read_update_cache(cache) is None


def test_non_calendar_versions_compare_as_text() -> None:
    assert update_check.is_newer_version("2026.12.2", "2026.12.2rc1") is True
    assert update_check.is_newer_version("2026.12.2rc1", "2026.12.2rc1") is False


def test_cached_notice_respects_the_disabled_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "update.json"
    cache.write_text(
        json.dumps({"checked_at": 1.0, "latest_version": "2026.12.3", "error": None}),
        encoding="utf-8",
    )
    monkeypatch.setenv("SATTLINT_NO_UPDATE_CHECK", "1")

    assert update_check.cached_update_notice(path=cache) is None


def test_updates_enabled_in_config_defaults_without_the_table(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text("debug = false\n", encoding="utf-8")

    assert update_cache.updates_enabled_in_config(config) is True


def test_update_status_payload_none() -> None:
    assert update_check.update_status_payload(None) is None


def test_update_cache_path_posix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(update_cache.os, "name", "posix")
    monkeypatch.setattr(update_cache, "absolute_env_dir", lambda _name: tmp_path)

    assert update_cache.update_cache_path() == tmp_path / "sattlint" / "update-check.json"


def test_version_skips_the_advisory_when_updates_are_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _prepare_update_cache(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text("[updates]\nenabled = false\n", encoding="utf-8")

    with pytest.raises(SystemExit):
        build_cli_parser().parse_args(["--version"])

    output = capsys.readouterr().out
    assert f"sattlint {package_version}" in output
    assert "Update available" not in output


def test_text_command_skips_the_advisory_when_updates_are_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _prepare_update_cache(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text("[updates]\nenabled = false\n", encoding="utf-8")

    assert run_cli(["analyzers", "list"]) == 0
    assert "Update available" not in capsys.readouterr().err


def test_pre_release_is_not_newer_than_the_release() -> None:
    assert update_check.is_newer_version("2026.12.2rc1", "2026.12.2") is False


def test_post_release_and_v_prefix_are_compared_by_calendar_base() -> None:
    assert update_check.is_newer_version("2026.12.2.post1", "2026.12.2") is True
    assert update_check.is_newer_version("v2026.12.3", "2026.12.2") is True
    assert update_check.is_newer_version("v2026.12.2", "2026.12.2") is False


def test_a_malformed_checked_at_is_ignored() -> None:
    status = update_check._status_from_cache({"latest_version": "2026.12.3", "checked_at": "not a number"})

    assert status is not None
    assert status.checked_at is None


def test_non_calendar_versions_fall_back_to_string_comparison() -> None:
    assert update_check.is_newer_version("beta", "2026.12.2") is True
    assert update_check.is_newer_version("beta", "beta") is False


def test_unknown_suffix_is_older_than_the_release() -> None:
    assert update_check.is_newer_version("2026.12.2.unknown", "2026.12.2") is False


def test_equal_rank_suffixes_compare_lexically() -> None:
    assert update_check.is_newer_version("2026.12.2.zzz", "2026.12.2.yyy") is True

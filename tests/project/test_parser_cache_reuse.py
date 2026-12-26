# pyright: reportPrivateUsage=false, reportUnknownArgumentType=false
"""Parser cache reuse across restarts, roots, modes, and degraded caches."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import cast

import pytest

from sattlint import cache as cache_module
from sattlint.application import project as project_application
from sattlint.config.types import ConfigDict
from sattlint.core.instrumentation import instrumentation_session
from sattlint.models.measurements import CounterSnapshot
from sattlint.parser_api import ParserCacheStatus
from sattlint.project import cache_diagnostics as cache_diagnostics_module
from tests.helpers.equivalence_harness import config_for_project, write_equivalence_project

_REAL_GET_CACHE_DIR = cache_module.get_cache_dir
_UNTRUSTED_REASON = "unavailable" if os.name == "nt" else "privacy"

_COUNTER_NAMES = (
    "ast_cache_hits",
    "ast_cache_misses",
    "ast_cache_saves",
    "parser_lookup_hits",
    "parser_lookup_misses",
    "report_probes",
    "files_hashed",
    "entries_stated",
    "parser_cache_enabled",
    "parser_cache_disabled_reason",
)

_CHILD_SCRIPT = r"""
import json
import sys
from pathlib import Path

from sattlint.application import project as project_application
from sattlint.application.checks import collect_run_checks_result
from sattlint.cli._project import effective_project_config, resolve_project_file
from sattlint.core.instrumentation import instrumentation_session

NAMES = (
    "ast_cache_hits",
    "ast_cache_misses",
    "ast_cache_saves",
    "parser_lookup_hits",
    "parser_lookup_misses",
    "report_probes",
    "files_hashed",
    "entries_stated",
    "parser_cache_enabled",
    "parser_cache_disabled_reason",
)

def status_dict(status):
    return {
        "enabled": status.enabled,
        "disabled_reason": None if status.disabled_reason is None else status.disabled_reason.value,
        "identity_digest": status.identity_digest,
        "entry_count": status.entry_count,
        "identity_matches": status.identity_matches,
        "cache_version": status.cache_version,
    }

def counters(inst):
    snapshot = inst.snapshot().counters
    return {name: getattr(snapshot, name) for name in NAMES}

def analyze(cfg):
    with instrumentation_session() as inst:
        result = collect_run_checks_result(
            cfg,
            ["datatype-fields"],
            use_cache=True,
            persist_run=False,
            self_check_fn=lambda _cfg: True,
            report_detail="none",
        )
    return counters(inst), [{"target": entry.target_name, "from_cache": entry.from_cache} for entry in result.completeness]

project = Path(sys.argv[1])
mode = sys.argv[2]
cfg = effective_project_config(resolve_project_file(str(project.resolve())), quiet=True)

if mode == "cold":
    warm, completeness = analyze(cfg)
    print(json.dumps({
        "status": status_dict(project_application.parser_cache_status(cfg)),
        "counters": warm,
        "completeness": completeness,
    }))
else:
    diagnostics = project_application.startup_cache_diagnostics(cfg)
    warm, completeness = analyze(cfg)
    refresh_lines = []
    with instrumentation_session() as inst:
        ok = project_application.refresh_ast_cache(cfg, emit_output_fn=refresh_lines.append)
    refresh = counters(inst)
    print(json.dumps({
        "status": status_dict(diagnostics.parser_cache),
        "diagnostics_line": diagnostics.format_line(),
        "refresh_ast_ran": diagnostics.refresh_ast_ran,
        "diagnostics_counters": {name: getattr(diagnostics.counters, name) for name in NAMES},
        "warm": warm,
        "completeness": completeness,
        "refresh_ok": ok,
        "refresh": refresh,
        "refresh_status": status_dict(project_application.parser_cache_status(cfg)),
        "refresh_lines": refresh_lines,
    }))
"""


def _child_env(tmp_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    home.mkdir()
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["XDG_CACHE_HOME"] = str(xdg)
    env["XDG_CONFIG_HOME"] = str(tmp_path / "config")
    env["APPDATA"] = str(tmp_path / "appdata")
    source_root = Path(__file__).resolve().parents[2] / "src"
    env["PYTHONPATH"] = str(source_root)
    return env


def _run_child(project_file: Path, mode: str, *, env: dict[str, str], cwd: Path) -> dict[str, object]:
    command = [sys.executable, "-c", _CHILD_SCRIPT, str(project_file), mode]
    if os.name == "posix":
        completed = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            env=env,
            cwd=cwd,
            timeout=60,
            umask=0o002,
        )
    else:
        completed = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            env=env,
            cwd=cwd,
            timeout=60,
        )
    payload = json.loads(completed.stdout)
    assert isinstance(payload, dict)
    return cast(dict[str, object], payload)


def _mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return cast(dict[str, object], value)


def _load_counters(cfg: ConfigDict, target: str, cache_dir: Path | None) -> CounterSnapshot:
    with instrumentation_session() as instrumentation:
        project_application.load_project(
            cfg,
            target,
            require_analyzed_targets_fn=lambda _cfg: list(cfg["analyzed_programs_and_libraries"]),
            cache_key_for_target_fn=lambda _cfg, _target: "project-key",
            target_load_error_factory=None,
            get_cache_dir_fn=lambda: cache_dir,
        )
    return instrumentation.snapshot().counters


def _status(cfg: ConfigDict, cache_dir: Path) -> ParserCacheStatus:
    return project_application.parser_cache_status(cfg, get_cache_dir_fn=lambda: cache_dir)


def _snapshot_tree(root: Path) -> tuple[object, ...]:
    entries: list[tuple[str, str, int, int, bytes]] = []
    if not root.exists():
        return ()
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        kind = "link" if stat.S_ISLNK(info.st_mode) else "dir" if stat.S_ISDIR(info.st_mode) else "file"
        payload = path.read_bytes() if kind == "file" else b""
        entries.append((str(path.relative_to(root)), kind, info.st_mode, info.st_mtime_ns, payload))
    root_info = root.lstat()
    return (str(root), root_info.st_mode, root_info.st_mtime_ns, tuple(entries))


def _forbid_cache_mutations(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("cache diagnostics must stay read-only")

    for name in ("mkdir", "touch", "unlink", "chmod"):
        monkeypatch.setattr(Path, name, forbidden)
    for name in ("mkdir", "utime", "unlink", "replace", "chmod"):
        monkeypatch.setattr(os, name, forbidden)


def test_two_process_open_reuses_parser_cache_and_skips_warm_report_load(tmp_path: Path) -> None:
    synthetic = write_equivalence_project(tmp_path / "project")
    cfg = config_for_project(synthetic)
    unique_sources = {path.resolve() for path in synthetic.root.rglob("*.s")}
    env = _child_env(tmp_path)

    cold = _run_child(synthetic.project_file, "cold", env=env, cwd=synthetic.root)
    cold_status = _mapping(cold["status"])
    cold_counters = _mapping(cold["counters"])
    assert cold_status["enabled"] is True
    assert cold_status["disabled_reason"] is None
    assert cold_status["identity_matches"] is True
    assert cold_status["entry_count"] == len(unique_sources)
    identity = cast(str, cold_status["identity_digest"])
    assert len(identity) == 64
    assert cold_counters["ast_cache_misses"] == len(unique_sources)
    assert cold_counters["ast_cache_saves"] == len(unique_sources)

    warm = _run_child(synthetic.project_file, "warm", env=env, cwd=synthetic.root)
    status = _mapping(warm["status"])
    assert status == cold_status
    assert warm["refresh_ast_ran"] is False
    diagnostics_counters = _mapping(warm["diagnostics_counters"])
    assert all(diagnostics_counters[name] == 0 for name in ("ast_cache_hits", "ast_cache_misses", "ast_cache_saves"))
    assert diagnostics_counters["report_probes"] == 0
    assert "identity=" + identity in str(warm["diagnostics_line"])
    assert "refresh_ast_ran=false" in str(warm["diagnostics_line"])
    assert "identity_matches=true" in str(warm["diagnostics_line"])

    warm_counters = _mapping(warm["warm"])
    assert warm_counters["parser_cache_enabled"] is None
    assert warm_counters["ast_cache_hits"] == 0
    assert warm_counters["ast_cache_misses"] == 0
    assert warm_counters["ast_cache_saves"] == 0
    assert cast(int, warm_counters["report_probes"]) > 0
    completeness = cast(list[dict[str, object]], warm["completeness"])
    assert completeness and all(entry["from_cache"] is True for entry in completeness)

    refresh = _mapping(warm["refresh"])
    assert warm["refresh_ok"] is True
    assert refresh["ast_cache_misses"] == 0
    assert refresh["ast_cache_saves"] == 0
    assert refresh["ast_cache_hits"] == 2 * len(unique_sources)
    assert refresh["parser_cache_enabled"] is True
    assert _mapping(warm["refresh_status"]) == cold_status
    refresh_lines = cast(list[object], warm["refresh_lines"])
    assert "ast_saves=0" in str(refresh_lines[-1])
    assert cfg["analyzed_programs_and_libraries"] == ["MainUnit", "LibraryUnit"]


def test_source_edit_invalidates_exactly_the_changed_file(tmp_path: Path) -> None:
    synthetic = write_equivalence_project(tmp_path / "project")
    cfg = config_for_project(synthetic)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    first = _load_counters(cfg, synthetic.program_target, cache_dir)
    assert first.ast_cache_misses == 5
    assert first.ast_cache_saves == 5
    before_entries = _status(cfg, cache_dir)
    assert before_entries.enabled is True
    assert before_entries.entry_count == 5

    source = synthetic.program_dir / "MainUnit.s"
    original = source.read_text(encoding="utf-8")
    changed = original.replace("DataOut = 9;", "DataOut = 7;")
    assert changed != original
    source.write_text(changed, encoding="utf-8", newline="\n")
    updated = _load_counters(cfg, synthetic.program_target, cache_dir)

    assert updated.ast_cache_hits == 4
    assert updated.ast_cache_misses == 1
    assert updated.ast_cache_saves == 1
    after_entries = _status(cfg, cache_dir)
    assert after_entries.entry_count == 5
    assert after_entries.identity_digest == before_entries.identity_digest

    graph_sources = project_application.load_project(
        cfg,
        synthetic.program_target,
        require_analyzed_targets_fn=lambda _cfg: list(cfg["analyzed_programs_and_libraries"]),
        cache_key_for_target_fn=lambda _cfg, _target: "project-key",
        target_load_error_factory=None,
        get_cache_dir_fn=lambda: cache_dir,
    )[1].project.source_snapshots
    changed_snapshot = graph_sources[source]
    assert changed_snapshot.sha256 == hashlib.sha256(changed.encode("utf-8")).hexdigest()


def test_symlink_relative_case_and_mode_spellings_share_one_cache_identity(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name == "nt":
        pytest.skip("symlinked root aliases need POSIX symlink semantics")
    synthetic = write_equivalence_project(tmp_path / "project")
    cfg = config_for_project(synthetic)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    first = _load_counters(cfg, synthetic.program_target, cache_dir)
    assert first.ast_cache_misses == 5
    identity = _status(cfg, cache_dir).identity_digest
    assert identity is not None

    symlink_programs = synthetic.root / "AliasPrograms"
    symlink_libs = synthetic.root / "AliasLibs"
    case_programs = synthetic.root / "aliasprograms"
    case_libs = synthetic.root / "aliaslibs"
    symlink_programs.symlink_to(synthetic.program_dir, target_is_directory=True)
    symlink_libs.symlink_to(synthetic.library_dir, target_is_directory=True)
    case_programs.symlink_to(synthetic.program_dir, target_is_directory=True)
    case_libs.symlink_to(synthetic.library_dir, target_is_directory=True)

    spellings: list[tuple[ConfigDict, str]] = []
    symlink_cfg = deepcopy(cfg)
    symlink_cfg["program_dir"] = str(symlink_programs)
    symlink_cfg["ABB_lib_dir"] = str(symlink_libs)
    spellings.append((symlink_cfg, "symlink"))

    case_cfg = deepcopy(cfg)
    case_cfg["program_dir"] = str(case_programs)
    case_cfg["ABB_lib_dir"] = str(case_libs)
    spellings.append((case_cfg, "case-variant"))

    relative_cfg = deepcopy(cfg)
    monkeypatch.chdir(synthetic.root)
    relative_cfg["program_dir"] = "programs"
    relative_cfg["ABB_lib_dir"] = "libs"
    spellings.append((relative_cfg, "relative"))

    for spelling_cfg, label in spellings:
        counters = _load_counters(spelling_cfg, synthetic.program_target, cache_dir)
        assert counters.ast_cache_misses == 0, label
        assert counters.ast_cache_saves == 0, label
        assert counters.ast_cache_hits == 5, label
        assert _status(spelling_cfg, cache_dir).identity_digest == identity, label

    official_cfg = deepcopy(cfg)
    official_cfg["mode"] = "official"
    official = _load_counters(official_cfg, synthetic.program_target, cache_dir)
    assert official.ast_cache_misses == 5
    assert official.ast_cache_saves == 5
    official_status = _status(official_cfg, cache_dir)
    assert official_status.identity_digest == identity
    assert official_status.entry_count == 10

    draft_again = _load_counters(cfg, synthetic.program_target, cache_dir)
    assert draft_again.ast_cache_hits == 5
    assert draft_again.ast_cache_misses == 0
    assert draft_again.ast_cache_saves == 0
    official_again = _load_counters(official_cfg, synthetic.program_target, cache_dir)
    assert official_again.ast_cache_hits == 5
    assert official_again.ast_cache_misses == 0
    assert official_again.ast_cache_saves == 0
    assert _status(cfg, cache_dir).identity_digest == identity


@pytest.mark.skipif(os.name == "nt", reason="chmod cannot create a privacy failure on Windows DACL")
def test_cache_privacy_failure_degrades_without_writing_entries(tmp_path: Path) -> None:
    synthetic = write_equivalence_project(tmp_path / "project")
    cfg = config_for_project(synthetic)
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    cache_dir.chmod(0o755)

    status = _status(cfg, cache_dir)
    assert status.enabled is False
    assert status.disabled_reason is not None
    assert status.disabled_reason.value == _UNTRUSTED_REASON
    assert status.identity_digest is not None
    assert len(status.identity_digest) == 64
    assert status.entry_count == 0
    assert status.cache_dir is None
    assert status.identity_matches is False
    counters = _load_counters(cfg, synthetic.program_target, cache_dir)
    assert counters.parser_cache_enabled is False
    assert counters.parser_cache_disabled_reason == _UNTRUSTED_REASON
    assert counters.ast_cache_misses == 0
    assert counters.ast_cache_saves == 0
    assert list(cache_dir.iterdir()) == []


def test_parser_cache_diagnostics_delegate_to_readonly_parser_status(  # noqa: PLR0915
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    synthetic = write_equivalence_project(tmp_path / "project")
    cfg = config_for_project(synthetic)
    calls: list[Path | None] = []
    real_status = cache_diagnostics_module._parser_cache_status

    def spy(cache_dir: Path | None) -> ParserCacheStatus:
        calls.append(cache_dir)
        return real_status(cache_dir)

    monkeypatch.setattr(cache_diagnostics_module, "_parser_cache_status", spy)

    missing = tmp_path / "missing-cache"
    missing_status = project_application.parser_cache_status(cfg, get_cache_dir_fn=lambda: missing)
    assert calls[-1] == missing
    assert missing_status.enabled is False
    assert missing_status.disabled_reason is not None
    assert missing_status.disabled_reason.value == "unavailable"
    assert missing_status.identity_digest is not None
    assert len(missing_status.identity_digest) == 64
    assert missing_status.entry_count == 0
    assert missing_status.cache_root == missing.resolve()
    assert missing_status.cache_dir is None
    assert missing_status.identity_matches is False
    assert not missing.exists()

    none_status = project_application.parser_cache_status(cfg, get_cache_dir_fn=lambda: None)
    assert calls[-1] is None
    assert none_status.enabled is False
    assert none_status.disabled_reason is not None
    assert none_status.disabled_reason.value == "not-configured"
    assert none_status.cache_root is None
    assert none_status.cache_dir is None

    cache_dir = tmp_path / "cache"
    cache_dir.mkdir(mode=0o700)
    loaded = _load_counters(cfg, synthetic.program_target, cache_dir)
    assert loaded.ast_cache_saves == 5
    before = _snapshot_tree(cache_dir)
    untrusted = tmp_path / "untrusted"
    untrusted.mkdir(mode=0o700)
    untrusted.chmod(0o755)
    untrusted_before = _snapshot_tree(untrusted)
    link_paths: tuple[Path, ...] = ()
    if os.name != "nt":
        link = tmp_path / "cache-link"
        link.symlink_to(cache_dir, target_is_directory=True)
        link_paths = (link,)

    default_missing = tmp_path / "default-missing-cache"
    with monkeypatch.context() as scoped:
        _forbid_cache_mutations(scoped)
        scoped.setattr(cache_module, "cache_dir_location", lambda: default_missing)
        scoped.setattr(
            cache_module,
            "get_cache_dir",
            lambda: (_ for _ in ()).throw(AssertionError("default diagnostics must not create cache dir")),
        )
        scoped.setattr(
            cache_module,
            "get_cache_dir_or_none",
            lambda: (_ for _ in ()).throw(AssertionError("default diagnostics must not create cache dir")),
        )
        default_status = project_application.parser_cache_status(cfg)
        assert default_status.enabled is False
        assert default_status.cache_root == default_missing.resolve()
        assert not default_missing.exists()
        default_line = cache_diagnostics_module.startup_cache_diagnostics(cfg).format_line()
        assert "enabled=false" in default_line
        assert "identity_matches=false" in default_line

        enabled = project_application.parser_cache_status(cfg, get_cache_dir_fn=lambda: cache_dir)
        assert enabled.enabled is True
        assert enabled.disabled_reason is None
        assert enabled.identity_digest is not None
        assert len(enabled.identity_digest) == 64
        assert enabled.entry_count == 5
        assert enabled.cache_root == cache_dir.resolve()
        assert enabled.cache_dir is not None
        assert enabled.cache_dir.parent == cache_dir.resolve()
        assert enabled.identity_matches is True
        assert enabled.cache_version > 0
        assert _snapshot_tree(cache_dir) == before

        privacy = project_application.parser_cache_status(cfg, get_cache_dir_fn=lambda: untrusted)
        assert privacy.enabled is False
        assert privacy.disabled_reason is not None
        assert privacy.disabled_reason.value == _UNTRUSTED_REASON
        assert privacy.entry_count == 0
        assert privacy.cache_root == untrusted.resolve()
        assert privacy.cache_dir is None
        assert privacy.identity_matches is False
        assert _snapshot_tree(untrusted) == untrusted_before
        assert list(untrusted.iterdir()) == []

        scoped.setattr(cache_module, "cache_dir_location", lambda: untrusted)
        default_privacy = project_application.parser_cache_status(cfg)
        assert default_privacy.enabled is False
        assert default_privacy.disabled_reason is not None
        assert default_privacy.disabled_reason.value == _UNTRUSTED_REASON
        assert _snapshot_tree(untrusted) == untrusted_before

        for link in link_paths:
            linked = project_application.parser_cache_status(cfg, get_cache_dir_fn=lambda link=link: link)
            assert linked == enabled
            assert link.is_symlink()
            assert _snapshot_tree(cache_dir) == before

        disabled_line = cache_diagnostics_module.startup_cache_diagnostics(
            cfg,
            counters=CounterSnapshot(ast_cache_saves=2),
            get_cache_dir_fn=lambda: untrusted,
        ).format_line()
        assert "enabled=false" in disabled_line
        assert f"disabled_reason={_UNTRUSTED_REASON}" in disabled_line
        assert "ast_saves=2" in disabled_line
        assert "refresh_ast_ran=false" in disabled_line
        assert "identity_matches=false" in disabled_line

    foreign = ParserCacheStatus(
        enabled=True,
        disabled_reason=None,
        identity_digest="f" * 64,
        entry_count=2,
        cache_root=enabled.cache_root,
        cache_dir=enabled.cache_dir,
        identity_matches=False,
        cache_version=enabled.cache_version,
    )
    foreign_line = cache_diagnostics_module.StartupCacheDiagnostics(
        parser_cache=foreign,
        refresh_ast_ran=True,
        counters=CounterSnapshot(ast_cache_misses=1, ast_cache_saves=1),
    ).format_line()
    assert "identity_matches=false" in foreign_line
    assert "entries=2" in foreign_line
    assert "refresh_ast_ran=true" in foreign_line
    assert "ast_saves=1" in foreign_line
    assert _snapshot_tree(cache_dir) == before

    wrapped = project_application.startup_cache_diagnostics(cfg, get_cache_dir_fn=lambda: None)
    assert "enabled=false" in wrapped.format_line()
    assert "refresh_ast_ran=false" in wrapped.format_line()


def test_get_cache_dir_creates_missing_ancestors_privately_under_group_umask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.name != "posix":
        pytest.skip("umask and mode bits are POSIX-specific")
    cache_dir = tmp_path / "fresh-base" / "nested" / "sattlint"
    monkeypatch.setattr(cache_module, "cache_dir_location", lambda: cache_dir)
    monkeypatch.setattr(cache_module, "get_cache_dir", _REAL_GET_CACHE_DIR)
    previous_umask = os.umask(0o002)
    try:
        resolved = cache_module.get_cache_dir()
    finally:
        os.umask(previous_umask)
    assert resolved == cache_dir
    for path in (tmp_path / "fresh-base", tmp_path / "fresh-base" / "nested", cache_dir):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700

    with monkeypatch.context() as scoped:

        def _missing_lstat(_self: Path) -> os.stat_result:
            raise FileNotFoundError("missing")

        scoped.setattr(Path, "lstat", _missing_lstat)
        cache_module._create_missing_directories(Path("/"))

    with monkeypatch.context() as scoped:

        def _denied_lstat(_self: Path) -> os.stat_result:
            raise PermissionError("denied")

        scoped.setattr(Path, "lstat", _denied_lstat)
        target = tmp_path / "never-created"
        cache_module._create_missing_directories(target)
        assert not target.exists()

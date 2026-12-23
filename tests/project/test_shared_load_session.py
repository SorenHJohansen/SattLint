# pyright: reportPrivateUsage=false
"""Shared parser session, source-proof manifests, and reverse discovery cache."""

from __future__ import annotations

import os
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import NoReturn, cast

import pytest

from sattlint import cache as cache_module
from sattlint import console as console_module
from sattlint.application import checks as checks_application
from sattlint.application import checks_execution
from sattlint.application import project as project_application
from sattlint.config import DEFAULT_CONFIG
from sattlint.config.types import ConfigDict, ConfigMode
from sattlint.core import profiling as profiling_module
from sattlint.models.project_graph import ProjectGraph
from sattlint.parser_api import (
    BasePicture,
    FileMetadata,
    InventoryFile,
    LoadMode,
    ProjectLoadSession,
    ProjectLookup,
    SourceSnapshot,
    UnitIdentity,
    source_snapshot,
)
from sattlint.project import loading as loading_module
from sattlint.project import loading_support as loading_support_module
from sattlint.project import parser_adapter as parser_adapter_module
from sattlint.project import targets as targets_module
from sattlint.project.cache import ManifestSnapshotCache, run_with_analysis_report_cache
from sattlint.project.loader_config import build_parser_binding
from sattlint.project.loading_support import ReverseDiscoveryCache
from sattlint.runs import RunModuleRecord
from sattlint.utils.casefolding import unit_key

_SOURCE = """\
"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Acc: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);
"""


def _write_program(root: Path, name: str, *, deps: Sequence[str] = ()) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{name}.s"
    path.write_text(_SOURCE.format(name=name), encoding="utf-8", newline="\n")
    if deps:
        (root / f"{name}.l").write_text("\n".join(deps) + "\n", encoding="utf-8", newline="\n")
    return path


def _config(root: Path, targets: Sequence[str]) -> ConfigDict:
    programs = root / "programs"
    libs = root / "libs"
    programs.mkdir(parents=True, exist_ok=True)
    libs.mkdir(exist_ok=True)
    cfg = ConfigDict(**deepcopy(DEFAULT_CONFIG))
    cfg["program_dir"] = str(programs)
    cfg["ABB_lib_dir"] = str(libs)
    cfg["icf_dir"] = ""
    cfg["other_lib_dirs"] = []
    cfg["mode"] = "draft"
    cfg["debug"] = False
    cfg["analyzed_programs_and_libraries"] = list(targets)
    return cfg


def _load(
    cfg: ConfigDict,
    target_name: str,
    *,
    cache_dir: Path | None = None,
) -> tuple[BasePicture, ProjectGraph]:
    return project_application.load_project(
        cfg,
        target_name,
        require_analyzed_targets_fn=lambda _cfg: list(cfg["analyzed_programs_and_libraries"]),
        cache_key_for_target_fn=lambda _cfg, _target: "project-key",
        target_load_error_factory=None,
        get_cache_dir_fn=lambda: cache_dir,
    )


def test_direct_load_uses_a_fresh_input_size_snapshot_after_an_edit(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["Small"])
    source = _write_program(tmp_path / "programs", "Small")
    cfg["analysis"]["source_byte_limit"] = 1024
    _load(cfg, "Small")

    source.write_bytes(b"x" * 4096)

    with pytest.raises(ValueError, match="source_byte_limit"):
        _load(cfg, "Small")


def test_partial_and_empty_roots_contribute_only_the_files_they_hold(tmp_path: Path) -> None:
    programs = tmp_path / "programs"
    source = _write_program(programs, "Small")
    missing = tmp_path / "missing"
    cfg = _config(tmp_path, ["Small"])
    cfg["program_dir"] = str(missing)
    cfg["ABB_lib_dir"] = ""
    cfg["other_lib_dirs"] = [str(programs)]

    snapshot = loading_module._source_size_snapshot(cfg)
    assert snapshot.file_count == 1
    assert snapshot.total_bytes == source.stat().st_size

    empty_cfg = ConfigDict(**DEFAULT_CONFIG)
    empty_cfg["program_dir"] = ""
    empty_cfg["ABB_lib_dir"] = ""
    empty_cfg["other_lib_dirs"] = []
    empty = loading_module._source_size_snapshot(empty_cfg)
    assert empty.file_count == 0
    assert empty.total_bytes == 0
    assert loading_module._configured_source_roots(empty_cfg) == ()


def test_one_shared_parser_session_serves_a_load_and_disabled_sinks_get_no_formatting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    cfg["analysis"]["source_byte_limit"] = 1024

    sessions: list[object] = []
    real_new_session = loading_module._new_project_session

    def counting_session(*args: object, **kwargs: object) -> object:
        session = real_new_session(*args, **kwargs)  # type: ignore[arg-type]
        sessions.append(session)
        return session

    bindings: list[dict[str, object]] = []
    real_build = loading_module.build_parser_binding

    def recording_binding(
        raw_cfg: ConfigDict,
        *,
        status_update_fn: Callable[[str], None] | None = None,
        stage_timing_sink: Callable[[str, str, float], None] | None = None,
        graphics_timing_sink: Callable[[str, str, float], None] | None = None,
        parser_cache_dir: Path | None = None,
    ) -> object:
        bindings.append(
            {
                "status_update_fn": status_update_fn,
                "stage_timing_sink": stage_timing_sink,
                "graphics_timing_sink": graphics_timing_sink,
                "parser_cache_dir": parser_cache_dir,
            }
        )
        return real_build(
            raw_cfg,
            status_update_fn=status_update_fn,
            stage_timing_sink=stage_timing_sink,
            graphics_timing_sink=graphics_timing_sink,
            parser_cache_dir=parser_cache_dir,
        )

    monkeypatch.setattr(loading_module, "_new_project_session", counting_session)
    monkeypatch.setattr(loading_module, "build_parser_binding", recording_binding)

    _root_bp, graph = _load(cfg, "TargetA", cache_dir=None)

    assert len(sessions) == 1
    assert len(bindings) == 1
    assert bindings[0]["status_update_fn"] is None
    assert bindings[0]["stage_timing_sink"] is None
    assert bindings[0]["graphics_timing_sink"] is None
    assert graph.cache_provenance.analysis_manifest_snapshot is not None


def test_manifest_uses_parser_source_proofs_and_plan_companions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    programs = tmp_path / "programs"
    target = _write_program(programs, "TargetA", deps=("Dependency",))
    dependency = _write_program(programs, "Dependency")
    deps_path = target.with_suffix(".l")
    distribution_path = target.with_suffix(".p")
    distribution_path.write_text("", encoding="utf-8")
    icf_dir = tmp_path / "icf"
    icf_dir.mkdir()
    icf_file = icf_dir / "config.icf"
    icf_file.write_text("x", encoding="utf-8")
    cfg["icf_dir"] = str(icf_dir)

    hashed: list[Path] = []
    real_digest = cache_module._source_digest

    def recording_digest(path: Path) -> str | None:
        hashed.append(path)
        return real_digest(path)

    monkeypatch.setattr(cache_module, "_source_digest", recording_digest)

    _root_bp, graph = _load(cfg, "TargetA", cache_dir=None)

    manifest_files = graph.cache_provenance.analysis_manifest_files
    assert {target, dependency, deps_path, distribution_path, icf_file, icf_dir} <= manifest_files
    assert programs in manifest_files
    assert target not in hashed
    assert dependency not in hashed
    assert deps_path not in hashed
    assert distribution_path in hashed

    snapshot = graph.cache_provenance.analysis_manifest_snapshot
    assert snapshot is not None
    assert cache_module.manifest_snapshot_still_current(snapshot)
    assert cache_module._validate_manifest(snapshot.manifest)
    assert cache_module.manifest_digest(snapshot.manifest) == cache_module.manifest_digest(snapshot.manifest)


def test_reverse_consumer_discovery_reuses_metadata_validated_cache(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["Selected"])
    programs = tmp_path / "programs"
    _write_program(programs, "Selected")
    _write_program(programs, "Consumer", deps=("Selected",))
    sidecar = programs / "Consumer.l"
    binding = build_parser_binding(cfg, parser_cache_dir=None)
    session = loading_module._new_project_session(binding.roots, binding.parser_mode())
    cache: ReverseDiscoveryCache = {}
    try:
        first = loading_support_module.discover_reverse_library_consumers(
            cfg,
            selected_target="Selected",
            session=session,
            require_analyzed_targets_fn=lambda _cfg: ["Selected"],
            cache=cache,
        )
        misses_after_first = session.sidecar_cache.misses
        second = loading_support_module.discover_reverse_library_consumers(
            cfg,
            selected_target="Selected",
            session=session,
            require_analyzed_targets_fn=lambda _cfg: ["Selected"],
            cache=cache,
        )
        assert second is first
        assert session.sidecar_cache.misses == misses_after_first
        assert [name for name, _directory in first.load_targets] == ["Consumer"]

        sidecar.write_text("Other\n", encoding="utf-8")
        third = loading_support_module.discover_reverse_library_consumers(
            cfg,
            selected_target="Selected",
            session=session,
            require_analyzed_targets_fn=lambda _cfg: ["Selected"],
            cache=cache,
        )
        assert third is not first
        assert session.sidecar_cache.misses > misses_after_first
        assert [name for name, _directory in third.load_targets] == []
    finally:
        session.close()


def test_reverse_discovery_cache_hashes_when_metadata_proof_is_unsound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["Selected"])
    programs = tmp_path / "programs"
    _write_program(programs, "Selected")
    _write_program(programs, "Consumer", deps=("Selected",))
    sidecar = programs / "Consumer.l"
    original = sidecar.stat()
    monkeypatch.setattr(loading_support_module, "_METADATA_PROOF_IS_SOUND", False)
    binding = build_parser_binding(cfg, parser_cache_dir=None)
    session = loading_module._new_project_session(binding.roots, binding.parser_mode())
    cache: ReverseDiscoveryCache = {}
    try:
        first = loading_support_module.discover_reverse_library_consumers(
            cfg,
            selected_target="Selected",
            session=session,
            require_analyzed_targets_fn=lambda _cfg: ["Selected"],
            cache=cache,
        )
        # Same byte length, restored modification instant: with metadata proof
        # unsound only content hashing can tell the sidecar moved.
        replacement = "OtherXYZ\n"
        assert len(replacement.encode("utf-8")) == len(sidecar.read_bytes())
        sidecar.write_text(replacement, encoding="utf-8")
        os.utime(sidecar, ns=(original.st_atime_ns, original.st_mtime_ns))
        current_metadata = FileMetadata.from_stat(sidecar.stat())
        snapshot = first.workspace_sidecar_snapshots[0]
        evidence = loading_support_module._SidecarEvidence(
            path=sidecar,
            metadata=current_metadata,
            snapshot=snapshot,
        )
        assert loading_support_module._evidence_is_current(evidence) is False
        second = loading_support_module.discover_reverse_library_consumers(
            cfg,
            selected_target="Selected",
            session=session,
            require_analyzed_targets_fn=lambda _cfg: ["Selected"],
            cache=cache,
        )
        assert second is not first
    finally:
        session.close()


def test_duplicate_source_inventory_entries_are_counted_once(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["Small"])
    source = _write_program(tmp_path / "programs", "Small")
    status = source.stat()
    inventory_file = InventoryFile(
        root=source.parent,
        path=source,
        name=source.name,
        extension=source.suffix,
        artifact_kind=None,
        family=None,
        unit_identity=UnitIdentity(key=unit_key("Small"), spelling="Small"),
        unit_name_valid=True,
        metadata=FileMetadata(
            size=status.st_size,
            mtime_ns=status.st_mtime_ns,
            ctime_ns=status.st_ctime_ns,
            mode=status.st_mode,
            device=status.st_dev,
            inode=status.st_ino,
        ),
    )

    snapshot = loading_module._source_size_snapshot_from_inventory(cfg, files=(inventory_file, inventory_file))

    assert snapshot.file_count == 1
    assert snapshot.total_bytes == status.st_size


@pytest.mark.parametrize("error_type", [OSError, RuntimeError])
def test_unresolvable_cache_and_manifest_paths_keep_their_spelled_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[OSError] | type[RuntimeError],
) -> None:
    cache_dir = tmp_path / "cache"
    manifest_path = tmp_path / "manifest.s"
    real_resolve = Path.resolve

    def unresolvable(path: Path, strict: bool = False) -> Path:
        if path in (cache_dir, manifest_path, tmp_path / "loop"):
            raise error_type("cannot resolve")
        return real_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", unresolvable)

    assert loading_module._cache_dir_key(cache_dir) == str(cache_dir)
    assert loading_module._canonical_manifest_path(manifest_path) == str(manifest_path)
    assert loading_module.is_within_directory(tmp_path / "loop", tmp_path) is False


def test_active_session_helpers_ignore_unrelated_bindings_and_cache_dirs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    binding = build_parser_binding(cfg)
    cache_a = tmp_path / "cache-a"
    cache_b = tmp_path / "cache-b"
    lookup = ProjectLookup(binding.roots, binding.parser_mode())
    session = loading_module._LoadSession(
        thread_id=loading_module.get_ident(),
        roots=binding.roots,
        mode=binding.parser_mode().value,
        debug=binding.debug_fn is not None,
        lookup=lookup,
        cache_dir=cache_a,
    )
    monkeypatch.setattr(loading_module, "_LOAD_SESSIONS", [session])

    assert loading_module._active_load_session(object(), cache_dir=None) is None
    assert loading_module._active_load_session(binding, cache_dir=cache_a) is session
    assert loading_module._active_load_session(binding, cache_dir=cache_b) is None
    assert loading_module._active_load_session(binding, cache_dir=None) is None

    session_without_cache = loading_module._LoadSession(
        thread_id=loading_module.get_ident(),
        roots=binding.roots,
        mode=binding.parser_mode().value,
        debug=binding.debug_fn is not None,
        lookup=lookup,
        cache_dir=None,
    )
    monkeypatch.setattr(loading_module, "_LOAD_SESSIONS", [session_without_cache])
    assert loading_module._active_load_session(binding, cache_dir=None) is session_without_cache
    assert loading_module._active_load_session(binding, cache_dir=cache_a) is None


def test_active_session_for_an_unloadable_configuration_is_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(loading_module, "_LOAD_SESSIONS", [cast(loading_module._LoadSession, object())])

    assert loading_module.active_parser_session(cast(ConfigDict, {})) is None


def test_nested_binding_scope_reuses_the_active_parser_session(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    binding = build_parser_binding(cfg)

    with loading_module.parser_discovery_session(cfg, targets=("TargetA",)):
        active = loading_module.active_parser_session(cfg)
        assert active is not None
        with loading_module._binding_session_scope(cfg, binding, None) as scoped:
            assert scoped is active


def test_active_session_lookup_fallback_uses_the_session_index(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    binding = build_parser_binding(cfg)
    lookup = object()
    session = loading_module._LoadSession(
        thread_id=loading_module.get_ident(),
        roots=binding.roots,
        mode=binding.parser_mode().value,
        debug=binding.debug_fn is not None,
        lookup=cast(ProjectLookup, lookup),
    )
    monkeypatch.setattr(loading_module, "_LOAD_SESSIONS", [session])

    attached, parser_session = loading_module._attach_active_session(binding)

    assert parser_session is None
    assert attached.new_lookup() is lookup

    def fail_open(*_args: object, **_kwargs: object) -> NoReturn:
        raise OSError("session cannot open")

    monkeypatch.setattr(loading_module, "_open_parser_session", fail_open)
    assert loading_module._new_load_session(cfg, targets=("TargetA",), skip_targets=()) is None


def test_new_load_session_tolerates_a_failing_cache_dir_lookup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    monkeypatch.setattr(loading_module, "_LOAD_SESSIONS", [])

    def fail_cache_dir() -> NoReturn:
        raise OSError("cache dir unavailable")

    session = loading_module._new_load_session(
        cfg,
        targets=("TargetA",),
        skip_targets=(),
        get_cache_dir_fn=fail_cache_dir,
    )

    assert session is not None
    assert session.cache_dir is None
    assert session.parser_session is not None
    session.parser_session.close()


def test_reverse_discovery_requires_a_parser_session(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    binding = build_parser_binding(cfg)

    with pytest.raises(RuntimeError, match="requires a parser load session"):
        loading_module._discover_reverse_consumers(
            cfg,
            binding=binding,
            selected_target="TargetA",
            require_analyzed_targets_fn=lambda _cfg: ["TargetA"],
        )


def test_reverse_library_consumer_inclusion_requires_a_parser_session(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    graph = ProjectGraph()

    with pytest.raises(RuntimeError, match="requires a parser load session"):
        loading_support_module._include_reverse_library_consumers(
            cfg,
            selected_target="TargetA",
            root_bp=cast(BasePicture, object()),
            graph=graph,
            session=None,
            visit_targets_fn=lambda _targets: None,
            require_analyzed_targets_fn=lambda _cfg: [],
        )


def test_sidecar_evidence_for_a_removed_sidecar_is_not_current(tmp_path: Path) -> None:
    sidecar = tmp_path / "Consumer.l"
    sidecar.write_text("Dep\n", encoding="utf-8")
    metadata = FileMetadata.from_stat(sidecar.stat())
    snapshot = source_snapshot(sidecar)
    assert snapshot is not None
    sidecar.unlink()
    evidence = loading_support_module._SidecarEvidence(
        path=sidecar,
        metadata=metadata,
        snapshot=snapshot,
    )

    assert loading_support_module._evidence_is_current(evidence) is False


def test_dependency_sidecar_reads_without_a_session(tmp_path: Path) -> None:
    sidecar = tmp_path / "Consumer.l"
    sidecar.write_text("Dep\n", encoding="utf-8")

    assert loading_module.read_dependency_names(sidecar) == ("Dep",)
    names, snapshot = parser_adapter_module.read_dependency_names_from_session(None, sidecar)
    assert names == ("Dep",)
    assert snapshot is None


def test_status_emission_with_a_disabled_sink_does_nothing(tmp_path: Path) -> None:
    binding = build_parser_binding(_config(tmp_path, ["TargetA"]))

    parser_adapter_module._emit_status(binding, "ignored")

    assert binding.status_update_fn is None


@pytest.mark.parametrize("error_type", [OSError, RuntimeError])
def test_target_root_inventory_falls_back_when_root_resolution_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[OSError] | type[RuntimeError],
) -> None:
    root = tmp_path / "programs"
    extra = tmp_path / "extra"
    root.mkdir()
    extra.mkdir()
    cfg = _config(tmp_path, ["TargetA"])

    def fake_entries(_cfg: ConfigDict) -> tuple[tuple[Path, str], ...]:
        del _cfg
        return ((root, "program"),)

    def fake_collect(_cfg: ConfigDict) -> tuple[tuple[InventoryFile, ...], tuple[Path, ...]]:
        del _cfg
        return ((), (root, extra))

    monkeypatch.setattr(targets_module, "configured_root_entries", fake_entries)
    monkeypatch.setattr(targets_module, "collect_inventory_files", fake_collect)
    real_resolve = Path.resolve

    def unresolvable(path: Path, strict: bool = False) -> Path:
        if path == root:
            raise error_type("cannot resolve root")
        return real_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", unresolvable)

    assert targets_module._root_inventory(cfg) == ((root, "program", ()), (extra, "library", ()))


def test_a_failed_cache_session_upgrade_keeps_the_temporary_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    cache_dir = tmp_path / "cache"
    real_new_session = loading_module._new_project_session
    calls: list[Path | None] = []

    def fake_new_session(
        roots: Sequence[Path],
        mode: LoadMode,
        *,
        cache_dir: Path | None = None,
        lookup: ProjectLookup | None = None,
        debug: Callable[[str], None] | None = None,
    ) -> ProjectLoadSession:
        calls.append(cache_dir)
        if cache_dir is not None:
            raise OSError("cache session cannot open")
        return real_new_session(roots, mode, cache_dir=cache_dir, lookup=lookup, debug=debug)

    monkeypatch.setattr(loading_module, "_new_project_session", fake_new_session)

    root_bp, graph = loading_module.load_project(
        cfg,
        "TargetA",
        require_analyzed_targets_fn=lambda _cfg: ["TargetA"],
        cache_key_for_target_fn=lambda _cfg, _target: "project-key",
        target_load_error_factory=None,
        get_cache_dir_fn=lambda: cache_dir,
    )

    assert root_bp is not None
    assert graph.program_for("TargetA") is not None
    assert calls == [None, cache_dir]


def test_program_batch_drops_report_metadata_when_discovery_plan_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    cache_dir = cache_module.get_cache_dir_or_none()

    with loading_module.parser_discovery_session(
        cfg,
        targets=("TargetA",),
        get_cache_dir_fn=lambda: cache_dir,
    ):
        session = loading_module.active_parser_session(cfg, cache_dir=cache_dir)
        assert session is not None

        def fail_plan(_targets: Sequence[str] | None = None) -> NoReturn:
            raise OSError("plan cannot run")

        monkeypatch.setattr(session, "plan_project", fail_plan)
        asts, graph = loading_module.load_program_asts(cfg, ["TargetA"])

    assert "TargetA" in asts
    assert graph.cache_provenance.analysis_cache_key is None
    assert graph.cache_provenance.analysis_manifest_files == frozenset()
    assert graph.cache_provenance.analysis_manifest_snapshot is None


def test_live_status_load_wraps_the_load_when_the_terminal_supports_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[object] = []
    result = (cast(BasePicture, object()), ProjectGraph())

    @contextmanager
    def fake_status_line() -> Generator[Callable[[str], None]]:
        events.append("enter")
        try:
            yield lambda message: events.append(message)
        finally:
            events.append("exit")

    def fake_load(
        _cfg: ConfigDict,
        target_name: str | None = None,
        **kwargs: object,
    ) -> tuple[BasePicture, ProjectGraph]:
        assert target_name == "TargetA"
        update = cast(Callable[[str], None] | None, kwargs.get("status_update_fn"))
        assert update is not None
        update("working")
        return result

    monkeypatch.setattr(console_module, "live_status_enabled", lambda: True)
    monkeypatch.setattr(console_module, "live_status_line", fake_status_line)
    monkeypatch.setattr(loading_module, "load_project", fake_load)

    loaded = project_application.load_project(cast(ConfigDict, {}), "TargetA")

    assert loaded is result
    assert events == ["enter", "working", "exit"]


def test_nested_sessions_only_reuse_a_matching_cache_scope(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    cache_a = tmp_path / "cache-a"
    cache_b = tmp_path / "cache-b"
    cache_a.mkdir()
    cache_b.mkdir()

    with loading_module.parser_discovery_session(cfg, targets=("TargetA",)):
        outer = loading_module.active_parser_session(cfg)
        assert outer is not None
        with loading_module.parser_discovery_session(
            cfg,
            targets=("TargetA",),
            get_cache_dir_fn=lambda: cache_a,
        ):
            inner_a = loading_module.active_parser_session(cfg, cache_dir=cache_a)
            assert inner_a is not None
            assert inner_a is not outer
            assert loading_module.active_parser_session(cfg) is outer
            with loading_module.parser_discovery_session(
                cfg,
                targets=("TargetA",),
                get_cache_dir_fn=lambda: cache_b,
            ):
                inner_b = loading_module.active_parser_session(cfg, cache_dir=cache_b)
                assert inner_b is not None
                assert inner_b is not inner_a
                assert inner_b is not outer
            with loading_module.parser_discovery_session(
                cfg,
                targets=("TargetA",),
                get_cache_dir_fn=lambda: cache_a,
            ):
                reused = loading_module.active_parser_session(cfg, cache_dir=cache_a)
                assert reused is inner_a
            assert loading_module.active_parser_session(cfg, cache_dir=cache_a) is inner_a
        assert loading_module.active_parser_session(cfg) is outer


def test_temporary_session_closes_when_input_preflight_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    cfg["analysis"]["source_byte_limit"] = 16
    closed: list[ProjectLoadSession] = []
    real_close = ProjectLoadSession.close

    def recording_close(self: ProjectLoadSession) -> None:
        closed.append(self)
        real_close(self)

    monkeypatch.setattr(ProjectLoadSession, "close", recording_close)

    with pytest.raises(ValueError, match="source_byte_limit"):
        loading_module.load_project(
            cfg,
            "TargetA",
            require_analyzed_targets_fn=lambda _cfg: ["TargetA"],
            cache_key_for_target_fn=lambda _cfg, _target: "project-key",
            target_load_error_factory=None,
            get_cache_dir_fn=lambda: pytest.fail("cache dir must not resolve after a failed preflight"),
        )

    assert len(closed) == 1


def test_temporary_session_closes_when_cache_directory_lookup_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    closed: list[ProjectLoadSession] = []
    real_close = ProjectLoadSession.close

    def recording_close(self: ProjectLoadSession) -> None:
        closed.append(self)
        real_close(self)

    def fail_cache_dir() -> NoReturn:
        raise OSError("cache directory unavailable")

    monkeypatch.setattr(ProjectLoadSession, "close", recording_close)

    with pytest.raises(OSError, match="cache directory unavailable"):
        loading_module.load_project(
            cfg,
            "TargetA",
            require_analyzed_targets_fn=lambda _cfg: ["TargetA"],
            cache_key_for_target_fn=lambda _cfg, _target: "project-key",
            target_load_error_factory=None,
            get_cache_dir_fn=fail_cache_dir,
        )

    assert len(closed) == 1


def test_an_unreadable_manifest_input_leaves_no_cache_proof_or_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    target = _write_program(tmp_path / "programs", "TargetA")
    companion = target.with_suffix(".p")
    companion.write_text("old companion", encoding="utf-8")
    real_digest = cache_module._source_digest

    def unreadable_companion(path: Path) -> str | None:
        if path == companion:
            return None
        return real_digest(path)

    monkeypatch.setattr(cache_module, "_source_digest", unreadable_companion)
    _root_bp, graph = _load(cfg, "TargetA", cache_dir=None)

    assert graph.cache_provenance.analysis_cache_key is None
    assert graph.cache_provenance.analysis_manifest_files == frozenset()
    assert graph.cache_provenance.analysis_manifest_snapshot is None

    monkeypatch.setattr(cache_module, "_source_digest", real_digest)
    companion.write_text("new companion contents", encoding="utf-8")
    report_cache = cache_module.AnalysisReportCache(tmp_path / "report-caches")
    cache_key = cache_module.compute_analysis_report_cache_key("project-key", "variables")
    report = run_with_analysis_report_cache(
        graph,
        report_cache=report_cache,
        analyzer_cache_key="variables",
        run_fn=lambda: {"report": "old"},
        compute_analysis_report_cache_key_fn=cache_module.compute_analysis_report_cache_key,
        snapshot_cache=ManifestSnapshotCache(),
    )

    assert report == {"report": "old"}
    record = checks_application._TargetCompletenessRecord(
        suppressed_diagnostics={"UNDEFINED_VARIABLE": 1},
        unavailable_libraries=(),
    )

    def cache_key_for(project_key: str, entry_key: str) -> str:
        return f"{project_key}.{entry_key}"

    def not_library(_cfg: ConfigDict, _bp: BasePicture, _graph: ProjectGraph) -> bool:
        return False

    checks_application._save_completeness_record(
        report_cache,
        report_cache_key=cache_key_for,
        graph=graph,
        record=record,
    )
    execution = checks_execution.TargetExecution(
        cfg=cfg,
        analyzers=(),
        per_target_analyzers=(),
        report_cache=report_cache,
        report_cache_key=cache_key_for,
        profiler=profiling_module.create_profiler(),
        target_is_library_fn=not_library,
        emit_line=lambda _line: None,
    )
    checks_execution._save_target_presentation(
        graph,
        execution=execution,
        module_tree=RunModuleRecord(name="TargetA"),
    )

    assert report_cache.load(cache_key) is None
    assert list(report_cache.cache_dir.iterdir()) == []


def test_sidecar_changed_after_its_snapshot_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    sidecar = tmp_path / "programs" / "Consumer.l"
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_text("Selected\n", encoding="utf-8")
    binding = build_parser_binding(cfg, parser_cache_dir=None)
    session = loading_module._new_project_session(binding.roots, binding.parser_mode())
    real_read = session.sidecar_cache.read_with_snapshot

    def stale_read(deps_path: Path) -> tuple[object, SourceSnapshot]:
        declarations, snapshot = real_read(deps_path)
        return declarations, replace(snapshot, mtime_ns=snapshot.mtime_ns + 1)

    monkeypatch.setattr(session.sidecar_cache, "read_with_snapshot", stale_read)
    try:
        with pytest.raises(OSError, match="changed while it was read"):
            loading_support_module._read_sidecar(session, sidecar)
    finally:
        session.close()


def test_workspace_dependency_roots_fall_back_when_resolution_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    sidecar = first / "Consumer.l"
    sidecar.write_text("Selected\n", encoding="utf-8")
    status = sidecar.stat()
    inventory_file = InventoryFile(
        root=first,
        path=sidecar,
        name=sidecar.name,
        extension=sidecar.suffix,
        artifact_kind=None,
        family=None,
        unit_identity=UnitIdentity(key=unit_key("Consumer"), spelling="Consumer"),
        unit_name_valid=True,
        metadata=FileMetadata(
            size=status.st_size,
            mtime_ns=status.st_mtime_ns,
            ctime_ns=status.st_ctime_ns,
            mode=status.st_mode,
            device=status.st_dev,
            inode=status.st_ino,
        ),
    )

    def fake_collect(
        _cfg: Mapping[str, object],
        *,
        session: object = None,
    ) -> tuple[tuple[InventoryFile, ...], tuple[Path, ...]]:
        del session
        return ((inventory_file,), (first, second))

    monkeypatch.setattr(loading_support_module, "collect_inventory_files", fake_collect)
    real_resolve = Path.resolve

    def unresolvable(path: Path, strict: bool = False) -> Path:
        if path in (first, second):
            raise RuntimeError("symlink loop")
        return real_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", unresolvable)

    assert loading_support_module._workspace_dependency_files(
        _config(tmp_path, ["TargetA"]),
        session=None,
    ) == (("Consumer", sidecar),)


def test_target_candidates_fall_back_when_file_resolution_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    source = _write_program(tmp_path / "programs", "TargetA")
    real_resolve = Path.resolve

    def unresolvable(path: Path, strict: bool = False) -> Path:
        if path == source:
            raise RuntimeError("symlink loop")
        return real_resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", unresolvable)

    candidates = targets_module.scan_project_target_candidates(cfg)

    assert [(candidate.name, candidate.path) for candidate in candidates] == [("TargetA", source)]


def test_single_target_load_drops_report_metadata_when_discovery_plan_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    cache_dir = cache_module.get_cache_dir_or_none()

    with loading_module.parser_discovery_session(
        cfg,
        targets=("TargetA",),
        get_cache_dir_fn=lambda: cache_dir,
    ):
        session = loading_module.active_parser_session(cfg, cache_dir=cache_dir)
        assert session is not None

        def fail_plan(_targets: Sequence[str] | None = None) -> NoReturn:
            raise OSError("plan cannot run")

        monkeypatch.setattr(session, "plan_project", fail_plan)
        root_bp, graph = _load(cfg, "TargetA", cache_dir=cache_dir)

    assert root_bp is not None
    assert graph.cache_provenance.analysis_cache_key is None
    assert graph.cache_provenance.analysis_manifest_files == frozenset()
    assert graph.cache_provenance.analysis_manifest_snapshot is None


def test_disabled_status_sink_formats_and_dispatches_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    dispatched: list[str] = []

    def record_status(_binding: object, message: str) -> None:
        dispatched.append(message)

    monkeypatch.setattr(parser_adapter_module, "_emit_status", record_status)

    _root_bp, graph = _load(cfg, "TargetA", cache_dir=None)

    assert graph.program_for("TargetA") is not None
    assert dispatched == []


def test_requested_cache_dir_lookup_failure_returns_no_directory(tmp_path: Path) -> None:
    def fail_cache_dir() -> NoReturn:
        raise OSError("cache unavailable")

    assert loading_module._requested_cache_dir(fail_cache_dir) is None
    assert loading_module._requested_cache_dir(None) is None


def test_preload_declines_when_the_cache_directory_lookup_fails(tmp_path: Path) -> None:
    cfg = _config(tmp_path, ["TargetA"])

    def fail_cache_dir() -> NoReturn:
        raise OSError("cache unavailable")

    preloaded = loading_module._preload_target_loads(
        cfg,
        target_names=["TargetA"],
        skip_keys=frozenset(),
        require_analyzed_targets_fn=lambda _cfg: ["TargetA"],
        get_cache_dir_fn=fail_cache_dir,
    )

    assert preloaded == {}


def test_load_project_with_a_different_cache_dir_uses_a_fresh_session(
    tmp_path: Path,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    cache_a = tmp_path / "cache-a"
    cache_b = tmp_path / "cache-b"
    cache_a.mkdir()
    cache_b.mkdir()
    looked_up: list[Path] = []

    def cache_b_dir() -> Path:
        looked_up.append(cache_b)
        return cache_b

    with loading_module.parser_discovery_session(
        cfg,
        targets=("TargetA",),
        get_cache_dir_fn=lambda: cache_a,
    ):
        outer = loading_module.active_parser_session(cfg, cache_dir=cache_a)
        assert outer is not None
        root_bp, graph = loading_module.load_project(
            cfg,
            "TargetA",
            require_analyzed_targets_fn=lambda _cfg: ["TargetA"],
            cache_key_for_target_fn=lambda _cfg, _target: "project-key",
            target_load_error_factory=None,
            get_cache_dir_fn=cache_b_dir,
        )
        assert loading_module.active_parser_session(cfg, cache_dir=cache_a) is outer

    assert root_bp is not None
    assert graph.program_for("TargetA") is not None
    assert looked_up == [cache_b]


def test_load_project_with_an_uncoercible_configuration_ignores_active_sessions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _config(tmp_path, ["TargetA"])
    _write_program(tmp_path / "programs", "TargetA")
    cfg["mode"] = cast(ConfigMode, "not-a-mode")
    monkeypatch.setattr(
        loading_module,
        "_LOAD_SESSIONS",
        [cast(loading_module._LoadSession, object())],
    )

    with pytest.raises(ValueError, match="not-a-mode"):
        loading_module.load_project(
            cfg,
            "TargetA",
            require_analyzed_targets_fn=lambda _cfg: ["TargetA"],
            cache_key_for_target_fn=lambda _cfg, _target: "project-key",
            target_load_error_factory=None,
            get_cache_dir_fn=lambda: tmp_path / "cache",
        )


def test_application_live_status_wraps_the_program_ast_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[object] = []
    expected = (cast(BasePicture, object()), ProjectGraph())

    @contextmanager
    def fake_status_line() -> Generator[Callable[[str], None]]:
        events.append("enter")
        try:
            yield lambda message: events.append(message)
        finally:
            events.append("exit")

    def fake_load(
        _cfg: ConfigDict,
        program_name: str,
        *,
        status_update_fn: Callable[[str], None] | None = None,
    ) -> tuple[BasePicture, ProjectGraph]:
        assert program_name == "TargetA"
        assert status_update_fn is not None
        status_update_fn("working")
        return expected

    monkeypatch.setattr(console_module, "live_status_enabled", lambda: True)
    monkeypatch.setattr(console_module, "live_status_line", fake_status_line)
    monkeypatch.setattr(loading_module, "load_program_ast", fake_load)

    assert project_application.load_program_ast(cast(ConfigDict, {}), "TargetA") is expected
    assert events == ["enter", "working", "exit"]

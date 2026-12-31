"""Shared pytest fixtures and test policies."""

# pyright: reportPrivateUsage=false
import gc
import sys
from collections.abc import Iterator
from importlib.metadata import EntryPoints
from pathlib import Path

import pytest

from sattlint import cache as cache_module
from sattlint.analyzers import plugin as analyzer_plugin_module
from sattlint.cache import manager as cache_manager_module
from sattlint.config import paths as config_paths_module
from tests.helpers.marker_policy import POLICY_MARKERS, markers_for

# Ensure `src/` is on sys.path so `import sattlint` works in dev/test runs.
_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

_TESTS_ROOT = Path(__file__).resolve().parent

# Platform-specific test files are excluded from collection on other platforms.
# Files matching *_posix.py, *_linux.py, or *_darwin.py are only collected on
# matching platforms. This means POSIX-only APIs (signal.SIGKILL, os.killpg,
# select.POLLHUP, pty.*, fcntl.*, etc.) can be used directly without getattr
# or cast fallbacks. Pyright still analyzes these files on all platforms, so
# production code must use os.name guards (see scripts/check-posix-apis.sh).
collect_ignore: list[str] = []
if sys.platform == "win32":
    collect_ignore.extend(["*_posix.py", "*_linux.py", "*_darwin.py"])
elif sys.platform == "darwin":
    collect_ignore.extend(["*_posix.py", "*_linux.py"])
elif not sys.platform.startswith("linux"):
    collect_ignore.extend(["*_posix.py", "*_linux.py", "*_darwin.py"])

# The marker taxonomy is derived from where a test lives, not from decorators a
# test author may forget to add. `pytest_collection_modifyitems` stamps every
# collected item, so `-m` selections stay truthful as the suite grows. See
# `tests/helpers/marker_policy.py` for the path rules.
_MARKER_OBJECTS = {
    "unit": pytest.mark.unit,
    "integration": pytest.mark.integration,
    "slow": pytest.mark.slow,
    "analyzer": pytest.mark.analyzer,
    "parser": pytest.mark.parser,
    "ui": pytest.mark.ui,
}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Stamp the path-derived marker policy onto every collected item."""
    del config
    for item in items:
        relative_path = Path(str(item.path)).resolve().relative_to(_TESTS_ROOT)
        policy = markers_for(relative_path, item.nodeid)
        # This file owns the taxonomy. Drop a stale category marker that the
        # policy contradicts, then add the policy's markers once. Module-level
        # `pytestmark` markers live on the parent collector, so clear those too.
        for node in item.listchain():
            node.own_markers = [
                marker for marker in node.own_markers if marker.name not in POLICY_MARKERS or marker.name in policy
            ]
        present = {marker.name for marker in item.own_markers}
        for name in policy - present:
            item.add_marker(_MARKER_OBJECTS[name])


def freeze_collected_graph() -> None:
    """Move the imported test graph out of the generations the GC scans."""
    gc.collect()
    gc.freeze()


def pytest_collection_finish(session: pytest.Session) -> None:
    """Keep collection imports and fixtures out of every later GC scan.

    Collection imports every test module and the packages they use. That graph
    stays reachable for the whole run, so leaving it in the traced generations
    makes each later collection walk it again. Freezing it once after
    collection removes that repeated work without keeping any test from
    running.
    """
    del session
    freeze_collected_graph()


def ui_module_ends(current_is_ui: bool, next_is_ui: bool, same_module: bool) -> bool:
    """Whether the current Textual test is the last one in its module."""
    return current_is_ui and (not next_is_ui or not same_module)


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item: pytest.Item, nextitem: pytest.Item | None) -> None:
    """Keep the Textual shell's retained render graph out of later GC scans.

    A Textual app keeps a large Rich render graph reachable after its test
    finishes. While that graph stays in the traced generations, every later
    test pays to scan it, which slows parse-heavy modules several times over.
    Freeze the surviving objects when a Textual test module finishes, so the
    next module keeps its original GC cost.

    The check uses the collected ``ui`` marker and node ids instead of building
    paths here: some cancellation tests patch ``os.name`` while their fixtures
    tear down, and a fresh ``Path`` would dispatch to ``WindowsPath`` on a
    POSIX host.
    """
    current_module = item.nodeid.split("::", 1)[0]
    next_is_ui = nextitem is not None and nextitem.get_closest_marker("ui") is not None
    same_module = nextitem is not None and nextitem.nodeid.split("::", 1)[0] == current_module
    if not ui_module_ends(item.get_closest_marker("ui") is not None, next_is_ui, same_module):
        return
    freeze_collected_graph()


@pytest.fixture(autouse=True)
def _isolate_installed_plugin_entry_points(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep installed third-party analyzer plugins out of the test registry."""

    def _no_entry_points(*, group: str) -> EntryPoints:
        del group
        return EntryPoints()

    monkeypatch.setattr(analyzer_plugin_module, "entry_points", _no_entry_points)
    analyzer_plugin_module.clear_registered_plugin_analyzers()
    yield
    analyzer_plugin_module.clear_registered_plugin_analyzers()


@pytest.fixture(autouse=True)
def _restrictive_tmp_path_permissions(tmp_path: Path) -> Iterator[None]:
    """Enforce mode 0o700 on tmp_path (PYSEC-2026-1845 mitigation).

    pytest < 9.0.3 creates per-test temporary directories with default umask
    permissions, which can be world-readable on multi-user systems. No upgrade
    path exists because pytest-textual-snapshot pins syrupy 4.8.0, which
    requires pytest<9. This fixture restricts directory permissions as a
    compensating control until a compatible pytest release is available.
    """
    tmp_path.chmod(0o700)
    yield


@pytest.fixture(autouse=True)
def _isolate_analysis_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep tests away from the user's AST, report, and run-history caches.

    The cache module's resolvers are the single source every importer reaches,
    so patching them here isolates AST caches, report caches, run records, the
    profiling log, and the foundation cache in one place.
    """
    cache_dir = tmp_path / "cache"
    monkeypatch.setattr(cache_module, "cache_dir_location", lambda: cache_dir)
    monkeypatch.setattr(cache_module, "get_cache_dir", lambda: cache_dir)
    monkeypatch.setattr(cache_module, "get_cache_dir_or_none", lambda: cache_dir)
    plugin_state_path = tmp_path / "plugins.json"
    monkeypatch.setattr(config_paths_module, "plugin_state_path_location", lambda: plugin_state_path)
    # The manager registry is process-global and keyed by directory; a manager
    # built by an earlier test must never serve a later one.
    cache_manager_module._CACHE_MANAGERS.clear()
    yield
    cache_manager_module._CACHE_MANAGERS.clear()

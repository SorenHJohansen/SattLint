"""Startup cache diagnostics without loading a parser project.

The diagnostics delegate cache inspection to the parser's read-only status API,
so reading them never creates a directory, writes an identity marker, prunes or
touches an entry, or opens a writable cache handle.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .. import cache as cache_module
from ..config.types import ConfigDict
from ..models.measurements import CounterSnapshot
from ..parser_api import ParserCacheStatus
from ..parser_api import parser_cache_status as _parser_cache_status

__all__ = [
    "ParserCacheStatus",
    "StartupCacheDiagnostics",
    "parser_cache_status",
    "startup_cache_diagnostics",
]


@dataclass(frozen=True, slots=True)
class StartupCacheDiagnostics:
    """Startup cache state and the counters observed around one operation.

    ``refresh_ast_ran`` records whether the operation explicitly refreshed the
    parser AST cache. ``counters`` keeps the parser, manifest, and report-probe
    counts for that operation: a normal open reports zero parser activity and
    no refresh, while an explicit refresh or warm analysis load fills them in.
    """

    parser_cache: ParserCacheStatus
    refresh_ast_ran: bool
    counters: CounterSnapshot = field(default_factory=CounterSnapshot)

    def format_line(self) -> str:
        """One machine-readable diagnostic line with no raw file contents."""
        cache = self.parser_cache
        counters = self.counters
        reason = cache.disabled_reason
        return (
            "Parser cache diagnostics: "
            f"enabled={_bool_text(cache.enabled)} "
            f"disabled_reason={reason.value if reason is not None else 'none'} "
            f"identity={cache.identity_digest or 'none'} "
            f"identity_matches={_bool_text(cache.identity_matches)} "
            f"version={cache.cache_version} "
            f"entries={cache.entry_count} "
            f"refresh_ast_ran={_bool_text(self.refresh_ast_ran)} "
            f"ast_hits={counters.ast_cache_hits} "
            f"ast_misses={counters.ast_cache_misses} "
            f"ast_saves={counters.ast_cache_saves} "
            f"lookup_hits={counters.parser_lookup_hits} "
            f"lookup_misses={counters.parser_lookup_misses} "
            f"report_probes={counters.report_probes} "
            f"files_hashed={counters.files_hashed} "
            f"entries_stated={counters.entries_stated}"
        )


def _bool_text(value: bool) -> str:
    return "true" if value else "false"


def parser_cache_status(
    cfg: ConfigDict,
    *,
    get_cache_dir_fn: Callable[[], Path | None] | None = None,
) -> ParserCacheStatus:
    """Report parser cache availability and identity without loading a project."""
    del cfg
    resolve_dir: Callable[[], Path | None] = (
        cache_module.cache_dir_location if get_cache_dir_fn is None else get_cache_dir_fn
    )
    return _parser_cache_status(resolve_dir())


def startup_cache_diagnostics(
    cfg: ConfigDict,
    *,
    refresh_ast_ran: bool = False,
    counters: CounterSnapshot | None = None,
    get_cache_dir_fn: Callable[[], Path | None] | None = None,
) -> StartupCacheDiagnostics:
    """Collect startup cache state plus the supplied operation counters."""
    return StartupCacheDiagnostics(
        parser_cache=parser_cache_status(cfg, get_cache_dir_fn=get_cache_dir_fn),
        refresh_ast_ran=refresh_ast_ran,
        counters=CounterSnapshot() if counters is None else counters,
    )

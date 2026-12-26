"""Tracks variable usage and access events."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...models.usage import VariableUsage
from ...resolution import AccessEvent, AccessGraph, AccessKind, CanonicalPath
from ...resolution.paths import CanonicalPathKey

if TYPE_CHECKING:
    from sattlint.parser_api import Variable

    from ...resolution import ScopeContext


class UsageTracker:
    def __init__(self, *, record_access_graph: bool = True, record_locations: bool = True) -> None:
        self.record_access_graph = record_access_graph
        self.record_locations = record_locations
        self._variable_usages: dict[int, VariableUsage] = {}
        self._canonical_path_cache: dict[tuple[int, tuple[str, ...], str], CanonicalPath] = {}
        self.access_graph = AccessGraph()

    def get_usage(self, variable: Variable) -> VariableUsage:
        vid = id(variable)
        if vid not in self._variable_usages:
            self._variable_usages[vid] = VariableUsage(record_locations=self.record_locations)
        return self._variable_usages[vid]

    def peek_usage(self, variable: Variable) -> VariableUsage | None:
        """Return the usage already recorded for *variable*, without creating one."""
        return self._variable_usages.get(id(variable))

    def record_access(
        self,
        kind: AccessKind,
        canonical_path: CanonicalPath,
        context: ScopeContext,
        syntactic_ref: str,
        *,
        declaration_id: int | None = None,
        declaration_key: CanonicalPathKey | None = None,
    ) -> None:
        if not self.record_access_graph:
            return
        use_module_path = getattr(context, "module_path_tuple", None)
        if use_module_path is None:
            use_module_path = tuple(context.module_path)
        use_display_path = getattr(context, "display_module_path_tuple", None)
        if use_display_path is None:
            use_display_path = tuple(context.display_module_path)
        self.access_graph.add(
            AccessEvent(
                kind=kind,
                canonical_path=canonical_path,
                use_module_path=use_module_path,
                use_display_path=use_display_path,
                syntactic_ref=syntactic_ref,
                declaration_id=declaration_id,
                declaration_key=declaration_key,
            )
        )

    def mark_ref_access(
        self,
        variable: Variable,
        field_path: str | None,
        decl_module_path: list[str],
        context: ScopeContext,
        path: list[str],
        kind: AccessKind,
        syntactic_ref: str,
        ui_read: bool = False,
    ) -> None:
        usage = self.get_usage(variable)

        if kind is AccessKind.READ:
            if field_path:
                usage.mark_field_read(field_path, path, ui=ui_read)
            else:
                usage.mark_read(path, ui=ui_read)
        else:
            if field_path:
                usage.mark_field_written(field_path, path)
            else:
                usage.mark_written(path)

        # Create canonical path locally since it's usage tracking concern
        normalized_field_path = field_path or ""
        cache_key = (id(variable), tuple(decl_module_path), normalized_field_path)
        canonical = self._canonical_path_cache.get(cache_key)
        if canonical is None:
            segs: list[str] = [*list(decl_module_path), variable.name]
            if normalized_field_path:
                segs.extend([p for p in normalized_field_path.split(".") if p])
            canonical = CanonicalPath(tuple(segs))
            self._canonical_path_cache[cache_key] = canonical

        self.record_access(
            kind=kind,
            canonical_path=canonical,
            context=context,
            syntactic_ref=syntactic_ref,
            declaration_id=id(variable),
            declaration_key=canonical.key(),
        )

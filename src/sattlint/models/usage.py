from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class AccessKind(StrEnum):
    """Whether a recorded whole-variable location was read or written."""

    READ = "read"
    WRITE = "write"


def _empty_usage_locations() -> list[tuple[list[str], AccessKind]]:
    return []


def _empty_field_locations() -> dict[str, list[list[str]]]:
    return {}


def _empty_module_paths() -> list[list[str]]:
    return []


def _distinct_location_count(paths: list[list[str]]) -> int:
    return len({tuple(path) for path in paths})


@dataclass
class VariableUsage:
    """Mutable state for variable usage analysis."""

    read: bool = False
    written: bool = False
    ui_read: bool = False
    non_ui_read: bool = False
    whole_read: bool = False
    whole_write: bool = False
    record_locations: bool = True
    usage_locations: list[tuple[list[str], AccessKind]] = field(default_factory=_empty_usage_locations)
    field_reads: dict[str, list[list[str]]] = field(default_factory=_empty_field_locations)
    field_writes: dict[str, list[list[str]]] = field(default_factory=_empty_field_locations)
    ui_usage_locations: list[list[str]] = field(default_factory=_empty_module_paths)
    _ui_read_location_keys: set[tuple[str, ...]] | None = field(default=None, init=False, repr=False, compare=False)
    _ui_read_location_count: int = field(default=0, init=False, repr=False, compare=False)

    def ui_read_location_keys(self) -> set[tuple[str, ...]]:
        """Membership set of recorded UI-read locations, rebuilt after mutation."""
        if self._ui_read_location_keys is None or self._ui_read_location_count != len(self.ui_usage_locations):
            self._ui_read_location_keys = {tuple(location) for location in self.ui_usage_locations}
            self._ui_read_location_count = len(self.ui_usage_locations)
        return self._ui_read_location_keys

    def _append_ui_locations(self, locations: list[list[str]]) -> None:
        if not locations:
            return
        self.ui_usage_locations.extend(locations)
        self._ui_read_location_keys = None

    @property
    def is_unused(self) -> bool:
        return not (self.read or self.written)

    @property
    def is_read_only(self) -> bool:
        return self.read and not self.written

    @property
    def is_display_only(self) -> bool:
        return self.ui_read and not self.non_ui_read

    def mark_read(self, module_path: list[str], *, ui: bool = False) -> None:
        self.read = True
        self.whole_read = True
        if ui:
            self.ui_read = True
            if self.record_locations:
                self.ui_usage_locations.append(list(module_path))
                self._ui_read_location_keys = None
        else:
            self.non_ui_read = True
        if self.record_locations:
            self.usage_locations.append((list(module_path), AccessKind.READ))

    def mark_ui_read(self, module_path: list[str]) -> None:
        self.mark_read(module_path, ui=True)

    def mark_field_read(
        self,
        field_path: str,
        location: list[str],
        *,
        ui: bool = False,
    ) -> None:
        """Mark a specific field (or nested field) as read."""
        if field_path not in self.field_reads:
            self.field_reads[field_path] = []
        self.field_reads[field_path].append(list(location))
        self.read = True
        if ui:
            self.ui_read = True
            if self.record_locations:
                self.ui_usage_locations.append(list(location))
                self._ui_read_location_keys = None
        else:
            self.non_ui_read = True

    def mark_written(self, module_path: list[str]) -> None:
        self.written = True
        self.whole_write = True
        if self.record_locations:
            self.usage_locations.append((list(module_path), AccessKind.WRITE))

    def mark_field_written(self, field_path: str, location: list[str]) -> None:
        """Mark a specific field (or nested field) as written."""
        if field_path not in self.field_writes:
            self.field_writes[field_path] = []
        self.field_writes[field_path].append(list(location))
        self.written = True

    def merge_alias_usage(self, child_usage: VariableUsage, field_prefix: str) -> None:  # noqa: PLR0915
        """Merge one alias link's usage without copying every location list.

        Alias back propagation repeats the same child locations across many
        declaration links. Sharing the recorded location lists and extending
        target lists in bulk preserves the observed values while avoiding a new
        path copy for every entry. The caller's fallback keeps working with
        lightweight usage doubles that only implement the mark methods.
        """
        ui_locations = child_usage.ui_usage_locations
        all_non_ui = not ui_locations
        all_ui = not all_non_ui and child_usage.ui_read and not child_usage.non_ui_read
        ui_read_locations: set[tuple[str, ...]] = (
            child_usage.ui_read_location_keys() if not all_non_ui and not all_ui else set()
        )
        pending_ui_locations: list[list[str]] = []

        for field_path, locations in (child_usage.field_reads or {}).items():
            if not locations:
                continue
            if field_prefix and field_path:
                full_field_path = f"{field_prefix}.{field_path}"
            elif field_prefix:
                full_field_path = field_prefix
            else:
                full_field_path = field_path
            target = self.field_reads.get(full_field_path)
            if target is None:
                target = []
                self.field_reads[full_field_path] = target
            target.extend(locations)
            self.read = True
            if all_non_ui:
                self.non_ui_read = True
                continue
            if all_ui:
                self.ui_read = True
                if self.record_locations:
                    pending_ui_locations.extend(locations)
                continue
            for location in locations:
                if tuple(location) in ui_read_locations:
                    self.ui_read = True
                    if self.record_locations:
                        pending_ui_locations.append(location)
                else:
                    self.non_ui_read = True

        for field_path, locations in (child_usage.field_writes or {}).items():
            if not locations:
                continue
            if field_prefix and field_path:
                full_field_path = f"{field_prefix}.{field_path}"
            elif field_prefix:
                full_field_path = field_prefix
            else:
                full_field_path = field_path
            target = self.field_writes.get(full_field_path)
            if target is None:
                target = []
                self.field_writes[full_field_path] = target
            target.extend(locations)
            self.written = True

        if not child_usage.usage_locations:
            self._append_ui_locations(pending_ui_locations)
            return
        if field_prefix:
            field_reads = [location for location, kind in child_usage.usage_locations if kind == AccessKind.READ]
            field_writes = [location for location, kind in child_usage.usage_locations if kind == AccessKind.WRITE]
            if field_reads:
                target_reads = self.field_reads.get(field_prefix)
                if target_reads is None:
                    target_reads = []
                    self.field_reads[field_prefix] = target_reads
                target_reads.extend(field_reads)
                self.read = True
                if all_non_ui:
                    self.non_ui_read = True
                elif all_ui:
                    self.ui_read = True
                    if self.record_locations:
                        pending_ui_locations.extend(field_reads)
                else:
                    for location in field_reads:
                        if tuple(location) in ui_read_locations:
                            self.ui_read = True
                            if self.record_locations:
                                pending_ui_locations.append(location)
                        else:
                            self.non_ui_read = True
            if field_writes:
                target_writes = self.field_writes.get(field_prefix)
                if target_writes is None:
                    target_writes = []
                    self.field_writes[field_prefix] = target_writes
                target_writes.extend(field_writes)
                self.written = True
            self._append_ui_locations(pending_ui_locations)
            return

        for location, kind in child_usage.usage_locations:
            if kind == AccessKind.READ:
                self.read = True
                self.whole_read = True
                if all_non_ui:
                    self.non_ui_read = True
                    if self.record_locations:
                        self.usage_locations.append((location, AccessKind.READ))
                    continue
                if all_ui or tuple(location) in ui_read_locations:
                    self.ui_read = True
                    if self.record_locations:
                        pending_ui_locations.append(location)
                else:
                    self.non_ui_read = True
                if self.record_locations:
                    self.usage_locations.append((location, AccessKind.READ))
            elif kind == AccessKind.WRITE:
                self.written = True
                self.whole_write = True
                if self.record_locations:
                    self.usage_locations.append((location, AccessKind.WRITE))
        self._append_ui_locations(pending_ui_locations)

    @property
    def distinct_reader_count(self) -> int:
        locations = [path for path, kind in self.usage_locations if kind is AccessKind.READ]
        locations.extend(path for locations in self.field_reads.values() for path in locations)
        return _distinct_location_count(locations)

    @property
    def distinct_writer_count(self) -> int:
        locations = [path for path, kind in self.usage_locations if kind is AccessKind.WRITE]
        locations.extend(path for locations in self.field_writes.values() for path in locations)
        return _distinct_location_count(locations)

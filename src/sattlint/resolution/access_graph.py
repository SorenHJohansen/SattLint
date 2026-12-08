"""Access graph for canonical read/write events."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .paths import CanonicalPath, CanonicalPathKey


def _access_events_factory() -> list[AccessEvent]:
    return []


def _access_index_factory() -> dict[CanonicalPathKey, list[AccessEvent]]:
    return {}


class AccessKind(Enum):
    READ = "read"
    WRITE = "write"


@dataclass(frozen=True, slots=True)
class AccessEvent:
    kind: AccessKind
    canonical_path: CanonicalPath
    use_module_path: tuple[str, ...]
    use_display_path: tuple[str, ...]
    syntactic_ref: str
    # The declaration this access actually resolved to. Paths alone are not
    # identity: a variable and a submodule may share a spelling, and the same
    # name may exist in different libraries. Older/manual events may omit this.
    declaration_id: int | None = None
    declaration_key: CanonicalPathKey | None = None


@dataclass
class AccessGraph:
    """Tracks resolved reads/writes to canonical fully-qualified paths."""

    events: list[AccessEvent] = field(default_factory=_access_events_factory)
    by_path_key: dict[CanonicalPathKey, list[AccessEvent]] = field(default_factory=_access_index_factory)

    def add(self, event: AccessEvent) -> None:
        self.events.append(event)
        self.by_path_key.setdefault(event.canonical_path.key(), []).append(event)

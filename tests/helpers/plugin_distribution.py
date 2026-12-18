# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false
"""Fake installed distributions and entry points for plugin tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Literal


@dataclass
class FakeDistribution:
    """The importlib.metadata.Distribution surface the plugin code reads."""

    name: str
    version: str = "1.0.0"
    summary: str = ""
    location: str = "/tmp/site-packages"
    direct_url: str | None = None
    requires: tuple[str, ...] = ()
    entry_points: tuple[EntryPoint, ...] = field(default_factory=tuple)

    @property
    def metadata(self) -> dict[str, str]:
        return {"Name": self.name, "Summary": self.summary}

    def locate_file(self, path: str | Path) -> Path:
        return Path(self.location) / path

    def read_text(self, filename: str) -> str | None:
        if filename == "direct_url.json":
            return self.direct_url
        return None


def make_entry_point(
    name: str,
    value: str,
    distribution: FakeDistribution | None = None,
    *,
    group: str = "sattlint.analyzers",
) -> EntryPoint:
    entry_point = EntryPoint(name=name, value=value, group=group)
    if distribution is not None:
        entry_point._for(distribution)  # pyright: ignore[reportPrivateUsage]
    return entry_point


def make_distribution(
    name: str,
    *,
    version: str = "1.0.0",
    summary: str = "",
    entry_points: tuple[tuple[str, str], ...] = (),
    location: str = "/tmp/site-packages",
    direct_url: str | None = None,
    requires: tuple[str, ...] = (),
) -> FakeDistribution:
    distribution = FakeDistribution(
        name=name,
        version=version,
        summary=summary,
        location=location,
        direct_url=direct_url,
        requires=requires,
    )
    distribution.entry_points = tuple(
        make_entry_point(entry_name, entry_value, distribution) for entry_name, entry_value in entry_points
    )
    return distribution


Note = Literal["note"]


__all__ = ["FakeDistribution", "make_distribution", "make_entry_point"]

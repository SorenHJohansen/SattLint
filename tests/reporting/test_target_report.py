"""Report metadata enrichment selects the analyzed source and version label."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from sattlint.reporting.target_report import select_report_source_path, source_version_label

_DRAFT_SUFFIXES = frozenset({".s", ".l"})
_OFFICIAL_SUFFIXES = frozenset({".x", ".z"})


def _casefold_equal(left: str, right: str) -> bool:
    return left.casefold() == right.casefold()


def _paths(*paths: Path) -> Callable[[object, object], set[Path]]:
    def source_paths(_project_bp: object, _graph: object) -> set[Path]:
        return set(paths)

    return source_paths


def _unavailable(_project_bp: object, _graph: object) -> set[Path]:
    raise AttributeError("no graph")


def _no_paths(_project_bp: object, _graph: object) -> set[Path]:
    return set()


def test_select_source_path_matches_path_origin_name_before_newer_files(tmp_path: Path) -> None:
    matching = tmp_path / "Root.s"
    matching.write_text("matching")
    newer = tmp_path / "Other.s"
    newer.write_text("newer")
    newer_stat = newer.stat()
    os.utime(newer, (newer_stat.st_atime + 60.0, newer_stat.st_mtime + 60.0))

    selected = select_report_source_path(
        SimpleNamespace(origin_file=Path("Root.s")),
        SimpleNamespace(),
        source_paths_for_current_target_fn=_paths(matching, newer),
        unit_equal_fn=_casefold_equal,
    )

    assert selected == matching


def test_select_source_path_returns_none_when_target_paths_are_unavailable() -> None:
    selected = select_report_source_path(
        SimpleNamespace(origin_file="Root.s"),
        SimpleNamespace(),
        source_paths_for_current_target_fn=_unavailable,
        unit_equal_fn=_casefold_equal,
    )

    assert selected is None


def test_select_source_path_returns_none_when_target_has_no_sources() -> None:
    selected = select_report_source_path(
        SimpleNamespace(origin_file="Root.s"),
        SimpleNamespace(),
        source_paths_for_current_target_fn=_no_paths,
        unit_equal_fn=_casefold_equal,
    )

    assert selected is None


def test_select_source_path_ignores_a_candidate_that_cannot_be_read(tmp_path: Path) -> None:
    readable = tmp_path / "a_readable.s"
    readable.write_text("readable")
    unreadable = tmp_path / "z_unreadable.s"

    selected = select_report_source_path(
        SimpleNamespace(origin_file=None),
        SimpleNamespace(),
        source_paths_for_current_target_fn=_paths(readable, unreadable),
        unit_equal_fn=_casefold_equal,
    )

    assert selected == readable


@pytest.mark.parametrize(
    ("suffix", "expected_label"),
    [
        (".s", "draft"),
        (".l", "draft"),
        (".x", "official"),
        (".z", "official"),
        (".txt", None),
    ],
)
def test_source_version_label_reads_the_selected_source_suffix(suffix: str, expected_label: str | None) -> None:
    label = source_version_label(
        SimpleNamespace(),
        SimpleNamespace(),
        Path(f"Program{suffix}"),
        draft_source_suffixes=_DRAFT_SUFFIXES,
        official_source_suffixes=_OFFICIAL_SUFFIXES,
    )

    assert label == expected_label

# pyright: reportPrivateUsage=false
"""The application layer owns only the default review directory's mode."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from sattlint.application import change_review

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits are the subject")


def _always_default(path: Path) -> bool:
    return True


@posix_only
def test_a_configured_review_directory_keeps_its_mode(tmp_path: Path) -> None:
    directory = tmp_path / "reviews"
    directory.mkdir()
    directory.chmod(0o755)

    change_review._prepare_output_dir(directory)

    assert stat.S_IMODE(directory.stat().st_mode) == 0o755


@posix_only
def test_the_default_review_directory_is_narrowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = tmp_path / "default"
    directory.mkdir()
    directory.chmod(0o755)
    monkeypatch.setattr(change_review, "is_default_review_output_dir", _always_default)

    change_review._prepare_output_dir(directory)

    assert stat.S_IMODE(directory.stat().st_mode) == 0o700


@posix_only
def test_a_refused_mode_change_does_not_abort_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = tmp_path / "default"
    directory.mkdir()
    directory.chmod(0o755)
    monkeypatch.setattr(change_review, "is_default_review_output_dir", _always_default)

    def refuse(self: Path, mode: int) -> None:
        raise OSError("mode changes are refused here")

    monkeypatch.setattr(Path, "chmod", refuse)

    change_review._prepare_output_dir(directory)

    # The refused narrowing is swallowed and the existing directory keeps its mode.
    assert directory.is_dir()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o755


@posix_only
def test_a_missing_configured_directory_is_created_owner_only(tmp_path: Path) -> None:
    directory = tmp_path / "nested" / "reviews"

    change_review._prepare_output_dir(directory)

    assert directory.is_dir()
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700

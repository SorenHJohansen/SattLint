"""Shared Change Review output path rules.

The rules resolve the configured review directory without loading the Change
Review package, so they live in the configuration layer and are re-exported by
the review settings module.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from sattlint.change_review import settings as review_settings
from sattlint.config import review_paths
from sattlint.config.types import ConfigDict

pytestmark = pytest.mark.unit

_CONFIG_DIR = Path("/config-home")
_DEFAULT_REVIEW_DIR = _CONFIG_DIR / "change-review"


@pytest.fixture(autouse=True)
def _fixed_locations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(review_paths, "config_dir_location", lambda: _CONFIG_DIR)
    monkeypatch.setattr(review_paths, "get_change_review_dir_location", lambda: _DEFAULT_REVIEW_DIR)


@pytest.mark.parametrize(
    ("cfg", "expected"),
    [
        (cast(ConfigDict, {}), _DEFAULT_REVIEW_DIR),
        (cast(ConfigDict, {"review": {}}), _DEFAULT_REVIEW_DIR),
        (cast(ConfigDict, {"review": {"output_dir": "reviews"}}), _CONFIG_DIR / "reviews"),
        (cast(ConfigDict, {"review": {"output_dir": "/absolute/reviews"}}), Path("/absolute/reviews")),
        (cast(ConfigDict, {"review": {"output_dir": "~/reviews"}}), Path("~/reviews").expanduser()),
        (cast(ConfigDict, {"review": None}), _DEFAULT_REVIEW_DIR),
        (cast(ConfigDict, {"review": {"output_dir": 5}}), _DEFAULT_REVIEW_DIR),
    ],
)
def test_review_output_dir_rules_resolve_identically(cfg: ConfigDict, expected: Path) -> None:
    assert review_paths.review_output_dir_location(cfg) == expected
    assert review_settings.review_output_dir_location(cfg) == expected


def test_review_settings_re_exports_the_shared_rules() -> None:
    assert review_settings.review_output_dir_location is review_paths.review_output_dir_location
    assert review_settings.is_default_review_output_dir is review_paths.is_default_review_output_dir


def test_default_directory_check_matches_the_built_in_location() -> None:
    assert review_paths.is_default_review_output_dir(_DEFAULT_REVIEW_DIR)
    assert review_settings.is_default_review_output_dir(_DEFAULT_REVIEW_DIR)
    assert not review_paths.is_default_review_output_dir(_CONFIG_DIR / "reviews")
    assert not review_settings.is_default_review_output_dir(_CONFIG_DIR / "reviews")


def test_an_unresolvable_path_is_not_the_default_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    def unresolvable(_self: Path, *, _strict: bool = False) -> Path:
        raise OSError("cannot resolve")

    monkeypatch.setattr(Path, "resolve", unresolvable)

    assert review_paths.is_default_review_output_dir(_DEFAULT_REVIEW_DIR) is False

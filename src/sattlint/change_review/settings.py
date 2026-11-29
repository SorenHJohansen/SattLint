"""Change Review output-location helpers."""

from __future__ import annotations

from pathlib import Path

from ..config.paths import get_change_review_dir
from ..config.review_paths import (
    configured_review_dir,
    is_default_review_output_dir,
    review_output_dir_location,
)
from ..config.types import ConfigDict


def resolve_review_output_dir(cfg: ConfigDict) -> Path:
    """Return the configured Change Review output directory, creating it.

    An empty or missing ``review.output_dir`` resolves to the default
    ``<config dir>/change-review`` location.
    """
    configured = configured_review_dir(cfg)
    if configured is not None:
        return configured
    return get_change_review_dir()


__all__ = ["is_default_review_output_dir", "resolve_review_output_dir", "review_output_dir_location"]

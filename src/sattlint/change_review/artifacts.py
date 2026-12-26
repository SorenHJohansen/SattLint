"""Write a standalone HTML Change Review to the configured output directory."""

from __future__ import annotations

import contextlib
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from ..core.instrumentation import track_stage
from ..models.measurements import PipelineStage
from .review import ChangeReview
from .serialization.html_serializer import render_review
from .settings import is_default_review_output_dir

_REVIEW_DIRECTORY_MODE = 0o700
_ARTIFACT_MODE = 0o600
_DIRECTORY_PERMISSION_MASK = 0o777


def _safe_component(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._") or "project"


def _artifact_timestamp(generated_at: str) -> str:
    """Format the review timestamp in UTC so the name matches its metadata."""
    try:
        moment = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
    except ValueError:
        moment = datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%d %H-%M-%S.%f UTC")


def artifact_base_name(project_name: str, generated_at: str = "") -> str:
    return f"{_safe_component(project_name)} - Change Review - {_artifact_timestamp(generated_at)}"


def _narrow_owned_directory(path: Path) -> None:
    """Keep the tool-owned directory owner-only, without failing generation.

    A permission change can be refused on a read-only or exotic filesystem. The
    artifacts themselves still decide whether the run can be written, so a
    refused narrowing is reported by the write and never aborts here.
    """
    try:
        if path.stat().st_mode & _DIRECTORY_PERMISSION_MASK & ~_REVIEW_DIRECTORY_MODE:
            path.chmod(_REVIEW_DIRECTORY_MODE)
    except OSError:
        return


def _ensure_review_directory(path: Path) -> None:
    """Create the output directory, honoring a configured directory's mode.

    The built-in default directory is owned by the tool, so it is created
    owner-only and narrowed if it already exists wider. A directory chosen in
    configuration belongs to its owner: a missing one is created owner-only,
    and an existing one keeps the mode it was given so publishing workflows
    that share it are untouched.
    """
    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True, mode=_REVIEW_DIRECTORY_MODE)
    if is_default_review_output_dir(path):
        _narrow_owned_directory(path)


def _atomic_write_text(path: Path, text: str) -> None:
    """Write text through a unique temp file and an atomic replace."""
    temp_path = path.with_name(f"{path.name}.{os.getpid()}.{uuid4().hex}.tmp")
    try:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _ARTIFACT_MODE)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except OSError:
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise


def write_review_artifact(review: ChangeReview, output_dir: Path) -> tuple[Path, int]:
    """Write the HTML report atomically and return its path and metadata size."""
    _ensure_review_directory(output_dir)
    base = artifact_base_name(review.metadata.project, review.metadata.generated_at)
    html_path = output_dir / f"{base}.html"
    if html_path.exists():
        # Two reviews can share a target name and a frozen clock. Never
        # overwrite a report that another run already wrote.
        html_path = output_dir / f"{base} - {uuid4().hex[:8]}.html"
    with track_stage(PipelineStage.SERIALIZATION):
        rendered = render_review(review)
    with track_stage(PipelineStage.ARTIFACT_WRITE):
        _atomic_write_text(html_path, rendered.html)
    return html_path, rendered.metadata_size

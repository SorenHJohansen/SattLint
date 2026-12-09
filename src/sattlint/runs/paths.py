"""One project-path identity rule for run history and the shell."""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["project_path_key", "same_project_path"]


def project_path_key(path_text: str) -> str:
    """A project path key that ignores separators and relative roots.

    A stored run may report ``C:/work/a.slproj`` while the open project is
    ``C:\\work\\a.slproj``; both name one file. Resolving first folds relative
    and absolute spellings together and uses the platform separator, and the
    platform's own path rule then decides which spellings denote one file, so
    two case-different names stay distinct where the filesystem treats them as
    different files.
    """
    if not path_text.strip():
        return ""
    path = Path(path_text).expanduser()
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    return os.path.normcase(str(resolved))


def same_project_path(left: str, right: str) -> bool:
    """Whether two stored project spellings name one project file."""
    return project_path_key(left) == project_path_key(right)

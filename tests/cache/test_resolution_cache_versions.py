# pyright: reportPrivateUsage=false
"""The cache key must change when the resolution foundation changes.

A cached report is resolved against symbol tables, the type graph, scope
lookup, and the module-type index. Those modules decide what a finding means
without changing the shape of a cached record, so the model version cannot
notice them: a resolution-only fix would replay entries resolved by the old
logic. ``CACHE_FOUNDATION_VERSION`` is part of the cache key; this test pins a
digest of the resolution modules, so editing one fails the suite until the
version is bumped and the pin is updated.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from sattlint import cache as cache_module

_RESOLUTION_ROOT = Path(__file__).resolve().parents[2] / "src" / "sattlint" / "resolution"

#: Bump ``CACHE_FOUNDATION_VERSION`` and replace this digest with the one the
#: failure reports when the resolution modules change.
RESOLUTION_DIGEST = "6e79241f7bcf28679ea08ebbbc3be4de0203bf4e453f3efbc188ed680959d471"


def resolution_digest(root: Path) -> str:
    """Hash every Python module under *root*, path and bytes alike."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def test_a_resolution_change_requires_a_foundation_version_bump() -> None:
    assert cache_module.CACHE_FOUNDATION_VERSION == 2, (
        "The resolution foundation version moved; re-pin RESOLUTION_DIGEST for the new generation."
    )
    assert resolution_digest(_RESOLUTION_ROOT) == RESOLUTION_DIGEST, (
        "The resolution foundation changed. Bump CACHE_FOUNDATION_VERSION in "
        "src/sattlint/cache/__init__.py, then pin the digest reported here."
    )


def test_an_unedited_resolution_copy_keeps_the_pinned_digest(tmp_path: Path) -> None:
    """Negative control: the digest only moves with a code change."""
    copied = tmp_path / "resolution"
    shutil.copytree(_RESOLUTION_ROOT, copied, ignore=shutil.ignore_patterns("__pycache__"))

    assert resolution_digest(copied) == RESOLUTION_DIGEST


def test_one_edited_resolution_module_moves_the_digest(tmp_path: Path) -> None:
    """Positive control: an edit that the pin would otherwise miss."""
    copied = tmp_path / "resolution"
    shutil.copytree(_RESOLUTION_ROOT, copied, ignore=shutil.ignore_patterns("__pycache__"))
    edited = copied / "type_graph.py"
    edited.write_text(edited.read_text(encoding="utf-8") + "\n# edited\n", encoding="utf-8")

    assert resolution_digest(copied) != RESOLUTION_DIGEST

# pyright: reportPrivateUsage=false
from collections.abc import Iterator
from pathlib import Path

import pytest

from sattlint.core.syntax import CodeMode
from sattlint.graphics.graphics_context_helpers import (
    CompanionLookup,
    graphics_source_context_path,
    resolve_distribution_companion_path,
    resolve_graphics_companion_path,
)
from sattlint.parser_api import LoadMode


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("graphics", encoding="utf-8")
    return path


def test_draft_body_pairs_with_draft_companion(tmp_path: Path) -> None:
    graphics = _write(tmp_path / "Pump.g")

    resolved = resolve_graphics_companion_path(tmp_path / "Pump.s", mode=CodeMode.DRAFT)

    assert resolved == graphics


def test_official_body_pairs_with_official_companion(tmp_path: Path) -> None:
    graphics = _write(tmp_path / "Pump.y")

    resolved = resolve_graphics_companion_path(tmp_path / "Pump.x", mode=CodeMode.OFFICIAL)

    assert resolved == graphics


def test_mode_text_selects_the_same_family(tmp_path: Path) -> None:
    graphics = _write(tmp_path / "Pump.g")

    resolved = resolve_graphics_companion_path(tmp_path / "Pump.s", mode="draft")

    assert resolved == graphics


@pytest.mark.parametrize(
    ("body_name", "companion_name", "mode"),
    [
        ("Pump.x", "Pump.g", CodeMode.DRAFT),
        ("Pump.s", "Pump.y", CodeMode.DRAFT),
    ],
)
def test_companion_never_crosses_families(
    tmp_path: Path,
    body_name: str,
    companion_name: str,
    mode: CodeMode,
) -> None:
    _write(tmp_path / companion_name)

    resolved = resolve_graphics_companion_path(tmp_path / body_name, mode=mode)

    assert resolved is None


def test_companion_stem_matches_ignoring_case(tmp_path: Path) -> None:
    graphics = _write(tmp_path / "pump.g")

    resolved = resolve_graphics_companion_path(tmp_path / "PUMP.s", mode=CodeMode.DRAFT)

    assert resolved == graphics


def test_graphics_input_resolves_to_itself_without_touching_disk(tmp_path: Path) -> None:
    graphics_path = tmp_path / "Pump.g"

    resolved = resolve_graphics_companion_path(graphics_path, mode=CodeMode.DRAFT)

    assert resolved == graphics_path


def test_missing_mode_keeps_the_draft_family(tmp_path: Path) -> None:
    graphics = _write(tmp_path / "Pump.g")

    resolved = resolve_graphics_companion_path(tmp_path / "Pump.s")

    assert resolved == graphics


@pytest.mark.parametrize(
    ("graphics_name", "body_name", "expected_body"),
    [
        ("Pump.g", "Pump.s", "Pump.s"),
        ("Pump.y", "Pump.x", "Pump.x"),
        ("Pump.g", "Pump.x", None),
        ("Pump.y", "Pump.s", None),
    ],
)
def test_source_context_stays_in_the_graphics_family(
    tmp_path: Path,
    graphics_name: str,
    body_name: str,
    expected_body: str | None,
) -> None:
    body = _write(tmp_path / body_name)

    resolved = graphics_source_context_path(tmp_path / graphics_name)

    assert resolved == (body if expected_body is not None else None)


def test_exact_companions_resolve_with_one_shared_lookup_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graphics = _write(tmp_path / "Pump.g")
    distribution = _write(tmp_path / "Pump.p")
    listings = 0
    original_iterdir = Path.iterdir

    def counting_iterdir(self: Path) -> Iterator[Path]:
        nonlocal listings
        if self == tmp_path:
            listings += 1
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", counting_iterdir)
    lookup = CompanionLookup()

    assert resolve_graphics_companion_path(tmp_path / "Pump.s", mode="draft", lookup=lookup) == graphics
    assert resolve_distribution_companion_path(tmp_path / "Pump.s", mode=LoadMode.DRAFT, lookup=lookup) == distribution
    assert listings == 1


def test_case_variant_companions_share_one_directory_scan_across_roles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graphics_alpha = _write(tmp_path / "alpha.g")
    graphics_beta = _write(tmp_path / "beta.g")
    distribution_gamma = _write(tmp_path / "gamma.p")
    lookups = 0
    original_iterdir = Path.iterdir

    def counting_iterdir(self: Path) -> Iterator[Path]:
        nonlocal lookups
        if self == tmp_path:
            lookups += 1
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", counting_iterdir)
    lookup = CompanionLookup()

    assert resolve_graphics_companion_path(tmp_path / "Alpha.s", mode="draft", lookup=lookup) == graphics_alpha
    assert resolve_graphics_companion_path(tmp_path / "BETA.s", mode="draft", lookup=lookup) == graphics_beta
    assert resolve_distribution_companion_path(tmp_path / "Gamma.s", mode=LoadMode.DRAFT, lookup=lookup) == (
        distribution_gamma
    )
    assert lookups == 1


def test_companion_lookup_skips_non_regular_and_unresolvable_companions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "Pump.g").mkdir()
    broken = _write(tmp_path / "Broken.g")
    original_resolve = Path.resolve

    def resolve_with_failure(self: Path, strict: bool = False) -> Path:
        if self == broken:
            raise RuntimeError("unresolvable companion")
        return original_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve_with_failure)
    lookup = CompanionLookup()

    assert lookup.resolve_graphics(tmp_path / "PUMP.s", mode=LoadMode.DRAFT) is None
    assert lookup.resolve_graphics(tmp_path / "BROKEN.s", mode=LoadMode.DRAFT) is None
    assert lookup.resolve_graphics(tmp_path / "Unrelated.s", mode=LoadMode.DRAFT) is None


def test_unknown_body_suffix_uses_the_requested_mode_family(tmp_path: Path) -> None:
    companion = _write(tmp_path / "Pump.y")

    assert resolve_graphics_companion_path(tmp_path / "Pump.other", mode=LoadMode.OFFICIAL) == companion


def test_companion_lookup_reuses_cached_directory_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    graphics = _write(tmp_path / "Pump.g")
    lookup = CompanionLookup()
    listings = 0
    original_iterdir = Path.iterdir

    def counting_iterdir(self: Path) -> Iterator[Path]:
        nonlocal listings
        if self == tmp_path:
            listings += 1
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", counting_iterdir)
    assert lookup.resolve_graphics(tmp_path / "Pump.s", mode=LoadMode.DRAFT) == graphics
    assert listings == 1

    def fail_iterdir(_self: Path) -> Iterator[Path]:
        raise AssertionError("a cached scan must not list the directory again")

    monkeypatch.setattr(Path, "iterdir", fail_iterdir)
    assert lookup.resolve_graphics(tmp_path / "PUMP.s", mode=LoadMode.DRAFT) == graphics
    assert lookup.resolve_distribution(tmp_path / "PUMP.s", mode=LoadMode.DRAFT) is None


def test_companion_lookup_preserves_family_and_missing_results(tmp_path: Path) -> None:
    _write(tmp_path / "Pump.g")
    _write(tmp_path / "Other.p")
    lookup = CompanionLookup()

    assert lookup.resolve_graphics(tmp_path / "Pump.x", mode=LoadMode.OFFICIAL) is None
    assert lookup.resolve_graphics(tmp_path / "Missing.s", mode=LoadMode.DRAFT) is None
    assert lookup.resolve_distribution(tmp_path / "Pump.x", mode=LoadMode.OFFICIAL) is None
    assert lookup.resolve_graphics(tmp_path / "Already.g", mode=LoadMode.DRAFT) == tmp_path / "Already.g"
    assert lookup.resolve_distribution(tmp_path / "Already.q", mode=LoadMode.OFFICIAL) == tmp_path / "Already.q"

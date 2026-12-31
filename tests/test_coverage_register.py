"""The coverage exclusion register must match the pragma sites in the source.

`docs/coverage-exclusions.md` is the reviewed record for every source line the
coverage gate does not measure. This test keeps the record honest: each
``pragma: no cover`` and ``pragma: no branch`` site needs a register row with a
reason, and each registered location must still describe a pragma site.

A location may be written as one or more line numbers, or as a backticked
fragment of the pragma line when a line number is not stable. Line numbers are
preferred because they are exact; a fragment is accepted only when it appears
on the current pragma line, so a rename still fails instead of silently
matching nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE_ROOT = ROOT / "src" / "sattlint"
REGISTER_PATH = ROOT / "docs" / "coverage-exclusions.md"

REGISTER_HEADING = "## Exclusion register"
NEXT_SECTION_HEADING = "\n## "
PRAGMA_PATTERN = re.compile(r"#\s*pragma:\s*no\s+(?:cover|branch)\b")
ROW_PATTERN = re.compile(
    r"^\| `(?P<file>[^`]+)` \| (?P<location>[^|]+) \| (?P<reason>[^|]+) \| (?P<wave>[^|]+) \|$",
    re.MULTILINE,
)
NUMBER_PATTERN = re.compile(r"\d+")
TOKEN_PATTERN = re.compile(r"`([^`]+)`")


@dataclass(frozen=True, slots=True)
class RegisterEntry:
    """One reviewed exclusion row from the register."""

    file: str
    location: str
    reason: str
    wave: str

    @property
    def lines(self) -> frozenset[int]:
        without_tokens = TOKEN_PATTERN.sub("", self.location)
        return frozenset(int(token) for token in NUMBER_PATTERN.findall(without_tokens))

    @property
    def tokens(self) -> tuple[str, ...]:
        return tuple(match.strip() for match in TOKEN_PATTERN.findall(self.location) if match.strip())


@dataclass(frozen=True, slots=True)
class PragmaSite:
    """One source line carrying a coverage pragma."""

    file: str
    line: int
    directive: str
    text: str


def _read_register() -> tuple[RegisterEntry, ...]:
    text = REGISTER_PATH.read_text(encoding="utf-8")
    start = text.index(REGISTER_HEADING)
    next_section = text.find(NEXT_SECTION_HEADING, start + len(REGISTER_HEADING))
    section = text[start:] if next_section == -1 else text[start:next_section]
    entries: list[RegisterEntry] = []
    for match in ROW_PATTERN.finditer(section):
        entries.append(
            RegisterEntry(
                file=match.group("file").strip(),
                location=match.group("location").strip(),
                reason=match.group("reason").strip(),
                wave=match.group("wave").strip(),
            )
        )
    return tuple(entries)


def _read_pragma_sites() -> tuple[PragmaSite, ...]:
    sites: list[PragmaSite] = []
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        relative = path.relative_to(SOURCE_ROOT).as_posix()
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            match = PRAGMA_PATTERN.search(line)
            if match is not None:
                sites.append(PragmaSite(file=relative, line=line_number, directive=match.group(0), text=line))
    return tuple(sites)


def _register_by_file(entries: tuple[RegisterEntry, ...]) -> dict[str, list[RegisterEntry]]:
    grouped: dict[str, list[RegisterEntry]] = {}
    for entry in entries:
        grouped.setdefault(entry.file, []).append(entry)
    return grouped


def _matches(site: PragmaSite, entry: RegisterEntry) -> bool:
    return site.line in entry.lines or any(token in site.text for token in entry.tokens)


def test_every_source_pragma_has_a_register_row_with_a_reason() -> None:
    entries = _register_by_file(_read_register())
    problems: list[str] = []
    for site in _read_pragma_sites():
        candidates = entries.get(site.file, [])
        if not candidates:
            problems.append(f"{site.file}:{site.line} {site.directive!r} has no row in the exclusion register")
            continue
        matching = [entry for entry in candidates if _matches(site, entry)]
        if not matching:
            locations = ", ".join(f"`{entry.location}`" for entry in candidates)
            problems.append(f"{site.file}:{site.line} {site.directive!r} is not in its register location ({locations})")
        elif not any(entry.reason for entry in matching):
            problems.append(f"{site.file}:{site.line} {site.directive!r} has a register row with an empty reason")
    assert not problems, "Coverage exclusion register is missing entries:\n" + "\n".join(problems)


def test_every_register_row_points_at_a_current_pragma_site() -> None:
    sites_by_file: dict[str, list[PragmaSite]] = {}
    for site in _read_pragma_sites():
        sites_by_file.setdefault(site.file, []).append(site)
    problems: list[str] = []
    for entry in _read_register():
        current_sites = sites_by_file.get(entry.file)
        if not current_sites:
            problems.append(f"{entry.file} is registered but has no source file or pragma site")
            continue
        current_lines = {site.line for site in current_sites}
        for line in sorted(entry.lines):
            if line not in current_lines:
                problems.append(f"{entry.file}:{line} is registered but no longer carries a coverage pragma")
        for token in entry.tokens:
            if not any(token in site.text for site in current_sites):
                problems.append(f"{entry.file} token {token!r} no longer appears on a coverage pragma line")
    assert not problems, "Coverage exclusion register has stale entries:\n" + "\n".join(problems)

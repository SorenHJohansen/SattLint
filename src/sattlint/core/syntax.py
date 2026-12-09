"""Syntax and parser helper implementations shared across the app."""

from enum import Enum


class CodeMode(Enum):
    OFFICIAL = "official"
    DRAFT = "draft"


def code_ext(mode: CodeMode) -> str:
    return ".x" if mode is CodeMode.OFFICIAL else ".s"


def deps_ext(mode: CodeMode) -> str:
    return ".z" if mode is CodeMode.OFFICIAL else ".l"


def graphics_ext(mode: CodeMode) -> str:
    return ".y" if mode is CodeMode.OFFICIAL else ".g"


def code_ext_candidates(mode: CodeMode) -> tuple[str, ...]:
    return (code_ext(mode),) if mode is CodeMode.OFFICIAL else (code_ext(mode), ".x")


def deps_ext_candidates(mode: CodeMode) -> tuple[str, ...]:
    return (deps_ext(mode),) if mode is CodeMode.OFFICIAL else (deps_ext(mode), ".z")


def normalize_code_mode(mode: CodeMode | str | None) -> CodeMode | None:
    if mode is None:
        return None
    if isinstance(mode, CodeMode):
        return mode
    raw_mode = str(mode).strip().lower()
    if not raw_mode:
        return None
    return CodeMode(raw_mode)

"""CLI-level console interaction bridge for the Textual shell.

The interactive shell is Textual-only. This module defines the interaction
contract and holds the registered bridge, which the shell installs while it is
running so the CLI helpers can route prompts through the active app.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class MenuInteraction:
    choose_menu_option: Callable[..., str]
    prompt: Callable[..., str]
    confirm: Callable[[str], bool]
    pause: Callable[[], None]


_textual_menu_interaction: MenuInteraction | None = None


def set_textual_menu_interaction(interaction: MenuInteraction | None) -> None:
    global _textual_menu_interaction
    _textual_menu_interaction = interaction


def clear_textual_menu_interaction() -> None:
    global _textual_menu_interaction
    _textual_menu_interaction = None


def textual_menu_interaction() -> MenuInteraction | None:
    return _textual_menu_interaction

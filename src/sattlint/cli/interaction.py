"""Compatibility re-export of the console interaction contract.

The contract now lives in :mod:`sattlint.application.interaction`. This module
keeps the historical import path working for existing callers and tests.
"""

from __future__ import annotations

from ..application.interaction import (
    MenuInteraction,
    clear_textual_menu_interaction,
    set_textual_menu_interaction,
    textual_menu_interaction,
)

__all__ = [
    "MenuInteraction",
    "clear_textual_menu_interaction",
    "set_textual_menu_interaction",
    "textual_menu_interaction",
]

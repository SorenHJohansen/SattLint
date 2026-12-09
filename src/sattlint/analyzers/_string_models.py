"""Compatibility shim: the models moved to :mod:`sattlint.core.string_inference`."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from sattlint.core.string_inference.models import (
    _MAX_CONTEXT_BUILD_DEPTH,
    _MAX_CURSOR_POSITIONS,
    _MAX_FIXED_POINT_PASSES,
    _MAX_OVERFLOW_EXAMPLES,
    _MAX_STRING_CANDIDATES,
    StringCandidate,
    StringInferenceResult,
    StringProvenanceSegment,
    StringSlot,
    StringSlotKey,
    _AbstractState,
    _IntResult,
    _noop_progress,
)

__all__ = [
    "_MAX_CONTEXT_BUILD_DEPTH",
    "_MAX_CURSOR_POSITIONS",
    "_MAX_FIXED_POINT_PASSES",
    "_MAX_OVERFLOW_EXAMPLES",
    "_MAX_STRING_CANDIDATES",
    "StringCandidate",
    "StringInferenceResult",
    "StringProvenanceSegment",
    "StringSlot",
    "StringSlotKey",
    "_AbstractState",
    "_IntResult",
    "_noop_progress",
]

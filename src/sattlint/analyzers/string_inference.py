"""Compatibility shim: the engine moved to :mod:`sattlint.core.string_inference`."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from sattlint.core.string_inference.engine import (
    ExactStringInferenceEngine,
    StringCandidate,
    StringInferenceResult,
    StringProvenanceSegment,
    _precise_state,
    _stabilize_unknown_flags,
)

__all__ = [
    "ExactStringInferenceEngine",
    "StringCandidate",
    "StringInferenceResult",
    "StringProvenanceSegment",
    "_precise_state",
    "_stabilize_unknown_flags",
]

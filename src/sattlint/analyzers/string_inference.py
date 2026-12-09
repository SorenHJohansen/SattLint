"""Compatibility shim: the engine moved to :mod:`sattlint.core.string_inference`."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from sattlint.core.string_inference.engine import (
    ExactStringInferenceEngine,
    StringCandidate,
    StringInferenceResult,
    StringProvenanceSegment,
    _candidate_moduletype_index,
    _field_aware_param_mappings,
    _precise_state,
    _resolve_typedef_for_instance,
    _stabilize_unknown_flags,
)

__all__ = [
    "ExactStringInferenceEngine",
    "StringCandidate",
    "StringInferenceResult",
    "StringProvenanceSegment",
    "_candidate_moduletype_index",
    "_field_aware_param_mappings",
    "_precise_state",
    "_resolve_typedef_for_instance",
    "_stabilize_unknown_flags",
]

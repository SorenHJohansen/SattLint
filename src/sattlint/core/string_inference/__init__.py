"""Exact string inference engine and the models it shares with its consumers.

The engine solves exact string candidates and cursor positions for a module
tree. The value models, the module context shape, the configured string
capacities, and the block-aware statement traversal sit beside it so callers
in the analyzer and graphics layers share one identity and one value model.
"""

from __future__ import annotations

from .capacity import STRING_DATATYPES, capacity_for_datatype, is_string_datatype
from .contexts import (
    AnalysisOriginScope,
    LiteralBinding,
    StringModuleContext,
    declared_variables,
    is_in_analyzed_origin,
    module_code,
    resolve_string_slot,
    resolve_string_target,
)
from .engine import ExactStringInferenceEngine
from .models import (
    StringCandidate,
    StringInferenceResult,
    StringProvenanceSegment,
    StringSlot,
    StringSlotKey,
)
from .operations import insert_string_copied_length
from .statement_sites import (
    BlockKind,
    StatementSite,
    iter_nested_statement_sites,
    iter_statement_sites,
)

__all__ = [
    "STRING_DATATYPES",
    "AnalysisOriginScope",
    "BlockKind",
    "ExactStringInferenceEngine",
    "LiteralBinding",
    "StatementSite",
    "StringCandidate",
    "StringInferenceResult",
    "StringModuleContext",
    "StringProvenanceSegment",
    "StringSlot",
    "StringSlotKey",
    "capacity_for_datatype",
    "declared_variables",
    "insert_string_copied_length",
    "is_in_analyzed_origin",
    "is_string_datatype",
    "iter_nested_statement_sites",
    "iter_statement_sites",
    "module_code",
    "resolve_string_slot",
    "resolve_string_target",
]

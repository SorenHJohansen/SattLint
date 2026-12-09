# pyright: reportPrivateUsage=false
"""The string inference engine lives in core; the analyzer paths are shims."""

from __future__ import annotations

import sattlint.analyzers._string_models as analyzer_models
import sattlint.analyzers._string_operations as analyzer_operations
import sattlint.analyzers.shared._string_builtins as analyzer_builtins
import sattlint.analyzers.shared._string_capacity as analyzer_capacity
import sattlint.analyzers.shared.ast_node_helpers as analyzer_ast_node_helpers
import sattlint.analyzers.shared.statement_sites as analyzer_statement_sites
import sattlint.analyzers.shared.variable_utils as analyzer_variable_utils
import sattlint.analyzers.string_contexts as analyzer_contexts
import sattlint.analyzers.string_inference as analyzer_engine
from sattlint.core import string_inference
from sattlint.core.string_inference import contexts as core_contexts
from sattlint.core.string_inference import operations as core_operations
from sattlint.core.string_inference import statement_sites as core_statement_sites


def test_engine_shim_re_exports_the_core_object() -> None:
    assert analyzer_engine.ExactStringInferenceEngine is string_inference.ExactStringInferenceEngine


def test_model_shim_re_exports_the_core_objects() -> None:
    assert analyzer_models.StringSlotKey is string_inference.StringSlotKey
    assert analyzer_models.StringInferenceResult is string_inference.StringInferenceResult


def test_operation_shim_re_exports_the_core_objects() -> None:
    assert analyzer_operations._merge_string_results is core_operations._merge_string_results
    assert analyzer_operations.insert_string_copied_length is string_inference.insert_string_copied_length


def test_context_shim_re_exports_the_core_objects() -> None:
    assert analyzer_contexts.StringModuleContext is string_inference.StringModuleContext
    assert analyzer_contexts.resolve_string_slot is string_inference.resolve_string_slot


def test_capacity_shim_re_exports_the_core_objects() -> None:
    assert analyzer_capacity.capacity_for_datatype is string_inference.capacity_for_datatype
    assert analyzer_capacity.is_string_datatype is string_inference.is_string_datatype


def test_statement_site_shim_re_exports_the_core_objects() -> None:
    assert analyzer_statement_sites.BlockKind is string_inference.BlockKind
    assert analyzer_statement_sites.iter_statement_sites is string_inference.iter_statement_sites


def test_builtin_helper_shim_re_exports_the_core_object() -> None:
    assert analyzer_builtins.insert_string_copied_length is string_inference.insert_string_copied_length


def test_origin_helpers_re_export_the_core_objects() -> None:
    assert analyzer_variable_utils.matches_root_origin is core_contexts.matches_root_origin
    assert analyzer_variable_utils.same_origin_file_stem is core_contexts.same_origin_file_stem


def test_if_branch_helpers_re_export_the_core_objects() -> None:
    assert analyzer_ast_node_helpers.if_branches is core_statement_sites.if_branches
    assert analyzer_ast_node_helpers.if_else_block is core_statement_sites.if_else_block

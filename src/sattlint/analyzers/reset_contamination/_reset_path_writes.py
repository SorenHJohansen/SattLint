"""Write-tracking helpers for reset contamination path collection."""

from __future__ import annotations

from collections.abc import Sequence

from sattlint.parser_api import SLExpression, Variable, VarRef

from ...core.call_signatures import resolve_call_signature
from ...utils.casefolding import identifier_key
from ._reset_path_state import PathState, WriteKey, WriteMap


def _path_covers_write(reset_writes: WriteMap, key: WriteKey) -> bool:
    var_key, field_key = key
    if key in reset_writes or (var_key, "") in reset_writes:
        return True
    if not field_key:
        return False
    # Resetting a record (or a field subtree) clears every field beneath it.
    return any(
        reset_var == var_key and bool(reset_field) and field_key.startswith(f"{reset_field}.")
        for reset_var, reset_field in reset_writes
    )


def _record_mode_write(target: VarRef, env: dict[str, Variable], state: PathState) -> None:
    bucket = state.reset_writes if state.reset_state == "reset" else state.run_writes
    _record_write(target, env, bucket)


def _record_mode_function_call_writes(
    fn_name: str,
    args: Sequence[SLExpression],
    env: dict[str, Variable],
    state: PathState,
) -> None:
    bucket = state.reset_writes if state.reset_state == "reset" else state.run_writes
    _record_function_call_writes(fn_name, args, env, bucket)


def _split_var_ref(full_ref: str) -> tuple[str, str]:
    if not full_ref:
        return "", ""
    if "." not in full_ref:
        return full_ref, ""
    base, field_path = full_ref.split(".", 1)
    return base, field_path


def _record_write(target: object, env: dict[str, Variable], out: WriteMap) -> None:
    if not isinstance(target, VarRef):
        return
    full_ref = target.name
    if not full_ref:
        return
    base, field_path = _split_var_ref(full_ref)
    if not base:
        return
    var = env.get(identifier_key(base))
    if var is None:
        return
    field_path = field_path or ""
    out[(identifier_key(var.name), identifier_key(field_path))] = (var, field_path)


def _record_function_call_writes(
    fn_name: str,
    args: Sequence[object],
    env: dict[str, Variable],
    out: WriteMap,
) -> None:
    signature = resolve_call_signature(fn_name)
    if signature is None:
        return
    for idx, arg in enumerate(args):
        if idx >= len(signature.parameters):
            break
        if not signature.parameters[idx].is_output:
            continue
        if isinstance(arg, VarRef):
            _record_write(arg, env, out)


path_covers_write = _path_covers_write
record_mode_write = _record_mode_write
record_mode_function_call_writes = _record_mode_function_call_writes
split_var_ref = _split_var_ref
record_write = _record_write
record_function_call_writes = _record_function_call_writes

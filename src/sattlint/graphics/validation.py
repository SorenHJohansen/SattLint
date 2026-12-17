"""Graphics companion validation for the SattLint view of a program.

The parser owns companion scanning: bindings, composite records, picture
display records, and the structural messages those scans produce. This module
turns the parser's ``GraphicsModel`` into the record shapes the analyzers
consume and adds the checks that need the local workspace: literal
PictureDisplay asset verification.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal, TypedDict, TypeIs

from sattlint.parser_api import (
    GraphicsBinding,
    GraphicsFieldBinding,
    GraphicsMessage,
    GraphicsModel,
    GraphicsPathRow,
    GraphicsPictureDisplayRecord,
    SourceSpan,
    VarRef,
    parse_graphics_file,
    parse_graphics_text,
)
from sattlint.parser_api import GraphicsCompositeRecord as ParserGraphicsCompositeRecord

__all__ = [
    "GraphicsCompositeRecord",
    "GraphicsValidationMessage",
    "GraphicsValidationResult",
    "PictureDisplayPathRow",
    "PictureDisplayRecord",
    "is_unimplemented_picture_display_asset_path",
    "picture_display_asset_candidate_paths",
    "picture_display_asset_probe_paths",
    "validate_graphics_file",
    "validate_graphics_model",
    "validate_graphics_text",
]


#: The parser owns the graphics message shape; SattLint keeps the historical
#: name as an alias for its public result type.
GraphicsValidationMessage = GraphicsMessage


@dataclass(frozen=True, slots=True)
class GraphicsValidationResult:
    messages: tuple[GraphicsMessage, ...] = ()
    bindings: tuple[GraphicsBinding, ...] = ()
    composite_records: tuple[GraphicsCompositeRecord, ...] = ()
    picture_display_records: tuple[PictureDisplayRecord, ...] = ()
    uncertain_bindings: tuple[GraphicsBinding, ...] = ()

    @property
    def errors(self) -> tuple[GraphicsMessage, ...]:
        return tuple(message for message in self.messages if message.severity == "error")

    @property
    def warnings(self) -> tuple[GraphicsMessage, ...]:
        return tuple(message for message in self.messages if message.severity == "warning")


@dataclass(frozen=True, slots=True)
class PictureDisplayPathRow:
    record_index: int
    index_token: str
    index_value: int | None
    kind: Literal["literal", "variable", "variable_invalid"]
    raw_text: str
    span: SourceSpan


@dataclass(frozen=True, slots=True)
class PictureDisplayRecord:
    record_index: int
    record_start_line: int
    record_end_line: int
    path_row_lines: tuple[int, ...] = ()
    path_rows: tuple[PictureDisplayPathRow, ...] = ()


@dataclass(frozen=True, slots=True)
class GraphicsCompositeRecord:
    record_index: int
    record_start_line: int
    record_end_line: int
    family_code: str


def picture_display_asset_candidate_paths(file_path: Path, asset_name: str) -> tuple[Path, ...]:
    """The asset locations to probe for a PictureDisplay literal path.

    An asset belongs to the program that references it, so the search covers
    the program directory (the folder holding ``file_path``) and that folder's
    ``scr`` subfolder only. A path that would leave those folders, meaning an
    absolute path, one containing a ``..`` segment, or one whose real location
    is outside after following links, has no candidate at all.
    """
    normalized_name = asset_name.strip().replace("\\", "/")
    if not normalized_name:
        return ()
    asset_path = Path(normalized_name)
    basename = asset_path.name
    if not basename or asset_path.is_absolute() or ".." in asset_path.parts:
        return ()
    program_dir = file_path.parent
    program_root = _real_path(program_dir)
    candidates = (
        program_dir / normalized_name,
        program_dir / basename,
        program_dir / "scr" / normalized_name,
        program_dir / "scr" / basename,
    )
    unique: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        key = candidate.as_posix().casefold()
        if key in seen:
            continue
        if not _real_path(candidate).is_relative_to(program_root):
            continue
        seen.add(key)
        unique.append(candidate)
    return tuple(unique)


def _real_path(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def is_unimplemented_picture_display_asset_path(path_text: str) -> bool:
    stripped = path_text.strip()
    if not stripped:
        return False
    if stripped.casefold().startswith("scr:"):
        stripped = stripped[4:].strip()
    lowered = stripped.casefold()
    return lowered.endswith(".wmf") or lowered.endswith(".emf")


def picture_display_asset_probe_paths(file_path: Path, path_text: str) -> tuple[Path, ...]:
    """The workspace asset paths one literal PictureDisplay path is checked against.

    Only a ``scr:`` path names a workspace asset, and only a format the
    workspace check implements is probed. Returning the exact probe set keeps
    the validator and the cache manifest in agreement: a file that appears in
    or leaves one of these locations changes the warning the validator would
    produce.
    """
    stripped = path_text.strip()
    if not stripped.casefold().startswith("scr:"):
        return ()
    asset_name = stripped[4:].strip()
    if not asset_name or is_unimplemented_picture_display_asset_path(stripped):
        return ()
    return picture_display_asset_candidate_paths(file_path, asset_name)


def _validate_literal_path(
    file_path: Path,
    path_text: str,
    *,
    line: int,
    column: int,
) -> GraphicsMessage | None:
    stripped = path_text.strip()
    if not stripped:
        return GraphicsMessage(
            severity="error",
            message="PictureDisplay contains an empty literal path",
            line=line,
            column=column,
        )

    if stripped.casefold().startswith("scr:") and not stripped[4:].strip():
        return GraphicsMessage(
            severity="error",
            message="PictureDisplay asset path must include a file name after 'scr:'",
            line=line,
            column=column,
            length=len(stripped),
        )

    probe_paths = picture_display_asset_probe_paths(file_path, stripped)
    if not probe_paths:
        return None
    if any(candidate.exists() for candidate in probe_paths):
        return None
    return GraphicsMessage(
        severity="warning",
        message=f"PictureDisplay asset {stripped!r} could not be verified from this workspace",
        line=line,
        column=column,
        length=len(stripped),
    )


def _picture_display_path_row(row: GraphicsPathRow) -> PictureDisplayPathRow:
    return PictureDisplayPathRow(
        record_index=row.record_index,
        index_token=row.index_token,
        index_value=row.index_value,
        kind=row.kind,
        raw_text=row.raw_text,
        span=row.span,
    )


def _picture_display_record(record: GraphicsPictureDisplayRecord) -> PictureDisplayRecord:
    path_rows = tuple(_picture_display_path_row(row) for row in record.path_rows)
    return PictureDisplayRecord(
        record_index=record.record_index,
        record_start_line=record.start_line,
        record_end_line=record.end_line,
        path_row_lines=record.path_row_lines,
        path_rows=path_rows,
    )


class _VarBindingPayload(TypedDict, total=False):
    """The ``{"var_name": ..., "span": ...}`` payload the parser reports."""

    var_name: str
    span: SourceSpan


def _is_var_binding_payload(value: object) -> TypeIs[_VarBindingPayload]:
    """Whether *value* is a variable-binding payload with correctly typed keys.

    Both payload keys are optional, so a key that is present must carry its
    declared type. An absent span is allowed because the binding's own span is
    the fallback; a non-span value is not a payload.
    """
    if not isinstance(value, dict):
        return False
    if "var_name" in value and not isinstance(value["var_name"], str):
        return False
    return "span" not in value or value["span"] is None or isinstance(value["span"], SourceSpan)


def _graphics_binding(binding: GraphicsBinding) -> GraphicsBinding:
    """Normalize a parser graphics binding into a typed value.

    The parser reports ``var`` bindings as a ``{"var_name": ..., "span": ...}``
    payload. Convert that payload once here so analyzers only ever see a
    ``VarRef`` for a variable binding; computed expressions, literals, and
    text already arrive typed.
    """
    value = binding.value
    if not _is_var_binding_payload(value):
        return binding
    raw_name = value.get("var_name")
    if not raw_name:
        return binding
    span = value.get("span")
    if span is None and binding.position_map is not None:
        span = binding.position_map.span(0, len(raw_name))
    if span is None:
        span = binding.span
    return replace(binding, value=VarRef(name=raw_name, span=span))


def _binding_from_field(field: GraphicsFieldBinding) -> GraphicsBinding | None:
    """Project one parser record-field binding onto the public binding shape."""
    if field.kind == "none":
        return None
    normalized = field.normalized_payload if field.normalized_payload is not None else (field.payload or "")
    display_payload = normalized.rstrip()
    if not display_payload:
        return None
    span = field.position_map.span(0, len(display_payload)) if field.position_map is not None else field.span
    value = {"var_name": display_payload, "span": span} if field.kind == "var" else field.parsed_value
    return GraphicsBinding(
        kind=field.kind,
        raw_text=display_payload,
        value=value,
        span=span,
        stored_value=field.stored_value,
        declared_length=field.declared_length,
        separator=field.separator,
        payload=field.payload,
        payload_bytes=field.payload_bytes,
        effective_text=field.effective_text,
        expected_datatype=field.expected_datatype,
        parsed_value=field.parsed_value,
        conversion=field.conversion or "none",
        normalized_payload=field.normalized_payload,
        position_map=field.position_map,
    )


def _iter_record_bindings(model: GraphicsModel) -> Iterator[GraphicsFieldBinding]:
    """Yield every binding field inside the records the parser models."""
    for history in model.history_graphs:
        yield history.enable
        for curve in history.curves:
            yield curve.variable
            yield curve.journal_node
            yield curve.journal_name
            yield curve.journal_tag
            yield from curve.colour_bindings
    for bar in model.bar_graphs:
        yield bar.enable
    for selector in model.string_selectors:
        yield selector.enable
        yield selector.integer_selector
        yield selector.display_colour_binding
    for display in model.picture_display_records:
        for binding in (
            display.enable,
            display.integer_index_binding,
            display.display_colour_binding,
            display.zoom_binding,
        ):
            if binding is not None:
                yield binding
        table = display.picture_table
        if table is None:
            continue
        for entry in table.entries:
            if entry.target.binding is not None:
                yield entry.target.binding
        if table.default_picture.binding is not None:
            yield table.default_picture.binding


def _binding_key(binding: GraphicsBinding) -> tuple[str, int | None, int | None, str]:
    span = binding.span
    return (
        binding.kind,
        span.start if span is not None else None,
        span.end if span is not None else None,
        binding.raw_text,
    )


def _collect_bindings(model: GraphicsModel) -> tuple[tuple[GraphicsBinding, ...], tuple[GraphicsBinding, ...]]:
    authoritative: list[GraphicsBinding] = []
    seen: set[tuple[str, int | None, int | None, str]] = set()
    for binding in model.bindings:
        key = _binding_key(binding)
        if key in seen:
            continue
        seen.add(key)
        authoritative.append(binding)
    for field in _iter_record_bindings(model):
        binding = _binding_from_field(field)
        if binding is None:
            continue
        key = _binding_key(binding)
        if key in seen:
            continue
        seen.add(key)
        authoritative.append(binding)
    uncertain: list[GraphicsBinding] = []
    for binding in model.inspection_bindings:
        key = _binding_key(binding)
        if key in seen:
            continue
        seen.add(key)
        uncertain.append(binding)
    return tuple(authoritative), tuple(uncertain)


def _binding_messages(
    bindings: tuple[GraphicsBinding, ...], uncertain: tuple[GraphicsBinding, ...]
) -> list[GraphicsMessage]:
    messages: list[GraphicsMessage] = []
    for binding in bindings:
        if binding.kind != "lit" or binding.expected_datatype is None or binding.parsed_value is not None:
            continue
        span = binding.span
        messages.append(
            GraphicsMessage(
                severity="warning",
                message=f"Graphics literal {binding.raw_text!r} could not be parsed as {binding.expected_datatype}",
                line=span.line if span is not None else 1,
                column=span.column if span is not None else 1,
                length=len(binding.raw_text),
            )
        )
    if uncertain:
        first = uncertain[0]
        span = first.span
        messages.append(
            GraphicsMessage(
                severity="warning",
                message=(
                    f"Graphics companion contains {len(uncertain)} binding(s) outside modelled records; "
                    "they were not verified"
                ),
                line=span.line if span is not None else 1,
                column=span.column if span is not None else 1,
                length=1,
            )
        )
    return messages


def _composite_record(record: ParserGraphicsCompositeRecord) -> GraphicsCompositeRecord:
    return GraphicsCompositeRecord(
        record_index=record.record_index,
        record_start_line=record.start_line,
        record_end_line=record.end_line,
        family_code=record.family_code,
    )


def validate_graphics_model(model: GraphicsModel, file_path: Path) -> GraphicsValidationResult:
    """Convert a parser graphics model into the SattLint view.

    The conversion keeps the parser's order and messages, then verifies literal
    PictureDisplay asset paths against the workspace that contains ``file_path``.
    """
    messages = [
        GraphicsMessage(
            severity=message.severity,
            message=message.message,
            line=message.line,
            column=message.column,
            length=message.length,
        )
        for message in model.messages
    ]
    picture_display_records = tuple(_picture_display_record(record) for record in model.picture_display_records)
    for record in picture_display_records:
        for path_row in record.path_rows:
            if path_row.kind != "literal":
                continue
            asset_message = _validate_literal_path(
                file_path,
                path_row.raw_text,
                line=path_row.span.line,
                column=path_row.span.column,
            )
            if asset_message is not None:
                messages.append(asset_message)

    authoritative, uncertain = _collect_bindings(model)
    normalized_bindings = tuple(_graphics_binding(binding) for binding in authoritative)
    normalized_uncertain = tuple(_graphics_binding(binding) for binding in uncertain)
    messages.extend(_binding_messages(normalized_bindings, normalized_uncertain))

    return GraphicsValidationResult(
        messages=tuple(messages),
        bindings=normalized_bindings,
        composite_records=tuple(_composite_record(record) for record in model.composite_records),
        picture_display_records=picture_display_records,
        uncertain_bindings=normalized_uncertain,
    )


def validate_graphics_text(text: str, file_path: Path) -> GraphicsValidationResult:
    return validate_graphics_model(parse_graphics_text(text), file_path)


def validate_graphics_file(file_path: Path) -> GraphicsValidationResult:
    return validate_graphics_model(parse_graphics_file(file_path), file_path)

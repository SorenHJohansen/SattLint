from __future__ import annotations

from sattlint.parser_api import RecordField, RecordGraph, ScalarDatatype, Variable


def _field_def(
    record_graph: RecordGraph,
    record_type: str,
    field_name: str,
    library: str | None,
) -> tuple[RecordField, str | None] | None:
    """Resolve one field and report the library that declares the record."""
    resolution = record_graph.lookup_field(record_type, field_name, library=library)
    if not resolution.resolved or resolution.field is None or resolution.record is None:
        return None
    return resolution.field, resolution.record.owner.library


def resolve_leaf_datatype(
    record_graph: RecordGraph,
    root_var: Variable,
    field_segments: list[str],
    *,
    library: str | None = None,
) -> ScalarDatatype | str | None:
    """Walk a reference down to its leaf datatype through the parser record graph."""
    current_type: ScalarDatatype | str = root_var.datatype
    field_library = library
    for field in field_segments:
        if isinstance(current_type, ScalarDatatype):
            return None
        resolved = _field_def(record_graph, str(current_type), field, field_library)
        if resolved is None:
            return None
        field_def, field_library = resolved
        current_type = field_def.datatype
    return current_type


def resolve_record_datatype(
    record_graph: RecordGraph,
    root_datatype: ScalarDatatype | str | None,
    field_segments: list[str],
    *,
    library: str | None = None,
) -> str | None:
    """Walk a reference down to the record that contains its leaf field."""
    current_type: ScalarDatatype | str | None = root_datatype
    field_library = library
    for field in field_segments:
        if isinstance(current_type, ScalarDatatype) or current_type is None:
            return None
        resolved = _field_def(record_graph, str(current_type), field, field_library)
        if resolved is None:
            return None
        field_def, field_library = resolved
        current_type = field_def.datatype

    if isinstance(current_type, ScalarDatatype) or current_type is None:
        return None
    return str(current_type)

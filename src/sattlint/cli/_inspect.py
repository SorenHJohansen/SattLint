"""Read-only ``sattlint inspect`` commands.

Each subcommand loads one configured target through the production project
loader and returns typed records from the loaded parser project's resolved
index. Nothing here runs an analyzer, changes source files, or stores a run.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

from ..application.inspect import (
    InspectMappingRecord,
    InspectModuleRecord,
    InspectTarget,
    collect_inspect_facts,
    definition_canonical_path,
    find_calls,
    find_definitions,
    find_references,
    load_inspect_target,
)
from ..config.types import ConfigDict
from ..core import profiling as profiling_module
from ..core.instrumentation import (
    Instrumentation,
    PipelineStage,
    instrumentation_session,
    record_counter_stage_timings,
    track_stage,
)
from ..parser_api import ProjectLoadError, ResolvedCall, ResolvedDefinition, ResolvedReference
from ..project.parser_adapter import CircularDependencyError
from ..project.support import TargetLoadError
from ..utils.casefolding import identifier_key
from ..utils.terminal_text import sanitize_terminal_label as _label
from ._output import SCHEMA_VERSION, CliError, emit_json, emit_ndjson, emit_text, output_path
from ._payloads import (
    InspectCallParameterPayload,
    InspectCallPayload,
    InspectMappingPayload,
    InspectModulePayload,
    InspectPayload,
    InspectReferencePayload,
    InspectSymbolPayload,
)
from ._project import (
    apply_target_filter,
    drain_config_warnings,
    effective_project_config,
    resolve_project_file,
)


@dataclass(frozen=True, slots=True)
class _InspectOptions:
    output_format: str
    output: Path | None
    quiet: bool


def _output_options(args: argparse.Namespace) -> _InspectOptions:
    return _InspectOptions(
        output_format=str(args.format or "text"),
        output=output_path(args.output),
        quiet=bool(args.quiet),
    )


def run_inspect(args: argparse.Namespace) -> int:
    """Dispatch one inspect subcommand."""
    options = _output_options(args)
    project = resolve_project_file(args.project)
    if options.quiet:
        drain_config_warnings()
    cfg = effective_project_config(project, quiet=options.quiet)
    filtered_cfg = apply_target_filter(cfg, (str(args.target),))
    selected_target = _selected_target_name(filtered_cfg)
    command = str(args.inspect_command)
    with instrumentation_session() as instrumentation:
        try:
            with track_stage(PipelineStage.LOAD):
                target = load_inspect_target(
                    filtered_cfg,
                    selected_target,
                    refresh_ast=bool(args.refresh_ast),
                )
        except (TargetLoadError, ProjectLoadError, CircularDependencyError) as exc:
            raise CliError(str(exc), code="target_load_failed", exit_code=2) from exc

        if command == "symbol":
            result = _run_symbol(args, options, str(project.path), selected_target, target)
        elif command == "references":
            result = _run_references(args, options, str(project.path), selected_target, target)
        elif command == "calls":
            result = _run_calls(args, options, str(project.path), selected_target, target)
        elif command == "modules":
            result = _run_modules(args, options, str(project.path), selected_target, target)
        elif command == "mappings":
            result = _run_mappings(args, options, str(project.path), selected_target, target)
        else:
            raise CliError(f"Unknown inspect command: {command}", code="usage_error", exit_code=2)
        _emit_inspect_profile(instrumentation, target_name=selected_target, command=command)
        return result


def _emit_inspect_profile(instrumentation: Instrumentation, *, target_name: str, command: str) -> None:
    record_counter_stage_timings()
    measurement = instrumentation.snapshot()
    payload: dict[str, object] = {"command": f"inspect {command}", **measurement.to_payload()}
    profiling_module.create_profiler().emit(
        operation="inspect",
        target_name=target_name,
        duration_ms=instrumentation.elapsed_ms,
        success=True,
        payload=payload,
    )


def _selected_target_name(cfg: ConfigDict) -> str:
    configured = cfg.get("analyzed_programs_and_libraries", [])
    for value in configured:
        text = str(value).strip()
        if text:
            return text
    raise CliError("No analysis targets are configured.", code="no_targets", exit_code=2)


def _run_symbol(
    args: argparse.Namespace,
    options: _InspectOptions,
    project_path: str,
    target_name: str,
    target: InspectTarget,
) -> int:
    query = str(args.name).strip()
    with track_stage(PipelineStage.QUERY):
        definitions = find_definitions(target, query)
        if not definitions:
            raise CliError(
                f"No symbol matched {query!r} in target {target_name!r}.",
                code="symbol_not_found",
                exit_code=2,
                details={"query": query, "target": target_name},
            )
        limit = _limit(args)
        selected = definitions if limit is None else definitions[:limit]
        records = [_symbol_payload(definition) for definition in selected]
        payload: InspectPayload[InspectSymbolPayload] = {
            "schema_version": SCHEMA_VERSION,
            "command": "inspect symbol",
            "project": project_path,
            "target": target_name,
            "query": query,
            "count": len(records),
            "records": records,
        }
    _emit_inspect(options, payload=payload, records=records, text_lines=_symbol_text(payload))
    return 0


def _run_references(
    args: argparse.Namespace,
    options: _InspectOptions,
    project_path: str,
    target_name: str,
    target: InspectTarget,
) -> int:
    query = str(args.name).strip()
    with track_stage(PipelineStage.QUERY):
        definitions = find_definitions(target, query, limit=1)
        if not definitions:
            raise CliError(
                f"No symbol matched {query!r} in target {target_name!r}.",
                code="symbol_not_found",
                exit_code=2,
                details={"query": query, "target": target_name},
            )
        definition = definitions[0]
        references = find_references(target, definition, limit=_limit(args))
        records = [_reference_payload(definition, reference) for reference in references]
        payload: InspectPayload[InspectReferencePayload] = {
            "schema_version": SCHEMA_VERSION,
            "command": "inspect references",
            "project": project_path,
            "target": target_name,
            "query": query,
            "count": len(records),
            "records": records,
        }
    _emit_inspect(options, payload=payload, records=records, text_lines=_reference_text(payload))
    return 0


def _run_calls(
    args: argparse.Namespace,
    options: _InspectOptions,
    project_path: str,
    target_name: str,
    target: InspectTarget,
) -> int:
    query = str(args.name).strip()
    with track_stage(PipelineStage.QUERY):
        occurrences = find_calls(target, query, limit=_limit(args))
        records = [_call_payload(occurrence) for occurrence in occurrences]
        payload: InspectPayload[InspectCallPayload] = {
            "schema_version": SCHEMA_VERSION,
            "command": "inspect calls",
            "project": project_path,
            "target": target_name,
            "query": query,
            "count": len(records),
            "records": records,
        }
    _emit_inspect(options, payload=payload, records=records, text_lines=_call_text(payload))
    return 0


def _run_modules(
    args: argparse.Namespace,
    options: _InspectOptions,
    project_path: str,
    target_name: str,
    target: InspectTarget,
) -> int:
    with track_stage(PipelineStage.QUERY):
        facts = collect_inspect_facts(target)
        patterns = _module_patterns(args.module)
        modules = [record for record in facts.modules if _matches_any(record.module_path, patterns)]
        limit = _limit(args)
        if limit is not None:
            modules = modules[:limit]
        records = [_module_payload(record) for record in modules]
        payload: InspectPayload[InspectModulePayload] = {
            "schema_version": SCHEMA_VERSION,
            "command": "inspect modules",
            "project": project_path,
            "target": target_name,
            "count": len(records),
            "records": records,
        }
        if args.module:
            payload["module_filter"] = [str(value) for value in args.module]
    _emit_inspect(options, payload=payload, records=records, text_lines=_module_text(payload))
    return 0


def _run_mappings(
    args: argparse.Namespace,
    options: _InspectOptions,
    project_path: str,
    target_name: str,
    target: InspectTarget,
) -> int:
    with track_stage(PipelineStage.QUERY):
        facts = collect_inspect_facts(target)
        patterns = _module_patterns(args.module)
        mappings = [record for record in facts.mappings if _matches_any(record.module_path, patterns)]
        limit = _limit(args)
        if limit is not None:
            mappings = mappings[:limit]
        records = [_mapping_payload(record) for record in mappings]
        payload: InspectPayload[InspectMappingPayload] = {
            "schema_version": SCHEMA_VERSION,
            "command": "inspect mappings",
            "project": project_path,
            "target": target_name,
            "count": len(records),
            "records": records,
        }
        if args.module:
            payload["module_filter"] = [str(value) for value in args.module]
    _emit_inspect(options, payload=payload, records=records, text_lines=_mapping_text(payload))
    return 0


def _limit(args: argparse.Namespace) -> int | None:
    value = getattr(args, "limit", None)
    if value is None:
        return None
    return int(value)


def _symbol_payload(definition: ResolvedDefinition) -> InspectSymbolPayload:
    span = definition.span
    return {
        "canonical_path": definition_canonical_path(definition),
        "kind": _symbol_kind(definition.kind),
        "datatype": definition.datatype,
        "declaration_module_path": list(_module_path(definition)),
        "display_module_path": list(_module_path(definition)),
        "field_path": ".".join(definition.field_path) if definition.field_path else None,
        "source_file": definition.file,
        "source_library": definition.library,
        "line": None if span is None else span.line,
        "column": None if span is None else span.column,
        "initializer": _initializer_text(definition.initializer),
        "modifiers": list(definition.modifiers),
    }


def _module_path(definition: ResolvedDefinition) -> tuple[str, ...]:
    path = list(definition.module_path)
    if not any(segment.startswith("TypeDef:") for segment in path):
        return tuple(path)
    if len(path) > 1 and not path[0].startswith("TypeDef:"):
        path = path[1:]
    return tuple(segment.split(":", 1)[1] if segment.startswith("TypeDef:") else segment for segment in path)


def _symbol_kind(kind: object) -> str:
    name = str(kind)
    if name == "variable":
        return "local"
    if name == "datatype":
        return "record"
    return name


def _initializer_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return f'"{value}"'
    return str(value)


def _reference_payload(definition: ResolvedDefinition, reference: ResolvedReference) -> InspectReferencePayload:
    return {
        "canonical_path": definition_canonical_path(definition),
        "source_file": reference.file,
        "source_library": reference.library,
        "line": reference.line,
        "column": reference.column,
        "length": reference.length,
        "text": reference.text,
    }


def _call_payload(occurrence: ResolvedCall) -> InspectCallPayload:
    signature = occurrence.signature
    parameters: list[InspectCallParameterPayload] = [
        {
            "name": parameter.name,
            "datatype": parameter.datatype,
            "direction": parameter.direction,
        }
        for parameter in (() if signature is None else signature.parameters)
    ]
    return {
        "name": occurrence.name,
        "call_kind": occurrence.call_kind.value,
        "module_path": list(occurrence.module_path),
        "source_file": occurrence.file,
        "source_library": occurrence.library,
        "parameters": parameters,
    }


def _module_payload(record: InspectModuleRecord) -> InspectModulePayload:
    return {
        "module_path": list(record.module_path),
        "instance_name": record.instance_name,
        "kind": record.kind,
        "moduletype_name": record.moduletype_name,
        "moduletype_origin_file": record.moduletype_origin_file,
        "moduletype_origin_library": record.moduletype_origin_library,
        "source_file": record.source_file,
        "line": record.line,
        "column": record.column,
        "mappings": [_mapping_payload(mapping) for mapping in record.mappings],
    }


def _mapping_payload(record: InspectMappingRecord) -> InspectMappingPayload:
    return {
        "module_path": list(record.module_path),
        "instance_name": record.instance_name,
        "moduletype_name": record.moduletype_name,
        "source_file": record.source_file,
        "target": record.target,
        "source": record.source,
        "source_kind": record.source_kind,
        "source_literal": record.source_literal,
        "is_global": record.is_global,
        "is_duration": record.is_duration,
        "declared_datatype": record.declared_datatype,
        "source_datatype": record.source_datatype,
        "target_direction": record.target_direction,
        "line": record.line,
        "column": record.column,
    }


def _module_patterns(values: Iterable[str]) -> tuple[tuple[str, ...], ...]:
    patterns: list[tuple[str, ...]] = []
    for raw in values:
        normalized = raw.strip().replace("/", ".").removesuffix(".*").strip(".")
        segments = tuple(identifier_key(segment) for segment in normalized.split(".") if segment)
        if not segments:
            raise CliError(
                f"Module filter {raw!r} does not name a module path.",
                code="invalid_filter",
                exit_code=2,
                details={"filter": "module", "value": raw},
            )
        patterns.append(segments)
    return tuple(patterns)


def _matches_any(path: Sequence[str], patterns: tuple[tuple[str, ...], ...]) -> bool:
    if not patterns:
        return True
    path_keys = tuple(identifier_key(segment) for segment in path)
    return any(path_keys[: len(pattern)] == pattern for pattern in patterns)


def _emit_inspect(
    options: _InspectOptions,
    *,
    payload: Mapping[str, object],
    records: Sequence[Mapping[str, object]],
    text_lines: Iterable[str],
) -> None:
    with track_stage(PipelineStage.ARTIFACT_WRITE):
        if options.output_format == "json":
            emit_json(payload, output=options.output)
            return
        if options.output_format == "ndjson":
            envelope = {"record_type": "envelope", **payload}
            envelope.pop("records", None)
            record_lines = ({"record_type": "record", **record} for record in records)
            emit_ndjson(chain((envelope,), record_lines), output=options.output)
            return
        emit_text(text_lines, output=options.output)


def _symbol_text(payload: InspectPayload[InspectSymbolPayload]) -> list[str]:
    lines = [
        f"Project: {_label(payload['project'])}  Target: {_label(payload['target'])}  "
        f"Query: {_label(payload.get('query', ''))}  Records: {payload['count']}"
    ]
    for record in payload["records"]:
        location = _location(record["source_file"], record["line"], record["column"])
        datatype = "" if record["datatype"] is None else f"  {_label(record['datatype'])}"
        lines.append(f"  {_label(record['canonical_path'])}  [{_label(record['kind'])}]{datatype}  {_label(location)}")
    return lines


def _reference_text(payload: InspectPayload[InspectReferencePayload]) -> list[str]:
    lines = [
        f"Project: {_label(payload['project'])}  Target: {_label(payload['target'])}  "
        f"Query: {_label(payload.get('query', ''))}  Records: {payload['count']}"
    ]
    for record in payload["records"]:
        location = _location(record["source_file"], record["line"], record["column"])
        lines.append(f"  {_label(record['canonical_path'])}  {_label(location)}  {_label(record['text'])}")
    return lines


def _call_text(payload: InspectPayload[InspectCallPayload]) -> list[str]:
    lines = [
        f"Project: {_label(payload['project'])}  Target: {_label(payload['target'])}  "
        f"Query: {_label(payload.get('query', '') or '(all)')}  Records: {payload['count']}"
    ]
    for record in payload["records"]:
        module = ".".join(record["module_path"])
        location = _location(record["source_file"], None, None)
        parameters = ", ".join(
            f"{parameter['direction']} {parameter['name']}: {parameter['datatype']}"
            for parameter in record["parameters"]
        )
        lines.append(
            f"  {_label(record['name'])}  {_label(record['call_kind'])}  {_label(module)}  "
            f"{_label(location)}  ({_label(parameters)})"
        )
    return lines


def _module_text(payload: InspectPayload[InspectModulePayload]) -> list[str]:
    lines = [f"Project: {_label(payload['project'])}  Target: {_label(payload['target'])}  Records: {payload['count']}"]
    for record in payload["records"]:
        path = ".".join(record["module_path"])
        target_type = "" if record["moduletype_name"] is None else f" -> {record['moduletype_name']}"
        origin = ""
        if record["moduletype_origin_file"] or record["moduletype_origin_library"]:
            origin = f" ({record['moduletype_origin_library'] or '?'}:{record['moduletype_origin_file'] or '?'})"
        location = _location(record["source_file"], record["line"], record["column"])
        lines.append(
            f"  {_label(path)}  {_label(record['kind'])}{_label(target_type)}{_label(origin)}  {_label(location)}"
        )
    return lines


def _mapping_text(payload: InspectPayload[InspectMappingPayload]) -> list[str]:
    lines = [f"Project: {_label(payload['project'])}  Target: {_label(payload['target'])}  Records: {payload['count']}"]
    for record in payload["records"]:
        path = ".".join(record["module_path"])
        source = record["source"] or repr(record["source_literal"])
        if record["source_kind"] == "global":
            source = f"GLOBAL {source}"
        datatype = "" if record["declared_datatype"] is None else f"  {record['declared_datatype']}"
        location = _location(record["source_file"], record["line"], record["column"])
        lines.append(
            f"  {_label(path)}  {_label(record['target'])} => {_label(source)}  "
            f"[{_label(record['target_direction'])}]{_label(datatype)}  {_label(location)}"
        )
    return lines


def _location(file: str | None, line: int | None, column: int | None) -> str:
    text = "" if file is None else file
    if line is not None and line > 0:
        text = f"{text}:{line}" if text else f"line {line}"
        if column is not None and column > 0:
            text = f"{text}:{column}"
    return text


__all__ = ["run_inspect"]

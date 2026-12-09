"""Registered ``icf`` analyzer: validates every configured ``.icf`` file.

This is the first-class analyzer surface for ICF-configuration validation. It
runs once per analysis session (not per loaded target): it discovers all
``*.icf`` files under the configured ``icf_dir``, derives the referenced
programs from the parsed entries, and validates each program against the
entries that reference it. A file name is configuration, not program identity:
a channel configuration such as ``KaHCBSolvent.icf`` may reference several
programs and share its name with none of them.

Each referenced program is loaded once per session (reusing the in-memory
program when available, or via the project loader) and every
``ICFValidationIssue`` is mapped to an ``Issue`` in the ``icf.*`` kind
namespace.

The underlying validation machinery lives in :mod:`sattlint.analyzers.icf`
(:func:`validate_icf_entries_against_program`); this module only wraps it in the
registry ``run(context)`` contract and turns its findings into ``Issue``
objects.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from sattlint.parser_api import BasePicture, ModuleTypeDef, ProjectLoadError

from ...config.analysis import icf_byte_limit, icf_file_limit, icf_project_byte_limit
from ...config.types import ConfigDict
from ...models.project_graph import ProjectGraph, merge_project_basepicture, program_identity
from ...project.support import configured_icf_files, get_analyzed_targets
from ...reporting.icf_report import ICFEntry, ICFValidationIssue
from ...resolution.moduletype_index import build_moduletype_index
from ...resolution.type_graph import TypeGraph
from ...utils.casefolding import identifier_equal, identifier_key
from ..framework import AnalysisContext, Issue, ProgramAstBatchLoader, ProgramAstLoader, SimpleReport
from . import (
    ModulePathCache,
    new_module_path_cache,
    parse_icf_file,
    validate_icf_entries_without_program,
    validate_icf_file_context,
    validate_icf_program_entries,
)
from ._icf_file_io import IcfFileTooLargeError, extract_icf_sattline_ref, is_placeholder_icf_value

_REASON_TO_KIND: dict[str, str] = {
    "program mismatch": "icf.program_mismatch",
    "unresolved path": "icf.unresolved_path",
    "invalid field path": "icf.invalid_field_path",
    "reference case mismatch": "icf.reference_case_mismatch",
    "unit tag mismatch": "icf.unit_tag_mismatch",
    "group tag mismatch": "icf.group_tag_mismatch",
    "missing journal parameter fields": "icf.missing_journal_field",
    "unit structure drift": "icf.unit_structure_drift",
    "mixed ICF value prefix letters": "icf.value_prefix_inconsistency",
}

_KIND_FOR_LOAD_FAILURE = "icf.program_load_failed"
_KIND_FOR_OVERSIZED_FILE = "icf.file_too_large"


def _kind_for_reason(reason: str) -> str:
    return _REASON_TO_KIND.get(reason, "icf.issue")


def _issue_message(issue: ICFValidationIssue) -> str:
    location = f"{issue.entry.file_path.name}:{issue.entry.line_no}"
    if not issue.detail:
        return f"{location}: {issue.reason}"
    first_line = issue.detail.strip().splitlines()[0] if issue.detail.strip() else ""
    if not first_line:
        return f"{location}: {issue.reason}"
    return f"{location}: {issue.reason}: {first_line}"


def _issue_data(issue: ICFValidationIssue, program_name: str) -> dict[str, Any]:
    return {
        "program": program_name,
        "file": str(issue.entry.file_path),
        "line": issue.entry.line_no,
        "reason": issue.reason,
        "detail": issue.detail,
        "section": issue.entry.section,
        "key": issue.entry.key,
        "value": issue.entry.value,
        "site": f"{issue.entry.file_path.name}:{issue.entry.line_no}",
        "context": f"{issue.entry.key} = {issue.entry.value}",
    }


def _moduletype_index_for(graph: ProjectGraph) -> dict[str, list[ModuleTypeDef]] | None:
    """Every module type declared by a picture in the graph.

    The per-program ICF pass receives a graph whose pictures are the source of
    truth, so the candidate set walks those pictures rather than the graph's
    flat definition map.
    """
    return build_moduletype_index(
        None,
        graph,
        candidates=(moduletype for picture in graph.ast_by_name.values() for moduletype in picture.moduletype_defs),
        dedupe_artifacts=False,
    )


@dataclass
class _LoadedProgram:
    """One referenced program, loaded once per analysis session.

    ``type_graph`` and ``module_path_cache`` are filled lazily and reused by
    every file that references the program, so the record index is built once
    and a repeated module path is resolved once.
    """

    base_picture: BasePicture
    moduletype_index: dict[str, list[ModuleTypeDef]] | None
    unavailable_libraries: frozenset[str] = frozenset()
    type_graph: TypeGraph | None = None
    module_path_cache: ModulePathCache = field(default_factory=new_module_path_cache)


@dataclass(frozen=True)
class _ParsedIcfFile:
    """One parsed ICF file split by whether its programs are in scope."""

    path: Path
    entries: list[ICFEntry]
    in_scope: dict[str, list[ICFEntry]]
    out_of_scope: dict[str, list[ICFEntry]]

    @property
    def label(self) -> str:
        """The program a file-level issue is attributed to."""
        if self.in_scope:
            return next(iter(self.in_scope))
        if self.out_of_scope:
            return next(iter(self.out_of_scope))
        return self.path.stem


def _in_scope_program_keys(config: ConfigDict) -> frozenset[str]:
    """The folded names of the units configured as analysis targets."""
    return frozenset(identifier_key(name) for name in get_analyzed_targets(config))


def _partition_icf_entries(
    entries: list[ICFEntry],
    in_scope: frozenset[str],
) -> tuple[dict[str, list[ICFEntry]], dict[str, list[ICFEntry]]]:
    """Group parsed entries by referenced program and by scope.

    The program a file validates against comes from the entry values, never
    from the file name. Entries with no parseable ``Program:Path`` reference
    validate nothing, so they belong to no group and produce no finding.
    """
    grouped: dict[str, list[ICFEntry]] = {}
    out_of_scope: dict[str, list[ICFEntry]] = {}
    display_names: dict[str, str] = {}
    for entry in entries:
        if is_placeholder_icf_value(entry.value):
            continue
        program, path = extract_icf_sattline_ref(entry.value)
        if program is None or path is None:
            continue
        key = identifier_key(program)
        display_names.setdefault(key, program)
        target = grouped if key in in_scope else out_of_scope
        target.setdefault(key, []).append(entry)
    return (
        {display_names[key]: program_entries for key, program_entries in grouped.items()},
        {display_names[key]: program_entries for key, program_entries in out_of_scope.items()},
    )


def _load_referenced_program(
    program_name: str,
    config: ConfigDict,
    *,
    base_picture: BasePicture | None,
    program_ast_loader: ProgramAstLoader | None,
    program_cache: dict[str, _LoadedProgram],
) -> tuple[_LoadedProgram | None, Exception | None]:
    key = identifier_key(program_name)
    cached = program_cache.get(key)
    if cached is not None:
        return cached, None

    # ``header.name`` is the literal ``BasePicture`` keyword, so the loaded
    # program's own name is the only usable identity here.
    if base_picture is not None and identifier_equal(program_identity(base_picture), key):
        loaded = _LoadedProgram(base_picture=base_picture, moduletype_index=None)
    elif program_ast_loader is None:
        return None, RuntimeError(
            "the batch load did not provide this program and no single-program loader is available"
        )
    else:
        try:
            program_bp, graph = program_ast_loader(config, program_name)
        except (OSError, RuntimeError, ValueError, ProjectLoadError) as exc:
            return None, exc
        loaded = _LoadedProgram(
            base_picture=merge_project_basepicture(program_bp, graph),
            moduletype_index=_moduletype_index_for(graph),
            unavailable_libraries=frozenset(graph.diagnostics.unavailable_libraries),
        )

    program_cache[key] = loaded
    return loaded, None


def _validate_icf_program(
    icf_file: Path,
    program_name: str,
    entries: list[ICFEntry],
    config: ConfigDict,
    *,
    base_picture: BasePicture | None,
    debug: bool,
    program_ast_loader: ProgramAstLoader | None,
    program_cache: dict[str, _LoadedProgram],
) -> list[Issue]:
    loaded, load_error = _load_referenced_program(
        program_name,
        config,
        base_picture=base_picture,
        program_ast_loader=program_ast_loader,
        program_cache=program_cache,
    )
    if loaded is None:
        detail = str(load_error)
        return [
            Issue(
                kind=_KIND_FOR_LOAD_FAILURE,
                message=f"{icf_file.name}: could not load program {program_name!r}: {detail}",
                module_path=[program_name],
                data={
                    "program": program_name,
                    "file": str(icf_file),
                    "detail": detail,
                    "site": str(icf_file),
                    "context": detail,
                },
            )
        ]

    if loaded.type_graph is None:
        loaded.type_graph = TypeGraph.from_basepicture(loaded.base_picture)

    report = validate_icf_program_entries(
        loaded.base_picture,
        entries,
        expected_program=program_name,
        debug=debug,
        moduletype_index=loaded.moduletype_index,
        unavailable_libraries=loaded.unavailable_libraries,
        path_cache=loaded.module_path_cache,
        type_graph=loaded.type_graph,
    )
    return [_issue_for_program(issue, program_name) for issue in report.issues]


def _issue_for_program(issue: ICFValidationIssue, program_name: str) -> Issue:
    return Issue(
        kind=_kind_for_reason(issue.reason),
        message=_issue_message(issue),
        module_path=[program_name],
        data=_issue_data(issue, program_name),
    )


def _issue_label(issue: ICFValidationIssue, fallback: str) -> str:
    """The program an entry names, so a file-level issue lands on its own line."""
    program, _path = extract_icf_sattline_ref(issue.entry.value)
    return program or fallback


def _referenced_program_names(file_entries: list[_ParsedIcfFile]) -> list[str]:
    """Every in-scope program the configured files reference, in first-seen order."""
    seen: set[str] = set()
    names: list[str] = []
    for parsed in file_entries:
        for program_name in parsed.in_scope:
            key = identifier_key(program_name)
            if key in seen:
                continue
            seen.add(key)
            names.append(program_name)
    return names


def _preload_referenced_programs(
    program_names: list[str],
    config: ConfigDict,
    *,
    base_picture: BasePicture | None,
    program_ast_batch_loader: ProgramAstBatchLoader | None,
    program_cache: dict[str, _LoadedProgram],
) -> None:
    """Load all referenced programs in one pass when a batch loader is available.

    A per-program load parses the shared dependency closure again for every
    referenced program, which dominated ICF analysis time. The batch loader
    parses that closure once and returns one graph for every program.
    """
    if program_ast_batch_loader is None:
        return
    pending = [
        name
        for name in program_names
        if identifier_key(name) not in program_cache
        and (base_picture is None or not identifier_equal(program_identity(base_picture), name))
    ]
    if not pending:
        return
    try:
        program_pictures, graph = program_ast_batch_loader(config, pending)
    except (OSError, RuntimeError, ValueError, ProjectLoadError):
        # A failed batch falls back to the per-program loader, which reports
        # the failure against the program it concerns.
        return
    moduletype_index = _moduletype_index_for(graph)
    for program_name, program_bp in program_pictures.items():
        program_cache[identifier_key(program_name)] = _LoadedProgram(
            base_picture=merge_project_basepicture(program_bp, graph),
            moduletype_index=moduletype_index,
            unavailable_libraries=frozenset(graph.diagnostics.unavailable_libraries),
        )


def _oversized_file_issue(icf_file: Path, exc: IcfFileTooLargeError) -> Issue:
    return Issue(
        kind=_KIND_FOR_OVERSIZED_FILE,
        message=str(exc),
        module_path=[icf_file.name],
        data={
            "file": str(icf_file),
            "observed_bytes": exc.observed_bytes,
            "limit": exc.limit,
            "site": str(icf_file),
            "context": f"{icf_file.name} exceeds the configured ICF byte limit",
        },
    )


def _icf_count_issue(icf_dir: Path, *, file_count: int, limit: int) -> Issue:
    """One finding for a file count above the run's ICF file cap."""
    return Issue(
        kind=_KIND_FOR_OVERSIZED_FILE,
        message=(
            f"ICF input in {icf_dir} has {file_count} files, above [analysis].icf_file_limit of {limit} files. "
            "Raise the limit or exclude ICF files."
        ),
        module_path=[icf_dir.name or "ICF configuration"],
        data={
            "directory": str(icf_dir),
            "file_count": file_count,
            "limit": limit,
            "scope": "file_count",
        },
    )


def _icf_total_issue(icf_dir: Path, *, total_bytes: int, file_count: int, limit: int) -> Issue:
    """One finding for an aggregate ICF size above the run's ICF budget."""
    return Issue(
        kind=_KIND_FOR_OVERSIZED_FILE,
        message=(
            f"ICF input in {icf_dir} is {total_bytes} bytes across {file_count} files, above "
            f"[analysis].icf_project_byte_limit of {limit} bytes. Raise the limit or exclude ICF files."
        ),
        module_path=[icf_dir.name or "ICF configuration"],
        data={
            "directory": str(icf_dir),
            "total_bytes": total_bytes,
            "file_count": file_count,
            "limit": limit,
            "scope": "total_bytes",
        },
    )


def analyze_icf_configuration(
    base_picture: BasePicture | None,
    *,
    config: ConfigDict | None = None,
    debug: bool = False,
    program_ast_loader: ProgramAstLoader | None = None,
    program_ast_batch_loader: ProgramAstBatchLoader | None = None,
) -> SimpleReport:
    """Validate every program referenced by the configured ``.icf`` files.

    ``base_picture`` is optional; when it matches one of the referenced
    programs the already-loaded AST is reused instead of re-loading it.
    ``program_ast_loader`` loads a single referenced program.
    ``program_ast_batch_loader`` loads them all in one parser pass, which is
    what keeps a run with many referenced programs from parsing their shared
    dependency closure once per program; the analyzer layer never imports the
    project package. The analyzer is delivered as a once-per-session whole-run
    check.

    Only programs listed in ``analyzed_programs_and_libraries`` are loaded and
    resolved. A line that references any other program is out of scope: it is
    never loaded, but its unit tag, group tag, journal wiring, and value prefix
    are still checked because those do not need the program's AST.
    """
    if config is None:
        return SimpleReport(name="ICF configuration", issues=[])

    icf_dir, icf_files = configured_icf_files(config)
    if not icf_files:
        return SimpleReport(name="ICF configuration", issues=[])

    limit = icf_byte_limit(config)
    issues: list[Issue] = []

    # A single file keeps the per-file finding it always had. Counting and
    # summing only the files inside that per-file limit bounds the aggregate
    # separately, so many capped files cannot exhaust memory together.
    file_cap = icf_file_limit(config)
    if len(icf_files) > file_cap:
        directory = icf_dir if icf_dir is not None else Path(".")
        issues.append(_icf_count_issue(directory, file_count=len(icf_files), limit=file_cap))
        return SimpleReport(name="ICF configuration", issues=issues)

    budget = icf_project_byte_limit(config)
    candidates: list[Path] = []
    total_bytes = 0
    for icf_file in icf_files:
        try:
            observed_bytes = icf_file.stat().st_size
        except OSError:
            # The parse reports an unreadable file with its own error.
            candidates.append(icf_file)
            continue
        if observed_bytes > limit:
            # One oversized file must not hide the findings in the other
            # configured files.
            issues.append(
                _oversized_file_issue(
                    icf_file, IcfFileTooLargeError(icf_file, observed_bytes=observed_bytes, limit=limit)
                )
            )
            continue
        candidates.append(icf_file)
        total_bytes += observed_bytes

    if total_bytes > budget:
        directory = icf_dir if icf_dir is not None else Path(".")
        issues.append(_icf_total_issue(directory, total_bytes=total_bytes, file_count=len(candidates), limit=budget))
        return SimpleReport(name="ICF configuration", issues=issues)

    in_scope_keys = _in_scope_program_keys(config)
    parsed_files: list[_ParsedIcfFile] = []
    for icf_file in candidates:
        try:
            entries = parse_icf_file(icf_file, max_bytes=limit)
        except IcfFileTooLargeError as exc:
            # A file that grew after the stat pass keeps the per-file behavior.
            issues.append(_oversized_file_issue(icf_file, exc))
            continue
        in_scope, out_of_scope = _partition_icf_entries(entries, in_scope_keys)
        parsed_files.append(_ParsedIcfFile(icf_file, entries, in_scope, out_of_scope))

    if not parsed_files:
        return SimpleReport(name="ICF configuration", issues=issues)

    referenced_programs = _referenced_program_names(parsed_files)
    if referenced_programs and program_ast_loader is None and program_ast_batch_loader is None:
        raise RuntimeError("ICF analysis needs a program loader to load the programs an .icf file references.")

    program_cache: dict[str, _LoadedProgram] = {}
    _preload_referenced_programs(
        referenced_programs,
        config,
        base_picture=base_picture,
        program_ast_batch_loader=program_ast_batch_loader,
        program_cache=program_cache,
    )

    for parsed in parsed_files:
        # An out-of-scope program is never loaded, but the tag checks in its
        # lines do not need an AST, so they still run.
        for program_name, program_entries in parsed.out_of_scope.items():
            issues.extend(
                _issue_for_program(issue, program_name)
                for issue in validate_icf_entries_without_program(program_entries)
            )
        for program_name, program_entries in parsed.in_scope.items():
            issues.extend(
                _validate_icf_program(
                    parsed.path,
                    program_name,
                    program_entries,
                    config,
                    base_picture=base_picture,
                    debug=debug,
                    program_ast_loader=program_ast_loader,
                    program_cache=program_cache,
                )
            )
        # Journal completeness and value-prefix consistency describe the file,
        # so they are evaluated once over every line, in scope or not.
        issues.extend(
            _issue_for_program(issue, _issue_label(issue, parsed.label))
            for issue in validate_icf_file_context(parsed.entries)
        )
    return SimpleReport(name="ICF configuration", issues=issues)


def run(context: AnalysisContext) -> SimpleReport:
    """Run the analyzer from the registry's single context contract."""
    return analyze_icf_configuration(
        context.base_picture,
        config=cast(ConfigDict | None, context.config),
        debug=context.debug,
        program_ast_loader=context.program_ast_loader,
        program_ast_batch_loader=context.program_ast_batch_loader,
    )


__all__ = ["analyze_icf_configuration", "run"]

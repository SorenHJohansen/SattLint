# pyright: reportPrivateUsage=false
"""Parser-backed project loading adapter.

This module is the bridge between ``sattline-parser`` and the SattLint
``ProjectGraph`` analysis state the application layer expects. It holds no
SattLine resolution logic of its own: file discovery, per-artifact
draft/official fallback, dependency recursion, and program parsing are
delegated to ``sattline_parser.project`` (``SattLineProject`` /
``ProjectLookup`` / ``read_dependency_names``).

SattLint owns the per-program work the parser does not: diagnostic policy,
graphics companion attachment, and failure records. The application seams
(``load_project``, reverse-library consumers, ``load_program_ast``) call this
adapter through ``build_parser_binding`` + ``load_parser_project`` +
``attach_parser_project`` + ``build_project_analysis``. The loaded parser
project is attached directly as the primary model; no program-by-program
translation or mirrored registry is built.

Known behaviour approximations:

* ``SattLineProject.load`` is all or nothing: the parser returns a complete
  declared closure or raises a ``ProjectLoadError`` subclass. A target that
  cannot load is recorded as a graph failure at the load seam, never as a
  partial closure. ``load_parser_projects`` uses the parser's ``load_many``
  only when the complete batch cannot exist, and keeps every target that does.
* The parser resolves a program's graph and ``.g``/``.y`` companion. SattLint
  consumes the parsed ``GraphicsModel`` through ``attach_graphics_companion``
  and owns only the workspace asset checks, correlation, and notice wording.
* ``binding.parser_cache_dir`` enables the parser's own per-file lookup and AST
  caches. The parser refuses a directory it cannot prove is private to the
  user and falls back to an in-memory load, so the cache is an optimization,
  never a correctness dependency.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from time import perf_counter
from types import MappingProxyType
from typing import TypeIs

from sattlint.parser_api import (
    DependencyCycleError,
    Diagnostic,
    DiagnosticCode,
    LoadMode,
    LoadValidation,
    ModuleTypeCycleError,
    ProjectLoadError,
    ProjectLoadSession,
    ProjectLookup,
    SattLineProgram,
    SattLineProject,
    SourceSnapshot,
    TargetLoadResult,
)
from sattlint.parser_api import read_dependency_names as parser_read_dependency_names

from ..config.string_capacities import STANDARD_STRING_CAPACITIES, StringCapacities
from ..core.instrumentation import record_parser_load_stats, record_sidecar_read, track_stage
from ..core.syntax import CodeMode
from ..graphics.graphics_helpers import attach_graphics_companion
from ..models.load_diagnostics import SuppressedParserDiagnostic
from ..models.measurements import PipelineStage
from ..models.project_graph import ProjectFailure, ProjectGraph
from ..utils.casefolding import unit_equal, unit_key
from ..validation.policy import error_for, notice_for
from .loading_support import (
    project_failure as _project_failure,
)
from .loading_support import (
    record_project_warning as _record_project_warning,
)

LoadStageTimingSink = Callable[[str, str, float], None]

_PARSER_CLI_OWNER = "parser CLI"
_MAX_DEFAULT_PARSER_WORKERS = 8


def _default_parser_workers() -> int:
    """Return the default parser worker count for real project closures.

    Parsing is the dominant project-load cost, and the parser scales a real
    closure across processes once its planned body count exceeds one. Eight
    workers measured best on a 12-thread host; the parser falls back to serial
    parsing for single-body closures and when a nested pool is not allowed.
    """
    return max(1, min(_MAX_DEFAULT_PARSER_WORKERS, os.cpu_count() or 1))


@dataclass(frozen=True)
class SuppressedDiagnosticOwner:
    """Who owns a parser diagnostic that SattLint accepts without failing.

    ``producing_path`` names the SattLint module that constructs the equivalent
    finding. When it is ``None`` the owner is the parser CLI, which validates the
    source directly; SattLint counts the diagnostic instead of duplicating it.
    """

    owner: str
    reason: str
    # Reserved for a future analyzer-owned code: every current entry delegates
    # to the parser CLI, so the path stays absent.
    producing_path: str | None = None

    @property
    def delegated_to_parser_cli(self) -> bool:
        return self.producing_path is None


#: Parser rules SattLint deliberately does not enforce. A load returns a target's
#: complete declared closure or raises, so a missing library is not a load
#: condition. The parser can still report a name that no loaded file declares;
#: SattLint keeps that code out of the load result because the loaded closure
#: cannot prove the name is wrong, and the parser CLI owns the structural
#: diagnostic. Every suppressed diagnostic is counted on
#: ``ProjectGraph.diagnostics.suppressed_diagnostics`` so a run can state it
#: instead of reporting the target as fully analyzed.
#:
#: Every entry names its owner. A code whose owner is an analyzer must carry a
#: ``producing_path`` that constructs the finding; otherwise the owner is the
#: parser CLI. Do not add a code without an entry here and a corpus case.
_SUPPRESSED_DIAGNOSTIC_OWNERS: Mapping[DiagnosticCode, SuppressedDiagnosticOwner] = MappingProxyType(
    {
        DiagnosticCode.DUPLICATE_SIBLING_SUBMODULE: SuppressedDiagnosticOwner(
            owner=_PARSER_CLI_OWNER,
            reason=(
                "Inline module copies may share a role name with different date codes, so a "
                "duplicate sibling is not a SattLint finding; the parser CLI reports the structural duplicate."
            ),
        ),
        DiagnosticCode.UNDEFINED_VARIABLE: SuppressedDiagnosticOwner(
            owner=_PARSER_CLI_OWNER,
            reason=(
                "The parser CLI validates the language and reports the undefined name; SattLint only "
                "counts that the target loaded with it."
            ),
        ),
        DiagnosticCode.UNKNOWN_DATATYPE_NAME: SuppressedDiagnosticOwner(
            owner=_PARSER_CLI_OWNER,
            reason=(
                "A datatype can belong to a library outside the loaded closure; SattLint checks "
                "the field usage it can resolve and the parser CLI reports the unknown name."
            ),
        ),
        DiagnosticCode.UNKNOWN_MODULETYPE_NAME: SuppressedDiagnosticOwner(
            owner=_PARSER_CLI_OWNER,
            reason=(
                "A module type can sit outside the loaded closure; SattLint checks the usage it "
                "can resolve and the parser CLI reports the unknown name."
            ),
        ),
        DiagnosticCode.PARAMETER_MAPPING_TARGET_UNKNOWN: SuppressedDiagnosticOwner(
            owner=_PARSER_CLI_OWNER,
            reason=(
                "SattLint accepts an extra mapping target because the loaded module type may not "
                "declare every parameter; the parser CLI reports the unknown target."
            ),
        ),
    }
)

#: The suppressed codes as a set, derived from their owners so the two cannot drift.
_SUPPRESSED_DIAGNOSTIC_CODES = frozenset(_SUPPRESSED_DIAGNOSTIC_OWNERS)


def _project_memo_factory() -> dict[tuple[str, str, str], SattLineProject]:
    return {}


def _indexed_names_factory() -> set[str]:
    return set()


class CircularDependencyError(RuntimeError):
    """Exception raised when circular dependencies are detected."""

    def __init__(self, library: str, cycle_path: list[str], *, message: str | None = None):
        self.library = library
        self.cycle_path = cycle_path
        super().__init__(message or f"Circular dependency detected: {' -> '.join([*cycle_path, cycle_path[0]])}")


def record_missing_library(
    graph: ProjectGraph,
    *,
    name: str,
    mode: str,
    requester: str | None = None,
) -> None:
    if requester and not unit_equal(requester, name):
        message = f"Missing code file for dependency '{name}' referenced by '{requester}' ({mode})"
    else:
        message = f"Missing code file for '{name}' ({mode})"
    # A missing library is a load failure like any other: keep the typed record
    # beside the human message so consumers never have to parse the message.
    graph.diagnostics.record_unavailable_library(
        ProjectFailure(name=name, message=message, detail=f"code file is missing ({mode})")
    )


@dataclass(frozen=True)
class ParserProjectBinding:
    """SattLint-side runtime configuration consumed by the adapter.

    Carries the loader config plus the runtime sinks the loader shell binds
    (status updates, stage/graphics timing), keeping the adapter free of loader
    internals.
    """

    program_dir: Path | None
    other_lib_dirs: tuple[Path, ...]
    abb_lib_dir: Path | None
    mode: CodeMode
    debug_fn: Callable[[str], None] | None = None
    status_update_fn: Callable[[str], None] | None = None
    stage_timing_sink: LoadStageTimingSink | None = None
    graphics_timing_sink: Callable[[str, str, float], None] | None = None
    #: The project's configured string capacities. Load-time graphics path
    #: diagnostics infer string values, so they need the same capacities the
    #: analysis context carries.
    string_capacities: StringCapacities = STANDARD_STRING_CAPACITIES
    #: Where the parser may keep its own per-file lookup and AST caches. Enabling
    #: it makes a target stop re-parsing programs an earlier target in the same run
    #: already parsed. ``None`` keeps the load hermetic.
    parser_cache_dir: Path | None = None
    #: Whether the parser reads and parses graphics companions. Read-only
    #: inspection paths that never touch companion data can turn this off.
    load_graphics: bool = True
    #: SattLint never inspects distribution companion contents.
    load_distribution: bool = False
    #: Parser worker processes for planned bodies. The default uses the fast
    #: multi-process path, capped at eight workers; the parser keeps
    #: single-body closures and disallowed nested pools in-process.
    parser_workers: int = field(default_factory=_default_parser_workers)
    # Session-scoped adapter state, shared across every load/visit in one
    # binding lifetime. These are the analogues of the old loader shell's
    # ``_visited`` / ``_lib_by_name`` / status dedupe, and are excluded from
    # equality/repr so the frozen binding stays a value-like configuration.
    _project_memo: dict[tuple[str, str, str], SattLineProject] = field(
        default_factory=_project_memo_factory, compare=False, repr=False
    )
    _indexed_names: set[str] = field(default_factory=_indexed_names_factory, compare=False, repr=False)
    _lookup: ProjectLookup | None = field(default=None, compare=False, repr=False)
    _session: ProjectLoadSession | None = field(default=None, compare=False, repr=False)
    _last_status_message: str | None = field(default=None, compare=False, repr=False)

    @property
    def roots(self) -> tuple[Path, ...]:
        return tuple(path for path in (self.program_dir, *self.other_lib_dirs, self.abb_lib_dir) if path is not None)

    def parser_mode(self) -> LoadMode:
        return LoadMode(self.mode.value)

    @property
    def session(self) -> ProjectLoadSession | None:
        """The parser session shared by this binding's loads, when attached."""
        return self._session

    def new_lookup(self) -> ProjectLookup:
        # Reuse one lookup per binding: its per-root ``SourceIndex`` memo is
        # built lazily and would otherwise be re-created on every find call.
        session = self._session
        if session is not None:
            return session.lookup
        lookup = self._lookup
        if lookup is None:
            lookup = ProjectLookup(self.roots, self.parser_mode(), debug=self.debug_fn)
            object.__setattr__(self, "_lookup", lookup)
        return lookup


def _is_parser_binding(value: object) -> TypeIs[ParserProjectBinding]:
    return isinstance(value, ParserProjectBinding)


def record_project_parser_stats(project: SattLineProject) -> None:
    """Record one loaded project's parser counters and cache status."""
    info = project.cache_info
    reason = info.disabled_reason
    record_parser_load_stats(
        project.load_stats,
        cache_enabled=info.enabled,
        disabled_reason=None if reason is None else reason.value,
    )


def with_load_session(binding: ParserProjectBinding, session: ProjectLoadSession) -> ParserProjectBinding:
    """Return *binding* bound to *session* for parser and sidecar work."""
    if not _is_parser_binding(binding):
        return binding
    return replace(binding, _session=session)


def with_load_options(
    binding: ParserProjectBinding,
    *,
    load_graphics: bool | None = None,
    load_distribution: bool | None = None,
) -> ParserProjectBinding:
    """Return *binding* with companion-loading options adjusted."""
    if not _is_parser_binding(binding):
        # A test double may carry only the sink fields the loader reads.
        return binding
    resolved_graphics = binding.load_graphics if load_graphics is None else load_graphics
    resolved_distribution = binding.load_distribution if load_distribution is None else load_distribution
    if resolved_graphics == binding.load_graphics and resolved_distribution == binding.load_distribution:
        return binding
    return replace(
        binding,
        load_graphics=resolved_graphics,
        load_distribution=resolved_distribution,
    )


def load_parser_project(
    binding: ParserProjectBinding,
    targets: Sequence[str],
    *,
    validate: LoadValidation = LoadValidation.INVOKED,
) -> SattLineProject:
    """Load ``targets`` through the parser.

    ``binding.parser_cache_dir`` (when set) enables the parser's own per-file
    lookup and AST caches: a program a previous target already parsed is reused
    instead of parsed again, which is what keeps a multi-target run from parsing
    the shared dependency closure once per target. With no cache dir the load is
    fully in-memory and hermetic.

    Single-target loads are memoized per binding (keyed by unit identity,
    mode, and validation scope), the analogue of the old loader shell's
    ``_visited`` set:
    the same target visited again within one load (e.g. a reverse-library
    consumer reachable through two different dependency files) is resolved and
    parsed only once.
    """
    if len(targets) == 1:
        memo_key = (unit_key(targets[0]), binding.parser_mode().value, validate.value)
        memoized = binding._project_memo.get(memo_key)
        if memoized is not None:
            return memoized
        project = _load_project(binding, targets, validate=validate)
        binding._project_memo[memo_key] = project
        return project
    return _load_project(binding, targets, validate=validate)


@dataclass(frozen=True, slots=True)
class ParserProjectBatch:
    """One parser pass over a target and its reverse-consumer roots.

    The parser shares discovery, parsing, assembly, and AST ownership across
    every target in the pass. ``target_error`` keeps the SattLint cycle type so
    a target cycle still reaches callers as :class:`CircularDependencyError`,
    while every consumer keeps its own normalized failure record.
    """

    target_project: SattLineProject | None
    target_error: ProjectLoadError | CircularDependencyError | None
    consumer_results: tuple[tuple[str, TargetLoadResult], ...]


def load_parser_project_results(
    binding: ParserProjectBinding,
    targets: Sequence[str],
    *,
    validate: LoadValidation = LoadValidation.INVOKED,
) -> dict[str, TargetLoadResult]:
    """Load ``targets`` in one parser pass and return each raw target outcome.

    The caller consumes each successful target's project inside its own load
    instrumentation, so this seam does not record the shared parser load stats.
    ``load_parser_project``, ``load_parser_project_batch``, and
    ``load_parser_projects`` keep the ordinary single-pass stats recording.
    """
    with track_stage(PipelineStage.PARSER_LOAD):
        loaded = SattLineProject.load_many(
            roots=binding.roots,
            mode=binding.parser_mode(),
            targets=targets,
            debug=binding.debug_fn,
            session=binding._session,
            cache_dir=binding.parser_cache_dir if binding._session is None else None,
            validate=validate,
            workers=binding.parser_workers,
            load_graphics=binding.load_graphics,
            load_distribution=binding.load_distribution,
        )
        return loaded


def _load_parser_project_many(
    binding: ParserProjectBinding,
    targets: Sequence[str],
    *,
    validate: LoadValidation,
) -> dict[str, TargetLoadResult]:
    results = load_parser_project_results(binding, targets, validate=validate)
    for result in results.values():
        project = result.project
        if project is not None:
            record_project_parser_stats(project)
            break
    return results


def parser_project_from_result(result: TargetLoadResult) -> SattLineProject:
    """Return the loaded project for a raw target result or raise its failure.

    Parser cycle errors keep SattLint's :class:`CircularDependencyError` type,
    matching the single-target ``load_parser_project`` contract.
    """
    if result.project is not None:
        return result.project
    error = result.error or ProjectLoadError(result.target, "target was not loaded")
    cycle = _cycle_error_for(error)
    if cycle is not None:
        raise cycle
    raise error


def parser_project_batch_from_results(
    target_name: str,
    consumer_names: Sequence[str],
    raw_results: Mapping[str, TargetLoadResult],
) -> ParserProjectBatch:
    """Build a parser batch outcome from already loaded raw target results."""
    target_result = raw_results.get(target_name)
    if target_result is None:
        target_project: SattLineProject | None = None
        target_error: ProjectLoadError | CircularDependencyError | None = ProjectLoadError(
            target_name, "target was not loaded"
        )
    elif target_result.project is not None:
        target_project = target_result.project
        target_error = None
    else:
        target_project = None
        raw_error = target_result.error or ProjectLoadError(target_name, "target was not loaded")
        target_error = _cycle_error_for(raw_error) or raw_error
    consumer_results = tuple(
        (name, _normalized_consumer_result(name, raw_results.get(name)))
        for name in consumer_names
        if unit_key(name) != unit_key(target_name)
    )
    return ParserProjectBatch(
        target_project=target_project,
        target_error=target_error,
        consumer_results=consumer_results,
    )


def _normalized_consumer_result(target: str, result: TargetLoadResult | None) -> TargetLoadResult:
    """A consumer outcome with parser cycles in SattLint's display wording."""
    if result is None:
        return TargetLoadResult(target=target, error=ProjectLoadError(target, "target was not loaded"))
    if result.error is None:
        return result
    cycle = _cycle_error_for(result.error)
    if cycle is None:
        return result
    # Keep SattLint's wording for a cycle, which is what a target failure
    # record shows, instead of the parser's lowercase form.
    return TargetLoadResult(target=result.target, error=ProjectLoadError(result.target, str(cycle)))


def load_parser_projects(
    binding: ParserProjectBinding,
    targets: Sequence[str],
    *,
    validate: LoadValidation = LoadValidation.INVOKED,
) -> dict[str, TargetLoadResult]:
    """Load ``targets`` in one parser pass, keeping every target that succeeds.

    The parser shares discovery and parsing across the targets, so a dependency
    common to several of them is planned and parsed once. A target whose own
    closure fails reports that error instead of discarding the others, which is
    what keeps reverse-library consumers independent of each other.
    """
    results = _load_parser_project_many(binding, targets, validate=validate)
    for target, result in results.items():
        results[target] = _normalized_consumer_result(target, result)
    return results


def load_parser_project_batch(
    binding: ParserProjectBinding,
    target_name: str,
    consumer_names: Sequence[str],
    *,
    validate: LoadValidation = LoadValidation.INVOKED,
) -> ParserProjectBatch:
    """Load a target and its reverse consumers in one shared parser pass.

    The target keeps its own all-or-nothing result and cycle type. Every
    consumer is normalized independently, so one broken consumer cannot fail
    the target or another consumer, and a target failure leaves no consumer
    outcome for the caller to convert.
    """
    names = [target_name]
    seen = {unit_key(target_name)}
    for name in consumer_names:
        key = unit_key(name)
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    raw = _load_parser_project_many(binding, names, validate=validate)
    return parser_project_batch_from_results(target_name, consumer_names, raw)


def _cycle_error_for(error: ProjectLoadError) -> CircularDependencyError | None:
    if isinstance(error, ModuleTypeCycleError):
        return _circular_dependency_error(error.cycle, program=error.program, message=str(error))
    if isinstance(error, DependencyCycleError):
        return _circular_dependency_error(error.cycle, program=error.program)
    return None


def _load_project(
    binding: ParserProjectBinding,
    targets: Sequence[str],
    *,
    validate: LoadValidation,
) -> SattLineProject:
    try:
        with track_stage(PipelineStage.PARSER_LOAD):
            project = SattLineProject.load(
                roots=binding.roots,
                mode=binding.parser_mode(),
                targets=targets,
                debug=binding.debug_fn,
                session=binding._session,
                cache_dir=binding.parser_cache_dir if binding._session is None else None,
                validate=validate,
                workers=binding.parser_workers,
                load_graphics=binding.load_graphics,
                load_distribution=binding.load_distribution,
            )
        record_project_parser_stats(project)
        return project
    except ModuleTypeCycleError as exc:
        # A self-instantiating module type is not a dependency cycle, so keep
        # the parser's own explanation and only reuse the SattLint type.
        raise _circular_dependency_error(exc.cycle, program=exc.program, message=str(exc)) from exc
    except DependencyCycleError as exc:
        raise _circular_dependency_error(exc.cycle, program=exc.program) from exc


def _circular_dependency_error(
    cycle: Sequence[str], *, program: str = "?", message: str | None = None
) -> CircularDependencyError:
    """Translate a parser structural cycle into SattLint's cycle error.

    The parser reports the full cycle with the first node repeated at the end;
    ``CircularDependencyError`` stores the path without that repeat.
    """
    names = list(cycle)
    if len(names) > 1 and names[0] == names[-1]:
        names = names[:-1]
    if not names:
        names = [program]
    return CircularDependencyError(names[0], names, message=message)


def find_code_path(binding: ParserProjectBinding, name: str) -> Path | None:
    return binding.new_lookup().find_code(name)


def find_dependency_path(binding: ParserProjectBinding, name: str) -> Path | None:
    """Find the dependency sidecar that belongs to ``name``'s resolved body.

    A sidecar pairs with the body beside it and never crosses artifact families,
    so the lookup goes through the body. A name with no body has no sidecar.
    """
    lookup = binding.new_lookup()
    code_path = lookup.find_code(name)
    if code_path is None:
        return None
    return lookup.find_deps_beside(code_path, name)


def read_dependency_names(deps_path: Path) -> tuple[str, ...]:
    record_sidecar_read()
    return parser_read_dependency_names(deps_path)


def read_dependency_names_from_session(
    session: ProjectLoadSession | None,
    deps_path: Path,
) -> tuple[tuple[str, ...], SourceSnapshot | None]:
    """Read one sidecar's declared names and proof through the session cache."""
    if session is None:
        return read_dependency_names(deps_path), None
    declarations, snapshot = session.sidecar_cache.read_with_snapshot(deps_path)
    return declarations.spellings, snapshot


def attach_parser_project(graph: ProjectGraph, project: SattLineProject) -> None:
    """Attach a loaded parser project to the SattLint analysis state.

    The first loaded project becomes the state's primary model directly, with
    no copy and no translation. A later project (a reverse consumer or a
    consumer batch) is combined with the existing snapshot; the parser's
    ``combine`` keeps the first copy of every shared unit and shares AST nodes.
    """
    if not graph.project.programs():
        graph.project = project
        return
    graph.project = SattLineProject.combine((graph.project, project))


def build_project_analysis(
    project: SattLineProject,
    graph: ProjectGraph,
    *,
    binding: ParserProjectBinding,
    root_names: Sequence[str],
) -> None:
    """Build the SattLint analysis state for one loaded parser project.

    The parser project already owns discovery, parsing, validation diagnostics,
    and the loaded closure. SattLint applies only its own policy here: which
    parser diagnostics are fatal or suppressed, graphics companion attachment,
    per-program failure records, and missing-root records. Programs are visited
    in the parser's registry order, which is a valid post-order so dependencies
    are processed before their consumers.

    Units already accepted by this binding or by the state, and units already
    recorded as failed, are skipped rather than re-validated. A program whose
    validation or graphics attachment fails is recorded as a failure and hidden
    from the project view rather than removed from the parser's immutable
    snapshot.
    """
    cycles = project.cycles()
    if cycles:
        registry = project.programs()
        declared = [registry[step].name if step in registry else step for step in cycles[0]]
        raise _circular_dependency_error(declared)
    indexed_names = binding._indexed_names
    root_keys = frozenset(unit_key(name) for name in root_names)
    existing_keys = {unit_key(program.name) for program in graph.view.accepted_programs()}
    previous_project = graph.project
    previous_exclusions = graph._view_excluded_units
    processing_project = SattLineProject.combine((graph.project, project)) if graph.project.programs() else project
    pending_units = {
        unit_key(program.name)
        for program in project.programs().values()
        if unit_key(program.name) not in existing_keys and unit_key(program.name) not in graph.diagnostics.failures
    }
    # Graphics correlation builds semantic sessions while programs are being
    # processed. Keep the accumulated project visible, but hide programs from
    # this project that have not been accepted yet.
    graph.project = processing_project
    graph._view_excluded_units = frozenset(pending_units)
    try:
        for program in project.programs().values():
            key = unit_key(program.name)
            if key in existing_keys or key in indexed_names or key in graph.diagnostics.failures:
                continue
            if program.source_path is None:
                record_missing_library(
                    graph,
                    name=program.name,
                    mode=binding.mode.value,
                    requester=None,
                )
                pending_units.discard(key)
                graph._view_excluded_units = frozenset(pending_units)
                continue
            pending_units.discard(key)
            graph._view_excluded_units = frozenset(pending_units)
            _process_program(
                program,
                code_path=program.source_path,
                graph=graph,
                binding=binding,
                is_root=key in root_keys,
                indexed_names=indexed_names,
            )
    finally:
        graph.project = previous_project
        graph._view_excluded_units = previous_exclusions
    for name in root_names:
        key = unit_key(name)
        try:
            program = project.get(name)
        except KeyError:
            program = None
        if program is not None and program.source_path is not None and key not in graph.diagnostics.failures:
            continue
        if key in existing_keys or key in graph.diagnostics.unavailable_libraries or key in graph.diagnostics.failures:
            continue
        record_missing_library(
            graph,
            name=name,
            mode=binding.mode.value,
            requester=None,
        )


def _process_program(
    program: SattLineProgram,
    *,
    code_path: Path,
    graph: ProjectGraph,
    binding: ParserProjectBinding,
    is_root: bool,
    indexed_names: set[str],
) -> None:
    name = program.name
    key = unit_key(name)
    warnings_before = len(graph.diagnostics.warnings)
    status_enabled = binding.status_update_fn is not None
    try:
        if status_enabled:
            _emit_status(binding, f"Loading {name}: validating {code_path.name}")
        with track_stage(PipelineStage.VALIDATE):
            _apply_diagnostics(program, graph, is_root=is_root)
        if status_enabled:
            _emit_status(binding, f"Loading {name}: validation complete")
        indexed_names.add(key)
        if status_enabled:
            _emit_status(binding, f"Loading {name}: checking graphics companion")
            _emit_status(binding, f"Loading {name}: processing graphics companion")

        def _status_cb(msg: str) -> None:
            _emit_status(binding, f"Loading {name}: {msg}")

        graphics_ext = program.format.graphics_ext
        graphics_path = code_path.with_suffix(graphics_ext) if graphics_ext is not None else None
        graph.graphics_attachments[name] = attach_graphics_companion(
            program.code,
            graphics=program.graphics,
            companion_path=graphics_path,
            code_path=code_path,
            graph=graph,
            owner_name=name,
            capacities=binding.string_capacities,
            timing_sink=binding.graphics_timing_sink,
            status_callback=_status_cb if status_enabled else None,
        )
        if status_enabled:
            _emit_status(binding, f"Loading {name}: recording library")
        with track_stage(PipelineStage.INDEX):
            index_started_at = perf_counter()
            if binding.stage_timing_sink is not None:
                binding.stage_timing_sink(name, "index", perf_counter() - index_started_at)
    except Exception as ex:  # noqa: BLE001 - one failed program is recorded, never re-raised
        # Validation and graphics run after the name is committed to the
        # parser's snapshot, so a later failure must hide every trace of the
        # partial program; otherwise it looks loaded while its analysis state
        # is incomplete.
        graph.graphics_attachments.pop(name, None)
        indexed_names.discard(key)
        del graph.diagnostics.warnings[warnings_before:]
        graph.diagnostics.record_failure(_project_failure(name, ex))


def _apply_diagnostics(
    program: SattLineProgram,
    graph: ProjectGraph,
    *,
    is_root: bool,
) -> None:
    """Translate the parser's diagnostics into SattLint policy outcomes.

    A root program's first error is fatal; the same diagnostic on a dependency
    becomes a notice. Every parser diagnostic is final, because a project load
    returns a complete closure or raises.

    Suppressed codes and the target's own errors are counted per code as they
    are applied. Only the first root error decides the failure, but the counts
    keep every diagnostic the parser reported, so a report can state how much
    of a target the analyzers never saw instead of presenting it as clean.
    """
    first_error: Diagnostic | None = None
    for diagnostic in program.diagnostics:
        if diagnostic.code in _SUPPRESSED_DIAGNOSTIC_CODES:
            _count_diagnostic(graph.diagnostics.suppressed_diagnostics, diagnostic.code)
            _record_suppressed_detail(graph, program, diagnostic)
            continue
        notice = notice_for(diagnostic)
        if diagnostic.code is DiagnosticCode.DATECODE_CONFLICT:
            _record_project_warning(graph, program.name, notice)
            continue
        if is_root:
            _count_diagnostic(graph.diagnostics.root_diagnostics, diagnostic.code)
            if first_error is None:
                first_error = diagnostic
            continue
        _record_project_warning(graph, program.name, notice)

    if first_error is not None:
        raise error_for(first_error)


def _count_diagnostic(counts: dict[str, int], code: DiagnosticCode) -> None:
    """Count one parser diagnostic under its language name.

    The enum value is the parser's internal rule identifier; the name is the
    stable handle a report shows, and the value never appears in output.
    """
    key = code.name
    counts[key] = counts.get(key, 0) + 1


def _record_suppressed_detail(
    graph: ProjectGraph,
    program: SattLineProgram,
    diagnostic: Diagnostic,
) -> None:
    """Keep the site of one suppressed diagnostic for the opt-in report."""
    source_path = program.source_path
    span = diagnostic.span
    graph.diagnostics.record_suppressed_diagnostic(
        SuppressedParserDiagnostic(
            code=diagnostic.code.name,
            message=diagnostic.message,
            program=program.name,
            file=None if source_path is None else str(source_path),
            library=program.library or (None if source_path is None else source_path.parent.name),
            line=None if span is None else span.line,
            column=None if span is None else span.column,
        )
    )


def _emit_status(binding: ParserProjectBinding, message: str) -> None:
    if binding.status_update_fn is None:
        return
    text = str(message).strip()
    if not text or text == binding._last_status_message:
        return
    object.__setattr__(binding, "_last_status_message", text)
    binding.status_update_fn(text)


__all__ = [
    "CircularDependencyError",
    "ParserProjectBatch",
    "ParserProjectBinding",
    "attach_parser_project",
    "build_project_analysis",
    "find_code_path",
    "find_dependency_path",
    "load_parser_project",
    "load_parser_project_batch",
    "load_parser_project_results",
    "load_parser_projects",
    "parser_project_batch_from_results",
    "parser_project_from_result",
    "read_dependency_names",
    "read_dependency_names_from_session",
    "record_missing_library",
    "with_load_options",
    "with_load_session",
]

"""Typed test stubs for reusable dynamic helpers.

Prefer these helpers over ad hoc ``SimpleNamespace`` or inline lambda doubles
when a reusable fake can express the same behavior. Reserve file-level Pyright
pragmas for support modules that intentionally aggregate private seams or for
genuinely dynamic UI or runtime tests.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import InitVar, dataclass, field
from pathlib import Path

from sattlint.models.cache_provenance import CacheProvenance
from sattlint.models.load_diagnostics import LoadDiagnostics
from sattlint.models.load_timings import LoadTimings
from sattlint.models.measurements import CounterSnapshot, StageTimings
from sattlint.models.project_graph import GraphicsAttachments, ProjectFailure
from sattlint.parser_api import DataType, ModuleTypeDef, SattLineProject
from sattlint.utils.casefolding import unit_key


def _string_list() -> list[str]:
    return []


def _path_set() -> set[Path]:
    return set()


def _object_dict() -> dict[str, object]:
    return {}


@dataclass(slots=True)
class NamedHeader:
    name: str


@dataclass(slots=True)
class NamedObject:
    header: NamedHeader
    origin_file: str | None = None
    origin_lib: str | None = None


@dataclass(slots=True, frozen=True)
class RootOriginStub:
    source_path: Path | None = None
    library_name: str | None = None

    @property
    def origin_file(self) -> str | None:
        return None if self.source_path is None else self.source_path.name


def _root_origin_dict() -> dict[str, RootOriginStub]:
    return {}


def _graphics_attachments_dict() -> dict[str, GraphicsAttachments]:
    return {}


def _path_string_dict() -> dict[Path, str]:
    return {}


def _dependency_map() -> dict[str, set[str]]:
    return {}


def _moduletype_defs() -> tuple[ModuleTypeDef, ...]:
    return ()


def _datatype_defs() -> tuple[DataType, ...]:
    return ()


@dataclass(slots=True)
class AnalysisGraphStub:
    project: SattLineProject = field(default_factory=SattLineProject)
    ast_by_name: dict[str, object] = field(default_factory=_object_dict)
    root_origins: dict[str, RootOriginStub] = field(default_factory=_root_origin_dict)
    source_files: set[Path] = field(default_factory=_path_set)
    graphics_attachments: dict[str, GraphicsAttachments] = field(default_factory=_graphics_attachments_dict)
    source_file_libraries: dict[Path, str] = field(default_factory=_path_string_dict)
    source_dependencies: dict[str, set[str]] = field(default_factory=_dependency_map)
    library_dependencies: dict[str, set[str]] = field(default_factory=_dependency_map)
    moduletype_defs: tuple[ModuleTypeDef, ...] = field(default_factory=_moduletype_defs)
    datatype_defs: tuple[DataType, ...] = field(default_factory=_datatype_defs)
    timings: LoadTimings = field(default_factory=LoadTimings)
    diagnostics: LoadDiagnostics = field(default_factory=LoadDiagnostics)
    cache_provenance: CacheProvenance = field(default_factory=CacheProvenance)
    counters: CounterSnapshot = field(default_factory=CounterSnapshot)
    stage_timings: StageTimings = field(default_factory=StageTimings)

    #: Flat keyword arguments the stub accepted before it carried the grouped
    #: values. They are folded into ``timings``, ``diagnostics``, and
    #: ``cache_provenance`` in ``__post_init__`` and are not stored themselves.
    missing: InitVar[list[str] | None] = None
    unavailable_libraries: InitVar[set[str] | None] = None
    warnings: InitVar[list[str] | None] = None
    failures: InitVar[dict[str, ProjectFailure] | None] = None
    analysis_cache_key: InitVar[str | None] = None
    analysis_manifest_files: InitVar[frozenset[Path] | None] = None
    load_stage_timings: InitVar[dict[str, float] | None] = None
    load_stage_timings_by_program: InitVar[dict[str, dict[str, float]] | None] = None
    graphics_load_timings: InitVar[dict[str, float] | None] = None
    graphics_load_timings_by_program: InitVar[dict[str, dict[str, float]] | None] = None

    def __post_init__(
        self,
        missing: list[str] | None,
        unavailable_libraries: set[str] | None,
        warnings: list[str] | None,
        failures: dict[str, ProjectFailure] | None,
        analysis_cache_key: str | None,
        analysis_manifest_files: frozenset[Path] | None,
        load_stage_timings: dict[str, float] | None,
        load_stage_timings_by_program: dict[str, dict[str, float]] | None,
        graphics_load_timings: dict[str, float] | None,
        graphics_load_timings_by_program: dict[str, dict[str, float]] | None,
    ) -> None:
        if missing is not None:
            self.diagnostics.missing.extend(missing)
        if unavailable_libraries is not None:
            self.diagnostics.unavailable_libraries.update(unavailable_libraries)
        if warnings is not None:
            self.diagnostics.warnings.extend(warnings)
        if failures is not None:
            self.diagnostics.failures.update(failures)
        if analysis_cache_key is not None:
            self.cache_provenance.analysis_cache_key = analysis_cache_key
        if analysis_manifest_files is not None:
            self.cache_provenance.analysis_manifest_files = analysis_manifest_files
        if load_stage_timings is not None:
            self.timings.load_stage_timings = load_stage_timings
        if load_stage_timings_by_program is not None:
            self.timings.load_stage_timings_by_program = load_stage_timings_by_program
        if graphics_load_timings is not None:
            self.timings.graphics_load_timings = graphics_load_timings
        if graphics_load_timings_by_program is not None:
            self.timings.graphics_load_timings_by_program = graphics_load_timings_by_program

    @property
    def view(self) -> _StubView:
        return _StubView(self)

    def program_for(self, name: str) -> object | None:
        """The indexed program, matched the way the real graph matches it."""
        try:
            return self.ast_by_name[name]
        except KeyError:
            pass
        wanted = unit_key(name)
        for indexed_name, picture in self.ast_by_name.items():
            if unit_key(indexed_name) == wanted:
                return picture
        return None

    def program_name_for(self, bp: object) -> str:
        """The indexed name that owns ``bp``, mirroring the real graph's fallback."""
        for name, picture in self.ast_by_name.items():
            if picture is bp:
                return name
        program_name = getattr(bp, "program_name", None)
        if isinstance(program_name, str) and program_name:
            return program_name
        header = getattr(bp, "header", None)
        header_name = getattr(header, "name", None)
        if isinstance(header_name, str) and header_name:
            return header_name
        name = getattr(bp, "name", None)
        return name if isinstance(name, str) else ""

    def record_root_origin(
        self,
        name: str,
        *,
        source_path: Path | None = None,
        library_name: str | None = None,
    ) -> None:
        self.root_origins[unit_key(name)] = RootOriginStub(source_path=source_path, library_name=library_name)

    def root_origin_for_name(self, name: str) -> RootOriginStub | None:
        return self.root_origins.get(unit_key(name))

    def root_origin_for_basepicture(self, bp: object) -> RootOriginStub | None:
        header = getattr(bp, "header", None)
        name = getattr(header, "name", None)
        return self.root_origin_for_name(name) if isinstance(name, str) else None

    def root_source_path_for_name(self, name: str) -> Path | None:
        root_origin = self.root_origin_for_name(name)
        return None if root_origin is None else root_origin.source_path

    def root_source_path_for_basepicture(self, bp: object) -> Path | None:
        root_origin = self.root_origin_for_basepicture(bp)
        return None if root_origin is None else root_origin.source_path

    def root_library_name_for_name(self, name: str) -> str | None:
        root_origin = self.root_origin_for_name(name)
        return None if root_origin is None else root_origin.library_name

    def root_library_name_for_basepicture(self, bp: object) -> str | None:
        root_origin = self.root_origin_for_basepicture(bp)
        return None if root_origin is None else root_origin.library_name

    def root_origin_file_for_name(self, name: str) -> str | None:
        root_origin = self.root_origin_for_name(name)
        return None if root_origin is None else root_origin.origin_file

    def root_origin_file_for_basepicture(self, bp: object) -> str | None:
        root_origin = self.root_origin_for_basepicture(bp)
        return None if root_origin is None else root_origin.origin_file


class _StubView:
    """Project-view facade backed by the analysis stub's test fields."""

    def __init__(self, graph: AnalysisGraphStub) -> None:
        self._graph = graph

    def source_files(self) -> set[Path]:
        return set(self._graph.source_files)

    def source_file_libraries(self) -> dict[Path, str]:
        return dict(self._graph.source_file_libraries)

    def program_names(self) -> tuple[str, ...]:
        return tuple(self._graph.ast_by_name)

    def program_pictures(self) -> dict[str, object]:
        return dict(self._graph.ast_by_name)

    def program_for(self, name: str) -> object | None:
        return self._graph.program_for(name)

    def program_name_for(self, bp: object) -> str:
        return self._graph.program_name_for(bp)

    def root_origins(self) -> dict[str, RootOriginStub]:
        return dict(self._graph.root_origins)

    def origin_for_name(self, name: str) -> RootOriginStub | None:
        return self._graph.root_origin_for_name(name)

    def origin_for_basepicture(self, bp: object) -> RootOriginStub | None:
        return self._graph.root_origin_for_basepicture(bp)

    def source_path_for_name(self, name: str) -> Path | None:
        return self._graph.root_source_path_for_name(name)

    def source_path_for_basepicture(self, bp: object) -> Path | None:
        return self._graph.root_source_path_for_basepicture(bp)

    def library_name_for_name(self, name: str) -> str | None:
        return self._graph.root_library_name_for_name(name)

    def library_name_for_basepicture(self, bp: object) -> str | None:
        return self._graph.root_library_name_for_basepicture(bp)

    def origin_file_for_name(self, name: str) -> str | None:
        return self._graph.root_origin_file_for_name(name)

    def origin_file_for_basepicture(self, bp: object) -> str | None:
        return self._graph.root_origin_file_for_basepicture(bp)

    def source_dependencies(self) -> dict[str, set[str]]:
        return {name: set(dependencies) for name, dependencies in self._graph.source_dependencies.items()}

    def library_dependencies(self) -> dict[str, set[str]]:
        return {name: set(dependencies) for name, dependencies in self._graph.library_dependencies.items()}

    def loaded_moduletype_defs(self) -> tuple[ModuleTypeDef, ...]:
        return tuple(self._graph.moduletype_defs)

    def loaded_datatype_defs(self) -> tuple[DataType, ...]:
        return tuple(self._graph.datatype_defs)

    def analysis_basepicture[T](self, base_picture: T) -> T:
        return base_picture


class InputFeeder:
    def __init__(self, responses: Iterable[str]) -> None:
        self._responses: Iterator[str] = iter(responses)

    def __call__(self, _prompt: str = "") -> str:
        try:
            return next(self._responses)
        except StopIteration as exc:
            raise AssertionError("No more input responses provided") from exc


def make_input(responses: Iterable[str]) -> InputFeeder:
    return InputFeeder(responses)


def named_object(name: str, *, origin_file: str | None = None, origin_lib: str | None = None) -> NamedObject:
    return NamedObject(header=NamedHeader(name), origin_file=origin_file, origin_lib=origin_lib)


@dataclass(slots=True)
class RecordingWriter:
    writes: list[str] = field(default_factory=_string_list)

    def write(self, text: str) -> None:
        self.writes.append(text)

    def flush(self) -> None:
        return None


class NoOpWriter:
    def write(self, _text: str) -> None:
        return None

    def flush(self) -> None:
        return None


NullWriter = NoOpWriter


__all__ = [
    "AnalysisGraphStub",
    "InputFeeder",
    "NamedHeader",
    "NamedObject",
    "NoOpWriter",
    "NullWriter",
    "RecordingWriter",
    "make_input",
    "named_object",
]

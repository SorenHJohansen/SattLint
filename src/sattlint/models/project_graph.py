"""Project graph and indexing helpers for SattLine projects."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, TypeIs, overload

from ..parser_api import BasePicture, DataType, ModuleTypeDef
from ..utils.casefolding import identifier_equal, unit_key
from .cache_provenance import CacheProvenance
from .load_diagnostics import LoadDiagnostics
from .load_timings import LoadTimings

if TYPE_CHECKING:
    from ..graphics.picture_display_paths import PictureDisplayOccurrence, PictureDisplayPathDiagnostic
    from ..graphics.picture_display_runtime import CompositeRecordOccurrence
    from ..graphics.validation import GraphicsCompositeRecord, PictureDisplayRecord
    from ..parser_api import GraphicsBinding, GraphicsMessage


class ProgramIndex(dict[str, BasePicture]):
    """Programs indexed by the spelling the loader used.

    Writing keeps the exact spelling, so iteration and reporting still show the
    unit's own name. Reading falls back to the parser's language identity, so a
    caller that carries ``library`` finds the program indexed as ``Library``.
    The identity keys stay distinct, so ``Straße`` and ``STRASSE`` remain two
    programs and neither spelling resolves to the other.
    """

    def _identity_match(self, name: str) -> str | None:
        wanted = unit_key(name)
        for indexed_name in self:
            if unit_key(indexed_name) == wanted:
                return indexed_name
        return None

    def __getitem__(self, name: str) -> BasePicture:
        try:
            return super().__getitem__(name)
        except KeyError:
            match = self._identity_match(name)
            if match is None:
                raise
            return super().__getitem__(match)

    def __contains__(self, name: object) -> bool:
        if super().__contains__(name):
            return True
        return isinstance(name, str) and self._identity_match(name) is not None

    @overload
    def get(self, name: str, default: None = None, /) -> BasePicture | None: ...

    @overload
    def get(self, name: str, default: BasePicture, /) -> BasePicture: ...

    @overload
    def get[T](self, name: str, default: T, /) -> BasePicture | T: ...

    def get(self, name: str, default: object = None, /) -> BasePicture | object | None:
        try:
            return self[name]
        except KeyError:
            return default


def _ast_by_name_factory() -> ProgramIndex:
    return ProgramIndex()


def _moduletype_defs_factory() -> dict[tuple[str, str, str], ModuleTypeDef]:
    return {}


def _datatype_defs_factory() -> dict[tuple[str, str, str], DataType]:
    return {}


def _library_dependencies_factory() -> dict[str, set[str]]:
    return {}


def _root_origins_factory() -> dict[str, RootOrigin]:
    return {}


def _source_files_factory() -> set[Path]:
    return set()


def _source_file_libraries_factory() -> dict[Path, str]:
    return {}


@dataclass(frozen=True)
class GraphicsAttachments:
    """SattLint's graphics view of one program, kept off the parser's AST.

    The parser owns the companion scan; this value carries the correlated
    record shapes the analyzers read. It is keyed by program name on
    :attr:`ProjectGraph.graphics_attachments`.
    """

    file_name: str | None = None
    bindings: tuple[GraphicsBinding, ...] = ()
    messages: tuple[GraphicsMessage, ...] = ()
    composite_records: tuple[GraphicsCompositeRecord, ...] = ()
    composite_occurrences: tuple[CompositeRecordOccurrence, ...] = ()
    picture_display_records: tuple[PictureDisplayRecord, ...] = ()
    picture_display_occurrences: tuple[PictureDisplayOccurrence, ...] = ()
    #: Path diagnostics computed while the companion was attached. Reading them
    #: back keeps the analyzer from diagnosing the same occurrences twice.
    picture_display_diagnostics: tuple[PictureDisplayPathDiagnostic, ...] = ()
    picture_display_diagnostics_computed: bool = False


EMPTY_GRAPHICS_ATTACHMENTS = GraphicsAttachments()


def _graphics_attachments_factory() -> dict[str, GraphicsAttachments]:
    return {}


@dataclass(frozen=True)
class ProjectFailure:
    name: str
    message: str
    detail: str | None = None
    line: int | None = None
    column: int | None = None
    length: int | None = None


def _moduletype_with_origin(
    moduletype: ModuleTypeDef,
    *,
    source_name: str | None,
    library_name: str | None,
) -> ModuleTypeDef:
    """Return a copy with any missing provenance filled in.

    The parser owns these nodes, so a definition that omits its origin gets a
    copy here instead of being written back into the parser's tree.
    """
    origin_file = moduletype.origin_file or source_name
    origin_lib = moduletype.origin_lib or library_name
    if origin_file == moduletype.origin_file and origin_lib == moduletype.origin_lib:
        return moduletype
    return replace(moduletype, origin_file=origin_file, origin_lib=origin_lib)


def _datatype_with_origin(
    datatype: DataType,
    *,
    source_name: str | None,
    library_name: str | None,
) -> DataType:
    """Record type counterpart of the module-type provenance copy."""
    origin_file = datatype.origin_file or source_name
    origin_lib = datatype.origin_lib or library_name
    if origin_file == datatype.origin_file and origin_lib == datatype.origin_lib:
        return datatype
    return replace(datatype, origin_file=origin_file, origin_lib=origin_lib)


@dataclass(frozen=True)
class RootOrigin:
    source_path: Path | None = None
    library_name: str | None = None

    @property
    def origin_file(self) -> str | None:
        return self.source_path.name if self.source_path is not None else None


#: The grammar keyword the parser stores in ``header.name`` for a picture.
_BASEPICTURE_KEYWORD = "basepicture"


def program_identity(bp: BasePicture) -> str:
    """Return the program name a base picture stands for.

    A loaded program carries its name in ``program_name``. A single-file parse
    leaves it unset and keeps the keyword ``BasePicture`` in ``header.name``;
    hand-built pictures may instead name the header directly.
    """
    if bp.program_name:
        return bp.program_name
    header_name = bp.header.name
    if header_name and not identifier_equal(header_name, _BASEPICTURE_KEYWORD):
        return header_name
    return bp.name or header_name


#: The flat field names a graph pickled before the timings were grouped carries.
_LOAD_TIMING_FIELDS = (
    "load_stage_timings",
    "load_stage_timings_by_program",
    "graphics_load_timings",
    "graphics_load_timings_by_program",
)


def _is_object_mapping(value: object) -> TypeIs[dict[object, object]]:
    """Whether a value is a dict, with ``object`` keys and values."""
    return isinstance(value, dict)


def _is_object_sequence(value: object) -> TypeIs[list[object] | tuple[object, ...]]:
    """Whether a value is a list or tuple, with ``object`` elements."""
    return isinstance(value, list | tuple)


def _is_object_set(value: object) -> TypeIs[set[object] | frozenset[object]]:
    """Whether a value is a set, with ``object`` elements."""
    return isinstance(value, (set, frozenset))


def _as_float_map(value: object) -> dict[str, float]:
    """A stored timing map, ignoring entries the pickled layout cannot express."""
    if not _is_object_mapping(value):
        return {}
    return {
        name: float(seconds)
        for name, seconds in value.items()
        if isinstance(name, str) and isinstance(seconds, (int, float))
    }


def _as_nested_float_map(value: object) -> dict[str, dict[str, float]]:
    if not _is_object_mapping(value):
        return {}
    return {name: _as_float_map(inner) for name, inner in value.items() if isinstance(name, str)}


#: The flat field names a graph pickled before the diagnostics were grouped carries.
_LOAD_DIAGNOSTIC_FIELDS = (
    "missing",
    "warnings",
    "failures",
    "unavailable_libraries",
    "suppressed_diagnostics",
    "root_diagnostics",
)


def _as_string_list(value: object) -> list[str]:
    if not _is_object_sequence(value) or not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, str)]


def _as_failure_map(value: object) -> dict[str, ProjectFailure]:
    if not _is_object_mapping(value):
        return {}
    return {
        name: failure
        for name, failure in value.items()
        if isinstance(name, str) and isinstance(failure, ProjectFailure)
    }


def _as_string_set(value: object) -> set[str]:
    if not _is_object_set(value):
        return set()
    return {entry for entry in value if isinstance(entry, str)}


def _as_count_map(value: object) -> dict[str, int]:
    if not _is_object_mapping(value):
        return {}
    return {name: count for name, count in value.items() if isinstance(name, str) and isinstance(count, int)}


#: The flat field names a graph pickled before the provenance was grouped carries.
_CACHE_PROVENANCE_FIELDS = ("analysis_cache_key", "analysis_manifest_files", "loaded_from_cache")


def _as_optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _as_path_frozenset(value: object) -> frozenset[Path]:
    if not _is_object_set(value):
        return frozenset()
    return frozenset(entry for entry in value if isinstance(entry, Path))


def _as_bool(value: object) -> bool:
    return value if isinstance(value, bool) else False


@dataclass
class ProjectGraph:
    ast_by_name: dict[str, BasePicture] = field(default_factory=_ast_by_name_factory)
    # Reading ``ast_by_name`` matches the parser's language identity, so a
    # target spelled differently from the indexed program still resolves.
    # ``program_for`` names that lookup for callers that want it explicit.
    root_origins: dict[str, RootOrigin] = field(default_factory=_root_origins_factory)
    # Keyed by language identity: (origin_lib, moduletype_name, origin_file),
    # so same-name types from the same library but different files are preserved.
    moduletype_defs: dict[tuple[str, str, str], ModuleTypeDef] = field(default_factory=_moduletype_defs_factory)
    # Keyed like ``moduletype_defs``: (origin_lib, name, origin_file), all by
    # language identity, so same-named record types from different libraries
    # coexist.
    datatype_defs: dict[tuple[str, str, str], DataType] = field(default_factory=_datatype_defs_factory)
    # library identity key -> set of dependency library identity keys
    library_dependencies: dict[str, set[str]] = field(default_factory=_library_dependencies_factory)
    source_dependencies: dict[str, set[str]] = field(default_factory=_library_dependencies_factory)
    #: What the load could not fully process, and what it accepted anyway.
    diagnostics: LoadDiagnostics = field(default_factory=LoadDiagnostics)
    source_files: set[Path] = field(default_factory=_source_files_factory)
    #: Source path -> library that owns it, recorded when the program is indexed.
    source_file_libraries: dict[Path, str] = field(default_factory=_source_file_libraries_factory)
    #: Which cache produced this graph, and the files that key it.
    cache_provenance: CacheProvenance = field(default_factory=CacheProvenance)
    #: How long this load took, per stage and per program.
    timings: LoadTimings = field(default_factory=LoadTimings)
    # Program name -> SattLint's graphics view of that program.
    graphics_attachments: dict[str, GraphicsAttachments] = field(default_factory=_graphics_attachments_factory)

    def __post_init__(self) -> None:
        if not isinstance(self.ast_by_name, ProgramIndex):
            self.ast_by_name = ProgramIndex(self.ast_by_name)

    def __setstate__(self, state: dict[str, object]) -> None:
        """Restore a graph, including one pickled before the load state was grouped.

        An AST cache entry written by an earlier release stores the timing,
        diagnostic, and provenance fields directly on the graph, and its cache
        version still matches. The flat values move into the owned values
        instead of making an entry the loader can still prove current
        unreadable. The state mapping is copied first, because a shallow copy
        may hand over the source object's own dictionary.
        """
        state = dict(state)
        timings_state = {name: state.pop(name) for name in _LOAD_TIMING_FIELDS if name in state}
        diagnostics_state = {name: state.pop(name) for name in _LOAD_DIAGNOSTIC_FIELDS if name in state}
        provenance_state = {name: state.pop(name) for name in _CACHE_PROVENANCE_FIELDS if name in state}
        self.__dict__.update(state)
        if "timings" not in self.__dict__:
            self.__dict__["timings"] = LoadTimings(
                load_stage_timings=_as_float_map(timings_state.get("load_stage_timings")),
                load_stage_timings_by_program=_as_nested_float_map(timings_state.get("load_stage_timings_by_program")),
                graphics_load_timings=_as_float_map(timings_state.get("graphics_load_timings")),
                graphics_load_timings_by_program=_as_nested_float_map(
                    timings_state.get("graphics_load_timings_by_program")
                ),
            )
        if "diagnostics" not in self.__dict__:
            self.__dict__["diagnostics"] = LoadDiagnostics(
                missing=_as_string_list(diagnostics_state.get("missing")),
                warnings=_as_string_list(diagnostics_state.get("warnings")),
                failures=_as_failure_map(diagnostics_state.get("failures")),
                unavailable_libraries=_as_string_set(diagnostics_state.get("unavailable_libraries")),
                suppressed_diagnostics=_as_count_map(diagnostics_state.get("suppressed_diagnostics")),
                root_diagnostics=_as_count_map(diagnostics_state.get("root_diagnostics")),
            )
        if "cache_provenance" not in self.__dict__:
            self.__dict__["cache_provenance"] = CacheProvenance(
                analysis_cache_key=_as_optional_str(provenance_state.get("analysis_cache_key")),
                analysis_manifest_files=_as_path_frozenset(provenance_state.get("analysis_manifest_files")),
                loaded_from_cache=_as_bool(provenance_state.get("loaded_from_cache")),
            )

    # Deprecated read/write views of :attr:`timings`. They keep callers that
    # still address the flat names working for one release; new code should use
    # ``graph.timings``.
    @property
    def load_stage_timings(self) -> dict[str, float]:
        """Deprecated: use ``graph.timings.load_stage_timings``."""
        return self.timings.load_stage_timings

    @load_stage_timings.setter
    def load_stage_timings(self, value: dict[str, float]) -> None:
        self.timings.load_stage_timings = value

    @property
    def load_stage_timings_by_program(self) -> dict[str, dict[str, float]]:
        """Deprecated: use ``graph.timings.load_stage_timings_by_program``."""
        return self.timings.load_stage_timings_by_program

    @load_stage_timings_by_program.setter
    def load_stage_timings_by_program(self, value: dict[str, dict[str, float]]) -> None:
        self.timings.load_stage_timings_by_program = value

    @property
    def graphics_load_timings(self) -> dict[str, float]:
        """Deprecated: use ``graph.timings.graphics_load_timings``."""
        return self.timings.graphics_load_timings

    @graphics_load_timings.setter
    def graphics_load_timings(self, value: dict[str, float]) -> None:
        self.timings.graphics_load_timings = value

    @property
    def graphics_load_timings_by_program(self) -> dict[str, dict[str, float]]:
        """Deprecated: use ``graph.timings.graphics_load_timings_by_program``."""
        return self.timings.graphics_load_timings_by_program

    @graphics_load_timings_by_program.setter
    def graphics_load_timings_by_program(self, value: dict[str, dict[str, float]]) -> None:
        self.timings.graphics_load_timings_by_program = value

    # Deprecated read-only views of :attr:`diagnostics`. They keep callers that
    # still address the flat names working for one release; new code should use
    # ``graph.diagnostics``.
    @property
    def missing(self) -> list[str]:
        """Deprecated: use ``graph.diagnostics.missing``."""
        return self.diagnostics.missing

    @property
    def warnings(self) -> list[str]:
        """Deprecated: use ``graph.diagnostics.warnings``."""
        return self.diagnostics.warnings

    @property
    def failures(self) -> dict[str, ProjectFailure]:
        """Deprecated: use ``graph.diagnostics.failures``."""
        return self.diagnostics.failures

    @property
    def unavailable_libraries(self) -> set[str]:
        """Deprecated: use ``graph.diagnostics.unavailable_libraries``."""
        return self.diagnostics.unavailable_libraries

    @property
    def suppressed_diagnostics(self) -> dict[str, int]:
        """Deprecated: use ``graph.diagnostics.suppressed_diagnostics``."""
        return self.diagnostics.suppressed_diagnostics

    @property
    def root_diagnostics(self) -> dict[str, int]:
        """Deprecated: use ``graph.diagnostics.root_diagnostics``."""
        return self.diagnostics.root_diagnostics

    # Deprecated read/write views of :attr:`cache_provenance`. The cache-metadata
    # seam still assigns these names, so the setters stay for one release; new
    # code should use ``graph.cache_provenance``.
    @property
    def analysis_cache_key(self) -> str | None:
        """Deprecated: use ``graph.cache_provenance.analysis_cache_key``."""
        return self.cache_provenance.analysis_cache_key

    @analysis_cache_key.setter
    def analysis_cache_key(self, value: str | None) -> None:
        self.cache_provenance.analysis_cache_key = value

    @property
    def analysis_manifest_files(self) -> frozenset[Path]:
        """Deprecated: use ``graph.cache_provenance.analysis_manifest_files``."""
        return self.cache_provenance.analysis_manifest_files

    @analysis_manifest_files.setter
    def analysis_manifest_files(self, value: frozenset[Path]) -> None:
        self.cache_provenance.analysis_manifest_files = value

    @property
    def loaded_from_cache(self) -> bool:
        """Deprecated: use ``graph.cache_provenance.loaded_from_cache``."""
        return self.cache_provenance.loaded_from_cache

    @loaded_from_cache.setter
    def loaded_from_cache(self, value: bool) -> None:
        self.cache_provenance.loaded_from_cache = value

    def program_for(self, name: str) -> BasePicture | None:
        """The parsed program addressed by ``name``, or ``None`` when absent.

        The match uses the parser's language identity, so the target spelling
        need not equal the spelling recorded at load time.
        """
        return self.ast_by_name.get(name)

    def program_name_for(self, bp: BasePicture) -> str:
        """The loader unit name that owns ``bp``.

        The graph indexes every program under the name the loader resolved, so
        that key is the unit's identity. A picture the graph cannot place falls
        back to the name fields it carries, where a header name may be the only
        available spelling.
        """
        identity = self._identity_for_basepicture(bp)
        return program_identity(bp) if identity is None else identity

    def retract_partial_program(
        self,
        name: str,
        *,
        failure: ProjectFailure,
        indexed_names: set[str],
        lib_names: dict[str, str],
        warnings_before: int,
    ) -> None:
        """Remove every trace of a program whose indexing failed partway.

        The name is committed to the graph before validation, graphics
        attachment, and definition indexing run, so a later failure must leave
        nothing behind that makes the program look loaded. The loader's own
        index sets are passed in so one call retracts the graph and the loader
        state together, and the failure lands on :attr:`diagnostics`.

        Warnings recorded while this program was being indexed are dropped too:
        a notice from a validation step that then failed describes a program the
        graph does not hold, so keeping it would report a warning about a unit
        that is only recorded as failed. ``warnings_before`` is the warning count
        captured when the program's indexing started.
        """
        key = unit_key(name)
        self.ast_by_name.pop(name, None)
        self.source_dependencies.pop(key, None)
        self.graphics_attachments.pop(name, None)
        indexed_names.discard(key)
        lib_names.pop(key, None)
        del self.diagnostics.warnings[warnings_before:]
        self.diagnostics.record_failure(failure)

    def add_library_dependencies(self, library_name: str | None, dep_libs: list[str]) -> None:
        if not library_name:
            return
        key = unit_key(library_name)
        bucket = self.library_dependencies.setdefault(key, set())
        for dep in dep_libs:
            if dep:
                bucket.add(unit_key(dep))

    @staticmethod
    def _root_origin_key(name: str) -> str:
        return unit_key(name)

    def record_root_origin(
        self,
        name: str,
        *,
        source_path: Path | None = None,
        library_name: str | None = None,
    ) -> None:
        key = self._root_origin_key(name)
        existing = self.root_origins.get(key)
        self.root_origins[key] = RootOrigin(
            source_path=source_path
            if source_path is not None
            else existing.source_path
            if existing is not None
            else None,
            library_name=(
                library_name if library_name is not None else existing.library_name if existing is not None else None
            ),
        )

    def root_origin_for_name(self, name: str) -> RootOrigin | None:
        return self.root_origins.get(self._root_origin_key(name))

    def _identity_for_basepicture(self, bp: BasePicture) -> str | None:
        """The ``root_origins`` key that belongs to ``bp``.

        Programs are indexed under their program name, while ``header.name`` is
        the literal ``BasePicture`` keyword. Identity is therefore resolved from
        the indexed picture, then from the merge clone's preserved fields, and
        only then from the name fields the picture itself carries.
        """
        for name, picture in self.ast_by_name.items():
            if picture is bp:
                return name

        matches = [
            name
            for name, picture in self.ast_by_name.items()
            if picture.name == bp.name and picture.origin_file == bp.origin_file and picture.origin_lib == bp.origin_lib
        ]
        if len(matches) == 1:
            return matches[0]

        for candidate in (bp.program_name, bp.name, bp.header.name):
            if candidate and self.root_origins.get(self._root_origin_key(candidate)) is not None:
                return candidate
        return None

    def root_origin_for_basepicture(self, bp: BasePicture) -> RootOrigin | None:
        identity = self._identity_for_basepicture(bp)
        return None if identity is None else self.root_origin_for_name(identity)

    def root_source_path_for_name(self, name: str) -> Path | None:
        root_origin = self.root_origin_for_name(name)
        return None if root_origin is None else root_origin.source_path

    def root_source_path_for_basepicture(self, bp: BasePicture) -> Path | None:
        identity = self._identity_for_basepicture(bp)
        return None if identity is None else self.root_source_path_for_name(identity)

    def root_library_name_for_name(self, name: str) -> str | None:
        root_origin = self.root_origin_for_name(name)
        return None if root_origin is None else root_origin.library_name

    def root_library_name_for_basepicture(self, bp: BasePicture) -> str | None:
        identity = self._identity_for_basepicture(bp)
        return None if identity is None else self.root_library_name_for_name(identity)

    def root_origin_file_for_name(self, name: str) -> str | None:
        root_origin = self.root_origin_for_name(name)
        return None if root_origin is None else root_origin.origin_file

    def root_origin_file_for_basepicture(self, bp: BasePicture) -> str | None:
        identity = self._identity_for_basepicture(bp)
        return None if identity is None else self.root_origin_file_for_name(identity)

    def graphics_attachments_for(self, bp: BasePicture) -> GraphicsAttachments:
        """The graphics view attached to ``bp``, or an empty value when none was attached."""
        for name, picture in self.ast_by_name.items():
            if picture is bp:
                return self.graphics_attachments.get(name, EMPTY_GRAPHICS_ATTACHMENTS)

        # ``merge_project_basepicture`` returns a ``replace`` clone, so identity
        # fails for the merged picture the analyzers receive. Match the clone to
        # its indexed original by the fields the merge preserves.
        matches = [
            name
            for name, picture in self.ast_by_name.items()
            if picture.header.name == bp.header.name
            and picture.origin_file == bp.origin_file
            and picture.origin_lib == bp.origin_lib
        ]
        if len(matches) == 1:
            return self.graphics_attachments.get(matches[0], EMPTY_GRAPHICS_ATTACHMENTS)

        return self.graphics_attachments.get(program_identity(bp), EMPTY_GRAPHICS_ATTACHMENTS)

    def index_from_basepic(
        self,
        bp: BasePicture,
        source_path: Path | None = None,
        library_name: str | None = None,
        *,
        program_name: str | None = None,
    ) -> None:
        # Collect module and record type defs for global analysis [2]

        identity = program_name or program_identity(bp)
        self.record_root_origin(identity, source_path=source_path, library_name=library_name)
        if source_path:
            self.source_files.add(source_path)
            if library_name:
                # Library names disambiguate same-named files in different
                # libraries, so consumers can address a source file exactly.
                self.source_file_libraries[source_path] = library_name

        for m in bp.moduletype_defs:
            moduletype = _moduletype_with_origin(
                m,
                source_name=source_path.name if source_path is not None else None,
                library_name=library_name,
            )
            lib_key = unit_key(moduletype.origin_lib or "")
            name_key = unit_key(moduletype.name)
            file_key = unit_key(moduletype.origin_file or "")
            self.moduletype_defs[(lib_key, name_key, file_key)] = moduletype
        for d in bp.datatype_defs:
            datatype = _datatype_with_origin(
                d,
                source_name=source_path.name if source_path is not None else None,
                library_name=library_name,
            )
            lib_key = unit_key(datatype.origin_lib or "")
            name_key = unit_key(datatype.name)
            file_key = unit_key(datatype.origin_file or "")
            self.datatype_defs[(lib_key, name_key, file_key)] = datatype


def merge_project_basepicture(root_bp: BasePicture, graph: ProjectGraph) -> BasePicture:
    """Merge gathered moduletype/datatype/label-definitions into the root base picture."""
    merged_datatypes: list[DataType] = list(graph.datatype_defs.values())
    merged_modtypes: list[ModuleTypeDef] = list(graph.moduletype_defs.values())
    return replace(
        root_bp,
        datatype_defs=merged_datatypes,
        moduletype_defs=merged_modtypes,
    )

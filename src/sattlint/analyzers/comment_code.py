from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from pathlib import Path
from typing import Literal

from sattlint.parser_api import (
    BasePicture,
    CodeComment,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SingleModule,
    load_source_text,
)

from ..analyzers.framework import AnalysisContext, Issue
from ..models.project_graph import ProjectGraph
from ..reporting.comment_code_report import CommentCodeHit, CommentCodeReport
from ..utils.casefolding import identifier_key
from ..utils.text_processing import find_comments_with_code
from .shared.ast_node_helpers import is_object_sequence

_SOURCE_SUFFIXES = {".s", ".x"}
_COMMENT_PREVIEW_MAX_LEN = 120

type _StructureKind = Literal["equation", "sequence", "step"]


@dataclass(frozen=True, slots=True)
class _StructureSpan:
    """One code section that can own a comment, in source character offsets."""

    start: int
    end: int
    kind: _StructureKind
    name: str | None
    module_path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CommentStructure:
    """The code section the AST attributes to one comment."""

    equation_name: str | None
    sequence_name: str | None
    step_name: str | None
    module_path: tuple[str, ...]


class CommentStructureIndex:
    """Source spans of a program's equations, sequences and steps.

    Spans are sorted by width so the innermost containing node wins per kind.
    An equation or sequence declaration span covers its whole block; a step's
    own span covers the declaration only, so a step's extent is widened over its
    code blocks. ``source_name`` ties the offsets to one source file, because
    offsets from a different file would otherwise match by coincidence.
    """

    def __init__(self, source_name: str | None, spans: Sequence[_StructureSpan]) -> None:
        self.source_name = source_name
        self._spans = tuple(sorted(spans, key=lambda span: span.end - span.start))

    def for_comment(self, start: int, end: int) -> CommentStructure | None:
        """Return the innermost code section per kind, or ``None`` if none holds the comment."""
        found: dict[_StructureKind, _StructureSpan] = {}
        for span in self._spans:
            if span.kind in found or not (span.start <= start and end <= span.end):
                continue
            found[span.kind] = span
        if not found:
            return None
        owner = min(found.values(), key=lambda span: span.end - span.start)
        return CommentStructure(
            equation_name=found["equation"].name if "equation" in found else None,
            sequence_name=found["sequence"].name if "sequence" in found else None,
            step_name=found["step"].name if "step" in found else None,
            module_path=owner.module_path,
        )


def _read_source_text(path: Path) -> str:
    """Return the file's decoded plain text, the same text the grammar reads.

    SattLine sources reach disk as byte-coded streams, marker-compressed text,
    or Windows-1252 text. Reading the bytes as UTF-8 leaves a coded or cp1252
    file as mojibake, and leaves a compressed file full of ``#`` markers, so the
    comment scanner sees no comment blocks at all. The parser's reader handles
    all three flavors and keeps one line per source line.
    """
    return load_source_text(path)


def _comment_preview(text: str, max_len: int = _COMMENT_PREVIEW_MAX_LEN) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            preview = stripped
            break
    else:
        preview = ""

    if len(preview) > max_len:
        return preview[: max_len - 3] + "..."
    return preview


def _format_line_range(start_line: int, end_line: int) -> str:
    if start_line == end_line:
        return str(start_line)
    return f"{start_line}-{end_line}"


def _iter_code_comments(value: object) -> Iterator[CodeComment]:
    if isinstance(value, CodeComment):
        yield value
        return
    if is_object_sequence(value):
        for item in value:
            yield from _iter_code_comments(item)
        return
    if not is_dataclass(value) or isinstance(value, type):
        return
    for field in fields(value):
        yield from _iter_code_comments(getattr(value, field.name))


def _comment_module_paths(base_picture: BasePicture) -> dict[tuple[str, int], tuple[str, ...]]:
    """Map every comment's (source file, starting line) to its module path.

    The parser keeps ``CodeComment`` nodes with source spans, so ownership comes
    from the AST instead of a text-level module stack that can drift on record
    typedefs, commented headers, or ``Name = value`` clauses in invocation
    headers. Paths use the ``TypeDef:`` marker for moduletype-owned code; the
    checks pipeline rewrites those to a real invocation before display.
    """
    paths: dict[tuple[str, int], tuple[str, ...]] = {}
    root_name = base_picture.header.name
    if not root_name:
        return paths
    origin_file = getattr(base_picture, "origin_file", None)
    if not origin_file:
        return paths
    source_name = identifier_key(Path(origin_file).name)

    def walk(node: BasePicture | SingleModule | FrameModule | ModuleTypeDef, path: tuple[str, ...]) -> None:
        modulecode = node.modulecode
        if modulecode is not None:
            for comment in _iter_code_comments(modulecode):
                span = comment.span
                if span is not None:
                    paths.setdefault((source_name, span.line), path)
        for child in node.submodules or ():
            if isinstance(child, ModuleTypeInstance):
                continue
            walk(child, (*path, child.header.name))

    for moduletype in base_picture.moduletype_defs or ():
        walk(moduletype, (root_name, f"TypeDef:{moduletype.name}"))
    walk(base_picture, (root_name,))
    return paths


def _comment_structure_index(base_picture: BasePicture) -> CommentStructureIndex:
    """Index the equation, sequence and step spans that can own a comment.

    Attribution comes from the AST, so it cannot drift on record typedefs,
    commented headers, or ``Name = value`` clauses in invocation headers the way
    the text-level section stack can.
    """
    root_name = base_picture.header.name
    origin_file = base_picture.origin_file
    if not root_name or not origin_file:
        return CommentStructureIndex(None, ())
    spans: list[_StructureSpan] = []
    for moduletype in base_picture.moduletype_defs or ():
        _collect_structure_spans(moduletype, (root_name, f"TypeDef:{moduletype.name}"), spans)
    _collect_structure_spans(base_picture, (root_name,), spans)
    return CommentStructureIndex(identifier_key(Path(origin_file).name), spans)


def _collect_structure_spans(
    node: BasePicture | SingleModule | FrameModule | ModuleTypeDef,
    module_path: tuple[str, ...],
    spans: list[_StructureSpan],
) -> None:
    modulecode = node.modulecode
    if modulecode is not None:
        for equation in modulecode.equationblocks or ():
            span = equation.declaration_span
            if span is not None:
                _add_structure_span(spans, "equation", equation.name, span.start, span.end, module_path)
        for sequence in modulecode.sequences or ():
            span = sequence.declaration_span
            if span is not None:
                _add_structure_span(spans, "sequence", sequence.name, span.start, span.end, module_path)
            _collect_step_spans(sequence.code, module_path, spans)
    for child in node.submodules or ():
        if isinstance(child, ModuleTypeInstance):
            continue
        _collect_structure_spans(child, (*module_path, child.header.name), spans)


def _add_structure_span(
    spans: list[_StructureSpan],
    kind: _StructureKind,
    name: str | None,
    start: int,
    end: int,
    module_path: tuple[str, ...],
) -> None:
    # An unnamed section still owns its comments. Recording it keeps the
    # attribution honest: the AST says "no name", and the text scan's remembered
    # name from an earlier section is not used instead.
    spans.append(_StructureSpan(start, end, kind, name, module_path))


def _collect_step_spans(
    items: Iterable[SFCBodyItem],
    module_path: tuple[str, ...],
    spans: list[_StructureSpan],
) -> None:
    for item in items:
        if isinstance(item, SFCStep):
            extent = _step_extent(item)
            if extent is not None:
                _add_structure_span(spans, "step", item.name, extent[0], extent[1], module_path)
        elif isinstance(item, (SFCAlternative, SFCParallel)):
            for branch in item.branches:
                _collect_step_spans(branch, module_path, spans)
        elif isinstance(item, SFCSubsequence):
            _collect_step_spans(item.body, module_path, spans)


def _step_extent(step: SFCStep) -> tuple[int, int] | None:
    """Return a step's character extent, including its code blocks.

    ``SFCStep.span`` covers the ``SEQSTEP Name`` declaration only, so a comment
    inside ENTERCODE, ACTIVECODE or EXITCODE would fall outside the step. The
    code items carry their own spans, and their union with the declaration is the
    step's real extent.
    """
    starts: list[int] = []
    ends: list[int] = []
    if step.span is not None:
        starts.append(step.span.start)
        ends.append(step.span.end)
    for item in (*step.code.enter, *step.code.active, *step.code.exit):
        span = item.span
        if span is not None:
            starts.append(span.start)
            ends.append(span.end)
    if not starts:
        return None
    return min(starts), max(ends)


def _comment_code_site(
    equation_name: str | None,
    sequence_name: str | None,
    step_name: str | None,
    path: Path,
) -> str:
    if equation_name:
        return f"EQ:{equation_name}"
    if sequence_name:
        site = f"SQ:{sequence_name}"
        if step_name:
            return f"{site} > STEP:{step_name}"
        return site
    return str(path)


def analyze_comment_code_files(
    paths: Iterable[Path],
    basepicture_name: str,
    *,
    module_paths_by_line: Mapping[tuple[str, int], tuple[str, ...]] | None = None,
    structure_index: CommentStructureIndex | None = None,
) -> CommentCodeReport:
    hits: list[CommentCodeHit] = []
    issues: list[Issue] = []
    files_scanned = 0

    for path in sorted(set(paths)):
        if not path.is_file():
            continue
        if path.suffix.lower() not in _SOURCE_SUFFIXES:
            continue
        files_scanned += 1
        try:
            text = _read_source_text(path)
        except (OSError, UnicodeError, ValueError):
            continue

        source_name = identifier_key(path.name)
        index = structure_index if structure_index is not None and structure_index.source_name == source_name else None

        for hit in find_comments_with_code(text):
            structure = index.for_comment(hit.start_offset, hit.end_offset) if index is not None else None
            if structure is not None:
                equation_name = structure.equation_name
                sequence_name = structure.sequence_name
                step_name = structure.step_name
                module_path = structure.module_path
            else:
                equation_name = hit.equation_name
                sequence_name = hit.sequence_name
                step_name = hit.step_name
                module_path = (
                    module_paths_by_line.get((source_name, hit.start_line), hit.module_path)
                    if module_paths_by_line is not None
                    else hit.module_path
                )
            hits.append(
                CommentCodeHit(
                    file_path=path,
                    start_line=hit.start_line,
                    end_line=hit.end_line,
                    start_col=hit.start_col,
                    end_col=hit.end_col,
                    indicators=hit.indicators,
                    module_path=module_path,
                    equation_name=equation_name,
                    sequence_name=sequence_name,
                    step_name=step_name,
                    preview=_comment_preview(hit.text),
                )
            )
            issues.append(
                Issue(
                    kind="comment_code",
                    message=f"{path.name}:{_format_line_range(hit.start_line, hit.end_line)} "
                    f"{', '.join(hit.indicators) if hit.indicators else 'code'}",
                    module_path=list(module_path) if module_path else None,
                    data={
                        "path": str(path),
                        "start_line": hit.start_line,
                        "end_line": hit.end_line,
                        "start_col": hit.start_col,
                        "end_col": hit.end_col,
                        "indicators": hit.indicators,
                        "equation_name": equation_name,
                        "sequence_name": sequence_name,
                        "step_name": step_name,
                        "site": _comment_code_site(equation_name, sequence_name, step_name, path),
                        "context": _comment_preview(hit.text),
                    },
                )
            )

    hits.sort(key=lambda h: (h.module_path, identifier_key(h.file_path.name), h.start_line, h.start_col))

    return CommentCodeReport(
        basepicture_name=basepicture_name,
        hits=hits,
        issues=issues,
        files_scanned=files_scanned,
    )


def _target_source_paths(context: AnalysisContext) -> set[Path] | None:
    """Return the target's source files, or ``None`` when nothing was loaded.

    ``None`` is distinct from an empty set: a loaded target always has at least
    one source file, so an absent graph or source set means the analysis did not
    run. The report renders that as "not computed" instead of a clean result.
    """
    graph = context.graph
    if not isinstance(graph, ProjectGraph):
        return None
    view = graph.view
    root_source_path = view.source_path_for_basepicture(context.base_picture)
    if root_source_path is not None:
        return {root_source_path}
    return set(view.source_files()) or None


def _source_base_picture(context: AnalysisContext) -> BasePicture:
    """Return the target's own parsed picture, not the merged project view.

    The merged picture also carries moduletype definitions from dependency
    libraries, and their source line numbers collide with the target file's.
    Comment ownership must come from the target's own AST only.
    """
    graph = context.graph
    if not isinstance(graph, ProjectGraph):
        return context.base_picture
    view = graph.view
    root = view.program_for(view.program_name_for(context.base_picture))
    if isinstance(root, BasePicture):
        return root
    return context.base_picture


def analyze_comment_code(context: AnalysisContext) -> CommentCodeReport:
    paths = _target_source_paths(context)
    if paths is None:
        return CommentCodeReport(
            basepicture_name=context.base_picture.header.name,
            hits=[],
            skipped_reason="Source files were not available, so comment-code analysis did not run.",
        )
    source = _source_base_picture(context)
    return analyze_comment_code_files(
        paths,
        context.base_picture.header.name,
        module_paths_by_line=_comment_module_paths(source),
        structure_index=_comment_structure_index(source),
    )

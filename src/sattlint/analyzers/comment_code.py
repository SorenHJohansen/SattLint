from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping
from collections.abc import Sequence as SequenceABC
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sattlint.parser_api import (
    BasePicture,
    CodeComment,
    CodeItem,
    Equation,
    FrameModule,
    IfStmt,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    Sequence,
    SFCAlternative,
    SFCBodyItem,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransitionSub,
    SingleModule,
    SourceSpan,
    is_compressed,
    load_source_text,
    preprocess_source,
    source_text_for_parse,
)

from ..analyzers.framework import AnalysisContext, Issue
from ..models.project_graph import ProjectGraph
from ..reporting.comment_code_report import CommentCodeHit, CommentCodeReport
from ..utils.casefolding import identifier_key
from ..utils.text_processing import (
    CommentScanHit,
    comment_code_indicators,
    find_comments_with_code,
)

_SOURCE_SUFFIXES = {".s", ".x"}
_COMMENT_PREVIEW_MAX_LEN = 120

__all__ = [
    "CommentStructure",
    "CommentStructureIndex",
    "_comment_module_paths",
    "_comment_structure_index",
    "analyze_comment_code",
    "analyze_comment_code_files",
]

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

    def __init__(self, source_name: str | None, spans: SequenceABC[_StructureSpan]) -> None:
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


@dataclass(frozen=True, slots=True)
class _AstComment:
    """One parsed code comment with its module path and enclosing names."""

    comment: CodeComment
    span: SourceSpan
    module_path: tuple[str, ...]
    equation_name: str | None
    sequence_name: str | None
    step_name: str | None


@dataclass(frozen=True, slots=True)
class _CommentAstData:
    source_name: str | None
    complete: bool
    module_paths_by_line: dict[tuple[str, int], tuple[str, ...]]
    spans: tuple[_StructureSpan, ...]
    comments: tuple[_AstComment, ...]


@dataclass(frozen=True, slots=True)
class _CommentAstIndex:
    module_paths_by_line: dict[tuple[str, int], tuple[str, ...]]
    structure_index: CommentStructureIndex
    comments_by_source: dict[str, tuple[_AstComment, ...]]


def _iter_code_item_comments(items: Iterable[CodeItem]) -> Iterator[CodeComment]:
    for item in items:
        if isinstance(item, CodeComment):
            yield item
        elif isinstance(item, IfStmt):
            for _condition, body in item.branches:
                yield from _iter_code_item_comments(body)
            if item.else_block is not None:
                yield from _iter_code_item_comments(item.else_block)


class _CommentAstCollector:
    """Collect comment nodes and structure spans in one typed AST walk."""

    def __init__(self, source_name: str) -> None:
        self.source_name = source_name
        self.complete = True
        self.module_paths_by_line: dict[tuple[str, int], tuple[str, ...]] = {}
        self.spans: list[_StructureSpan] = []
        self.comments: list[_AstComment] = []

    def visit(
        self,
        node: BasePicture | SingleModule | FrameModule | ModuleTypeDef,
        module_path: tuple[str, ...],
    ) -> None:
        modulecode = node.modulecode
        if modulecode is not None:
            self._collect_modulecode_comments(modulecode, module_path)
            _collect_modulecode_spans(modulecode, module_path, self.spans)
        for child in node.submodules or ():
            if isinstance(child, ModuleTypeInstance):
                continue
            self.visit(child, (*module_path, child.header.name))

    def _collect_modulecode_comments(self, modulecode: ModuleCode, module_path: tuple[str, ...]) -> None:
        seen_nodes: set[int] = set()
        for group in (modulecode.items, modulecode.sequences, modulecode.equationblocks):
            if not group:
                continue
            for node in group:
                identity = id(node)
                if identity in seen_nodes:
                    continue
                seen_nodes.add(identity)
                if isinstance(node, Equation):
                    for comment in _iter_code_item_comments(node.code):
                        self._add_comment(comment, module_path, node.name, None, None)
                else:
                    self._collect_sequence_comments(node, module_path)

    def _collect_sequence_comments(self, sequence: Sequence, module_path: tuple[str, ...]) -> None:
        for item in sequence.code:
            self._collect_sequence_item(item, module_path, sequence.name, None)

    def _collect_sequence_item(
        self,
        item: SFCBodyItem | CodeComment,
        module_path: tuple[str, ...],
        sequence_name: str | None,
        step_name: str | None,
    ) -> None:
        if isinstance(item, CodeComment):
            self._add_comment(item, module_path, None, sequence_name, step_name)
        elif isinstance(item, SFCStep):
            for block in (item.code.enter, item.code.active, item.code.exit):
                for comment in _iter_code_item_comments(block):
                    self._add_comment(comment, module_path, None, sequence_name, item.name)
        elif isinstance(item, (SFCAlternative, SFCParallel)):
            for branch in item.branches:
                for child in branch:
                    self._collect_sequence_item(child, module_path, sequence_name, None)
        elif isinstance(item, (SFCSubsequence, SFCTransitionSub)):
            for child in item.body:
                self._collect_sequence_item(child, module_path, sequence_name, None)

    def _add_comment(
        self,
        comment: CodeComment,
        module_path: tuple[str, ...],
        equation_name: str | None,
        sequence_name: str | None,
        step_name: str | None,
    ) -> None:
        span = comment.span
        if span is None:
            self.complete = False
            return
        self.module_paths_by_line.setdefault((self.source_name, span.line), module_path)
        self.comments.append(
            _AstComment(
                comment=comment,
                span=span,
                module_path=module_path,
                equation_name=equation_name,
                sequence_name=sequence_name,
                step_name=step_name,
            )
        )


def _collect_comment_ast(base_picture: BasePicture) -> _CommentAstData:
    root_name = base_picture.header.name
    origin_file = base_picture.origin_file
    if not root_name or not origin_file:
        return _CommentAstData(None, True, {}, (), ())
    source_name = identifier_key(Path(origin_file).name)
    collector = _CommentAstCollector(source_name)
    for moduletype in base_picture.moduletype_defs or ():
        collector.visit(moduletype, (root_name, f"TypeDef:{moduletype.name}"))
    collector.visit(base_picture, (root_name,))
    return _CommentAstData(
        source_name=source_name,
        complete=collector.complete,
        module_paths_by_line=collector.module_paths_by_line,
        spans=tuple(collector.spans),
        comments=tuple(collector.comments),
    )


def _comment_module_paths(base_picture: BasePicture) -> dict[tuple[str, int], tuple[str, ...]]:
    """Map every comment's (source file, starting line) to its module path.

    The parser keeps ``CodeComment`` nodes with source spans, so ownership comes
    from the AST instead of a text-level module stack that can drift on record
    typedefs, commented headers, or ``Name = value`` clauses in invocation
    headers. Paths use the ``TypeDef:`` marker for moduletype-owned code; the
    checks pipeline rewrites those to a real invocation before display.
    """
    return _collect_comment_ast(base_picture).module_paths_by_line


def _comment_structure_index(base_picture: BasePicture) -> CommentStructureIndex:
    """Index the equation, sequence and step spans that can own a comment.

    Attribution comes from the AST, so it cannot drift on record typedefs,
    commented headers, or ``Name = value`` clauses in invocation headers the way
    the text-level section stack can.
    """
    data = _collect_comment_ast(base_picture)
    return CommentStructureIndex(data.source_name, data.spans)


def _comment_ast_index(base_picture: BasePicture) -> _CommentAstIndex:
    data = _collect_comment_ast(base_picture)
    structure_index = CommentStructureIndex(data.source_name, data.spans)
    comments_by_source: dict[str, tuple[_AstComment, ...]] = {}
    if data.source_name is not None and data.complete:
        comments_by_source[data.source_name] = data.comments
    return _CommentAstIndex(data.module_paths_by_line, structure_index, comments_by_source)


def _collect_modulecode_spans(
    modulecode: ModuleCode,
    module_path: tuple[str, ...],
    spans: list[_StructureSpan],
) -> None:
    for equation in modulecode.equationblocks or ():
        span = equation.declaration_span
        if span is not None:
            _add_structure_span(spans, "equation", equation.name, span.start, span.end, module_path)
    for sequence in modulecode.sequences or ():
        span = sequence.declaration_span
        if span is not None:
            _add_structure_span(spans, "sequence", sequence.name, span.start, span.end, module_path)
        _collect_step_spans(sequence.code, module_path, spans)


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
        elif isinstance(item, (SFCSubsequence, SFCTransitionSub)):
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


def _comment_inner_text(comment: CodeComment) -> str:
    """Return a comment's inner text as the text scanner would collect it."""
    text = comment.text
    index = 2 if text.startswith("(*") else 0
    depth = 1
    pieces: list[str] = []
    length = len(text)
    while index < length and depth > 0:
        ch = text[index]
        next_ch = text[index + 1] if index + 1 < length else None
        if ch == "(" and next_ch == "*":
            depth += 1
            index += 2
            continue
        if ch == "*" and next_ch == ")":
            depth -= 1
            index += 2
            continue
        pieces.append(ch)
        index += 2 if ch == "\r" and next_ch == "\n" else 1
    return "".join(pieces)


@dataclass(frozen=True, slots=True)
class _DecodedSourceMap:
    """Decoded-text offsets and line starts for one compressed source file."""

    start_offsets: dict[int, int]
    line_starts: tuple[int, ...]


def _decoded_line_starts(text: str) -> tuple[int, ...]:
    starts = [0]
    index = 0
    length = len(text)
    while index < length:
        ch = text[index]
        if ch == "\r":
            index += 2 if index + 1 < length and text[index + 1] == "\n" else 1
            starts.append(index)
        elif ch == "\n":
            index += 1
            starts.append(index)
        else:
            index += 1
    return tuple(starts)


def _line_col_at(line_starts: tuple[int, ...], offset: int) -> tuple[int, int]:
    line_index = bisect_right(line_starts, offset) - 1
    return line_index + 1, offset - line_starts[line_index] + 1


def _decoded_source_map(path: Path, comments: tuple[_AstComment, ...]) -> _DecodedSourceMap | None:
    if not comments:
        return None
    try:
        parse_text = source_text_for_parse(path)
        if not is_compressed(parse_text):
            return None
        document = preprocess_source(parse_text)
    except (OSError, UnicodeError, ValueError):
        return None
    if document.is_identity():
        return None
    char_map = document.char_map or ()
    wanted = {entry.span.start for entry in comments}
    start_offsets: dict[int, int] = {}
    for norm_index, original_offset in enumerate(char_map):
        if original_offset in wanted:
            start_offsets[original_offset] = norm_index
            if len(start_offsets) == len(wanted):
                break
    if len(start_offsets) != len(wanted):
        return None
    return _DecodedSourceMap(
        start_offsets=start_offsets,
        line_starts=_decoded_line_starts(document.normalized_text),
    )


def _comment_end_position(span: SourceSpan, text: str) -> tuple[int, int]:
    """Return the one-based line and column just after one comment token."""
    line = span.line
    column = span.column
    index = 0
    length = len(text)
    while index < length:
        ch = text[index]
        if ch == "\r":
            line += 1
            column = 1
            index += 2 if index + 1 < length and text[index + 1] == "\n" else 1
        elif ch == "\n":
            line += 1
            column = 1
            index += 1
        else:
            column += 1
            index += 1
    return line, column


def _iter_ast_scan_hits(
    comments: Iterable[_AstComment],
    source_map: _DecodedSourceMap | None = None,
) -> Iterator[CommentScanHit]:
    for entry in sorted(comments, key=lambda item: item.span.start):
        comment = entry.comment
        inner_text = _comment_inner_text(comment)
        indicators = comment_code_indicators(inner_text)
        if not indicators:
            continue
        if source_map is None:
            start_line = entry.span.line
            start_col = entry.span.column
            start_offset = entry.span.start
            end_offset = entry.span.end
            end_line, end_col = _comment_end_position(entry.span, comment.text)
        else:
            start_offset = source_map.start_offsets[entry.span.start]
            end_offset = start_offset + len(comment.text)
            start_line, start_col = _line_col_at(source_map.line_starts, start_offset)
            end_line, end_col = _line_col_at(source_map.line_starts, end_offset)
        yield CommentScanHit(
            start_line=start_line,
            end_line=end_line,
            start_col=start_col,
            end_col=end_col,
            start_offset=start_offset,
            end_offset=end_offset,
            text=inner_text,
            indicators=indicators,
            module_path=entry.module_path,
            equation_name=entry.equation_name,
            sequence_name=entry.sequence_name,
            step_name=entry.step_name,
        )


def analyze_comment_code_files(
    paths: Iterable[Path],
    basepicture_name: str,
    *,
    module_paths_by_line: Mapping[tuple[str, int], tuple[str, ...]] | None = None,
    structure_index: CommentStructureIndex | None = None,
    ast_comments_by_source: Mapping[str, tuple[_AstComment, ...]] | None = None,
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
        source_name = identifier_key(path.name)
        ast_comments = ast_comments_by_source.get(source_name) if ast_comments_by_source is not None else None
        if ast_comments is not None:
            source_map = _decoded_source_map(path, ast_comments)
            scan_hits: Iterable[CommentScanHit] = _iter_ast_scan_hits(ast_comments, source_map)
        else:
            try:
                text = _read_source_text(path)
            except (OSError, UnicodeError, ValueError):
                continue
            scan_hits = find_comments_with_code(text)

        index = structure_index if structure_index is not None and structure_index.source_name == source_name else None

        for hit in scan_hits:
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
    comment_index = _comment_ast_index(source)
    return analyze_comment_code_files(
        paths,
        context.base_picture.header.name,
        module_paths_by_line=comment_index.module_paths_by_line,
        structure_index=comment_index.structure_index,
        ast_comments_by_source=comment_index.comments_by_source,
    )

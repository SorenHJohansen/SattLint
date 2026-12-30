# pyright: reportPrivateUsage=false
"""Behavior tests for the remaining Change Review seams.

These cover source lookup/decoding edges, fingerprint normalization variants,
relevance selection, artifact naming and failure cleanup, the loader's path and
source-size fallbacks, and the package snippet adapter.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

import pytest
from sattline_parser.ast import FuncCall, FuncCallStmt, VarTail

from sattlint.change_review import _snippet_fn, compute_relevance, compute_semantic_diff
from sattlint.change_review import loader as loader_module
from sattlint.change_review._ast_normalize import normalize_ast_value, statement_shape
from sattlint.change_review._code_model import BlockModel
from sattlint.change_review.artifacts import artifact_base_name, write_review_artifact
from sattlint.change_review.facts import SymbolFact
from sattlint.change_review.impact import (
    _combined_touch_reason,
    _dedupe_facts,
    _merge_reasons,
    _RelevanceBuilder,
)
from sattlint.change_review.loader import _resolve_entry_path, load_version_snapshot
from sattlint.change_review.review import ChangeReview, ReviewMetadata, ReviewSizeStats
from sattlint.change_review.semantic_diff import ChangeChange, ChangeKind
from sattlint.change_review.source import SourceTextProvider, source_key
from sattlint.config.types import ConfigDict
from sattlint.core.syntax import CodeMode
from sattlint.models.project_graph import ProjectGraph
from sattlint.models.project_view import ProjectView
from sattlint.parser_api import BasePicture
from sattlint.project import loading as project_loading
from tests.helpers.change_review_support import (
    DRAFT_PROGRAM,
    OFFICIAL_PROGRAM,
    build_cfg,
    load_pair,
)
from tests.helpers.parser_project_graph import blank_picture, project_graph_from_pictures

pytestmark = pytest.mark.unit

#: A second block reads and writes ``Flow`` while the changed block only reads
#: it, so the related block reports both directions.
READ_WRITE_OFFICIAL = OFFICIAL_PROGRAM.replace(
    "      Flow = 0;\n      ValveOpen = Flow > 0;",
    "      ValveOpen = Flow > 0;\n"
    "   EQUATIONBLOCK Watch COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n"
    "      ValveOpen = Flow;\n"
    "      Flow = 0;",
)
READ_WRITE_DRAFT = READ_WRITE_OFFICIAL.replace(
    "    ) : MODULEDEFINITION DateCode_ 1",
    "    ) : MODULEDEFINITION DateCode_ 2",
).replace("ValveOpen = Flow > 0;", "ValveOpen = Flow > 5;")

#: Two calls in one module make the call-signature scan iterate past a
#: non-matching module path.
CALLING_PROGRAM = OFFICIAL_PROGRAM.replace(
    "      Flow = 0;\n      ValveOpen = Flow > 0;",
    "      Flow = GetTime();\n      ValveOpen = GetTime() > 0;",
)


# ---------------------------------------------------------------------------
# Source lookup, decoding and declaration excerpts
# ---------------------------------------------------------------------------


def _source_provider(tmp_path: Path, *, name: str = "Unit.s", text: str = "a\nb") -> SourceTextProvider:
    path = tmp_path / name
    path.write_bytes(text.encode("windows-1252"))
    return SourceTextProvider({source_key(name, None): path})


def test_file_path_resolves_a_unique_name_and_needs_a_library_when_shared(tmp_path: Path) -> None:
    first = tmp_path / "First" / "Shared.s"
    second = tmp_path / "Second" / "Shared.s"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_text("first", encoding="cp1252")
    second.write_text("second", encoding="cp1252")
    provider = SourceTextProvider(
        {
            source_key("Shared.s", "FirstLib"): first,
            source_key("Shared.s", "SecondLib"): second,
        }
    )

    assert provider.file_path(None) is None
    assert provider.file_path("Shared.s", library="MissingLib") is None
    # The bare name is ambiguous, so it does not guess.
    assert provider.file_path("Shared.s") is None
    assert provider.file_path("Shared.s", library="FirstLib") == first


def test_file_path_returns_the_unique_bare_name_match(tmp_path: Path) -> None:
    provider = _source_provider(tmp_path)

    assert provider.file_path("Unit.s") == tmp_path / "Unit.s"


def test_text_returns_none_for_a_missing_name_or_unknown_library(tmp_path: Path) -> None:
    provider = _source_provider(tmp_path)

    assert provider.text(None) is None
    assert provider.text("Unit.s", library="OtherLib") is None
    assert provider.text("Unit.s") == "a\nb"


def test_snippet_rejects_unknown_and_unreadable_files(tmp_path: Path) -> None:
    provider = SourceTextProvider({source_key("Missing.s", None): tmp_path / "Missing.s"})

    assert provider.snippet("Unknown.s", 0, 1) is None
    assert provider.snippet("Missing.s", 0, 1) is None
    assert provider.snippet("Missing.s", 0, 1, library="OtherLib") is None


def test_line_count_distinguishes_missing_from_empty(tmp_path: Path) -> None:
    empty = _source_provider(tmp_path, name="Empty.s", text="")
    provider = SourceTextProvider(
        {
            **{source_key("Empty.s", None): tmp_path / "Empty.s"},
            source_key("Missing.s", None): tmp_path / "Missing.s",
        }
    )

    assert empty.line_count("Empty.s") == 0
    assert provider.line_count("Empty.s") == 0
    assert provider.line_count("Missing.s") is None
    assert provider.line_count(None) is None


def test_lines_handles_missing_names_unknown_files_and_reversed_ranges(tmp_path: Path) -> None:
    provider = _source_provider(tmp_path)

    assert provider.lines(None, 1, 1) is None
    assert provider.lines("Unknown.s", 1, 1) is None
    assert provider.lines("Unit.s", 5, 2) == ""
    assert provider.lines("Unit.s", 2, 2) == "b"


def test_declaration_snippet_prefers_the_span_then_falls_back_to_the_line(tmp_path: Path) -> None:
    provider = _source_provider(tmp_path, text="abc\ndef")

    assert provider.declaration_snippet(None, 0, 3, 1) is None
    assert provider.declaration_snippet("Unit.s", 0, 3, 2) == "abc"
    assert provider.declaration_snippet("Unit.s", None, None, 2) == "def"
    assert provider.declaration_snippet("Unit.s", None, None, None) is None
    assert provider.declaration_snippet("Unknown.s", None, None, 1) is None


# ---------------------------------------------------------------------------
# Fingerprint normalization
# ---------------------------------------------------------------------------


def test_parser_fingerprint_rejects_values_outside_the_model() -> None:
    with pytest.raises(TypeError):
        normalize_ast_value(b"x")


@dataclass(frozen=True)
class _UnregisteredModel:
    value: int


def test_statement_shape_collapses_leaf_values_to_their_type() -> None:
    assert statement_shape(7) == ("value", "int")
    assert statement_shape(()) == ("tuple", ())
    assert statement_shape(b"x") == ("other", "bytes")


def test_statement_shape_of_a_call_statement_keeps_the_call_skeleton() -> None:
    statement = FuncCallStmt(call=FuncCall(name="GetTime", args=()))

    assert statement_shape(statement) == (
        "callstmt",
        ("call", "GetTime", 0),
    )


def test_statement_shape_of_an_unrecognized_dataclass_keeps_its_kind() -> None:
    tail = VarTail(direction="in", value="X")

    assert statement_shape(tail) == (
        "dc",
        "VarTail",
        (("direction", ("value", "str")), ("value", ("value", "str"))),
    )
    assert statement_shape(_UnregisteredModel(3)) == ("dc", "_UnregisteredModel", (("value", ("value", "int")),))


def test_statement_shape_of_a_mapping_sorts_its_entries() -> None:
    assert statement_shape({"k": "v"}) == (
        "dict",
        ((("value", "str"), ("value", "str")),),
    )


def test_statement_shape_of_an_enum_keeps_the_type_name_only() -> None:
    class _Mode(StrEnum):
        OFFICIAL = "official"

    assert statement_shape(_Mode.OFFICIAL) == ("enum", "_Mode")


# ---------------------------------------------------------------------------
# Relevance selection
# ---------------------------------------------------------------------------


def test_a_block_that_reads_and_writes_the_changed_variable_says_both(tmp_path: Path) -> None:
    official, draft, _cfg = load_pair(tmp_path, READ_WRITE_OFFICIAL, READ_WRITE_DRAFT)
    changes = compute_semantic_diff(official, draft)

    relevance = compute_relevance(official, draft, changes)

    watch = next(block for block in relevance.relevant_blocks if block.name == "Watch")
    assert watch.role == "related"
    assert "Reads and writes Demo.Flow" in watch.reasons
    assert "Writes Demo.ValveOpen" in watch.reasons


@pytest.mark.parametrize(
    ("official_reason", "draft_reason", "expected"),
    [
        (None, None, None),
        (None, "Reads Flow", "Reads Flow"),
        ("Reads Flow", "Writes Flow", "Writes Flow"),
        ("Reads Flow", None, "No longer reads Flow (official revision)"),
    ],
)
def test_combined_touch_reason_reports_the_revision_that_still_touches(
    official_reason: str | None,
    draft_reason: str | None,
    expected: str | None,
) -> None:
    assert _combined_touch_reason(official_reason, draft_reason) == expected


def test_dedupe_facts_keeps_the_first_occurrence_in_order() -> None:
    first = SymbolFact(symbol="Demo.Flow", name="Flow", role="read", reason="direct", priority=90)
    duplicate = replace(first, role="produced", reason="written")
    other = SymbolFact(symbol="Demo.ValveOpen", name="ValveOpen", role="read", reason="direct", priority=90)

    assert _dedupe_facts([first, duplicate, other]) == (first, other)


@pytest.mark.parametrize(
    ("existing", "new", "expected"),
    [
        ("", "", ""),
        ("a", "b", "a; b"),
        ("a; b", "b", "a; b"),
        ("a; b; c", "a", "a; b; c"),
    ],
)
def test_merge_reasons_joins_unique_parts_in_order(existing: str, new: str, expected: str) -> None:
    assert _merge_reasons(existing, new) == expected


def test_dependency_reason_names_a_variable_the_block_never_touches() -> None:
    block = BlockModel(
        module_path=("Demo",),
        kind="equation",
        name="Main",
        statements=(),
        reads_keys=frozenset(),
        writes_keys=frozenset(),
        line_start=None,
        last_span=None,
        source_file="Demo.x",
    )

    assert _RelevanceBuilder._dependency_reason(block, ("demo", "flow")) == (
        "Used by selected block `Demo (equation Main)`"
    )


def test_callees_are_limited_to_the_changed_module(tmp_path: Path) -> None:
    official, draft, _cfg = load_pair(tmp_path, CALLING_PROGRAM, CALLING_PROGRAM)
    builder = _RelevanceBuilder(official, draft)

    assert [fact.symbol for fact in builder._callees_for(("Demo",), official)] == ["GetTime"]
    assert builder._callees_for(("Other",), official) == ()


def test_a_change_that_names_an_absent_block_has_no_containing_block(tmp_path: Path) -> None:
    official, draft, _cfg = load_pair(tmp_path, OFFICIAL_PROGRAM, DRAFT_PROGRAM)
    ghost = ChangeChange(
        symbol="Demo.Main",
        module_path=("Demo",),
        kind=ChangeKind.IMPLEMENTATION_CHANGED,
        detail="ghost block",
        block_kind="equation",
        block_name="Ghost",
    )

    relevance = compute_relevance(official, draft, [ghost])

    assert len(relevance.change_contexts) == 1
    index, context = relevance.change_contexts[0]
    assert index == 0
    assert context.containing_object == "Demo"
    assert context.containing_block is None
    assert context.related_blocks == ()


# ---------------------------------------------------------------------------
# Artifact naming and atomic writes
# ---------------------------------------------------------------------------


def _review_with_timestamp(generated_at: str) -> ChangeReview:
    return ChangeReview(
        metadata=ReviewMetadata(
            project="Demo",
            official_revision="official",
            draft_revision="draft",
            generated_at=generated_at,
        ),
        changes=(),
        context=(),
        variable_definitions=(),
        size_stats=ReviewSizeStats(
            total_project_source_size=0,
            selected_source_size=0,
            metadata_size=0,
            artifact_size=0,
            source_reduction_percent=0.0,
            semantic_change_count=0,
            relevant_block_count=0,
            relevant_variable_count=0,
            contextual_block_count=0,
        ),
    )


class _FixedDateTime(datetime):
    @classmethod
    def now(cls, tz: object = None) -> _FixedDateTime:
        return cls(2026, 11, 19, 10, 20, 30, 123456, tzinfo=UTC)


def test_artifact_name_uses_now_when_the_timestamp_cannot_be_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sattlint.change_review.artifacts.datetime", _FixedDateTime)

    assert artifact_base_name("Demo", "not-a-timestamp") == "Demo - Change Review - 2026-11-19 10-20-30.123456 UTC"


@pytest.mark.parametrize(
    ("generated_at", "expected"),
    [
        ("2026-11-19T10:20:30", "2026-11-19 10-20-30.000000 UTC"),
        ("2026-11-19T12:20:30+02:00", "2026-11-19 10-20-30.000000 UTC"),
    ],
)
def test_artifact_name_is_normalized_to_utc(generated_at: str, expected: str) -> None:
    assert artifact_base_name("Demo", generated_at) == f"Demo - Change Review - {expected}"


def test_a_failed_atomic_replace_removes_the_temp_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    review = _review_with_timestamp("2026-11-19T10:20:30Z")
    output_dir = tmp_path / "reviews"

    def _refuse_replace(source: object, destination: object) -> None:
        raise OSError(f"replace refused: {source} -> {destination}")

    monkeypatch.setattr("sattlint.change_review.artifacts.os.replace", _refuse_replace)

    with pytest.raises(OSError, match="replace refused"):
        write_review_artifact(review, output_dir)

    assert list(output_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# Version loader path and size fallbacks
# ---------------------------------------------------------------------------


def test_resolve_entry_path_uses_the_graph_source_path(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    source_path = Path(str(cfg["program_dir"])) / "Demo.x"
    graph = project_graph_from_pictures({"Demo": blank_picture("Demo")}, source_paths={"Demo": source_path})

    assert _resolve_entry_path(cfg, graph, "Demo", CodeMode.OFFICIAL) == source_path


@pytest.mark.parametrize(("mode", "suffix"), [(CodeMode.OFFICIAL, ".x"), (CodeMode.DRAFT, ".s")])
def test_resolve_entry_path_falls_back_to_the_program_directory(
    tmp_path: Path,
    mode: CodeMode,
    suffix: str,
) -> None:
    cfg = build_cfg(tmp_path)

    assert _resolve_entry_path(cfg, ProjectGraph(), "Demo", mode) == Path(str(cfg["program_dir"])) / f"Demo{suffix}"


def test_resolve_entry_path_falls_back_when_the_origin_has_no_source_path(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    graph = project_graph_from_pictures(
        {"Demo": blank_picture("Demo")},
        source_paths={"Demo": None},
        libraries={"Demo": "DemoLib"},
    )

    assert _resolve_entry_path(cfg, graph, "Demo", CodeMode.DRAFT) == Path(str(cfg["program_dir"])) / "Demo.s"


def test_load_version_snapshot_rejects_a_blank_mode(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unsupported change-review mode: ''"):
        load_version_snapshot(build_cfg(tmp_path), "Demo", mode="")


def test_a_missing_graph_source_file_stays_listed_but_adds_no_size(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = build_cfg(tmp_path)
    real_loader = project_loading.load_program_ast
    missing = (tmp_path / "ghost-missing-one.s", tmp_path / "ghost-missing-two.s")

    original_source_files = ProjectView.source_files

    def _fake_loader(config: ConfigDict, program_name: str) -> tuple[BasePicture, ProjectGraph]:
        root_bp, graph = real_loader(config, program_name)

        def _source_files(self: ProjectView) -> set[Path]:
            return set(original_source_files(self)) | set(missing)

        monkeypatch.setattr(ProjectView, "source_files", _source_files)
        return root_bp, graph

    monkeypatch.setattr(loader_module.project_loading, "load_program_ast", _fake_loader)

    version = load_version_snapshot(cfg, "Demo", mode="official")

    listed = set(version.source_files.values())
    assert set(missing) <= listed
    assert version.total_source_size == sum(path.stat().st_size for path in listed if path not in missing)


def test_a_source_file_that_cannot_be_measured_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = build_cfg(tmp_path)
    real_loader = project_loading.load_program_ast
    ghost = tmp_path / "ghost-stat.s"
    ghost.write_text("ghost", encoding="utf-8")
    real_stat = Path.stat

    def _guarded_stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        # The loader reads the size directly and treats a failed stat as an
        # unmeasurable file, so the ghost's first stat call is the size read.
        if self == ghost:
            raise OSError("stat refused")
        return real_stat(self, follow_symlinks=follow_symlinks)

    original_source_files = ProjectView.source_files

    def _fake_loader(config: ConfigDict, program_name: str) -> tuple[BasePicture, ProjectGraph]:
        root_bp, graph = real_loader(config, program_name)

        def _source_files(self: ProjectView) -> set[Path]:
            return set(original_source_files(self)) | {ghost}

        monkeypatch.setattr(ProjectView, "source_files", _source_files)
        monkeypatch.setattr(Path, "stat", _guarded_stat)
        return root_bp, graph

    monkeypatch.setattr(loader_module.project_loading, "load_program_ast", _fake_loader)

    version = load_version_snapshot(cfg, "Demo", mode="official")

    listed = set(version.source_files.values())
    assert ghost in listed
    assert version.total_source_size == sum(path.stat().st_size for path in listed if path != ghost)


# ---------------------------------------------------------------------------
# Package snippet adapter
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Span:
    start: int | None
    end: int | None


def test_the_package_snippet_adapter_requires_integer_span_offsets(tmp_path: Path) -> None:
    provider = _source_provider(tmp_path, text="abc\ndef")
    snippet = _snippet_fn(provider)

    assert snippet("Unit.s", None, _Span(start=0, end=None)) is None
    assert snippet("Unit.s", None, None) is None
    assert snippet("Unit.s", None, _Span(start=0, end=3)) == "abc"

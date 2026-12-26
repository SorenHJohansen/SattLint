# pyright: reportPrivateUsage=false
from __future__ import annotations

from dataclasses import replace
from typing import Literal

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    FrameModule,
    GraphicsBinding,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    SourceSpan,
    Variable,
)

from sattlint.analyzers.variables import VariablesAnalyzer
from sattlint.analyzers.variables import _variables_picture_display_support as picture_module
from sattlint.graphics.picture_display_paths import PictureDisplayOccurrence
from sattlint.graphics.picture_display_runtime_helpers import CompositeRecordOccurrence
from sattlint.graphics.validation import PictureDisplayPathRow, PictureDisplayRecord
from sattlint.resolution import AccessKind
from sattlint.utils.casefolding import identifier_key
from tests.helpers.graphics_attachments_support import graphics_attachments
from tests.helpers.variable_test_support import hdr, varref
from tests.helpers.variable_test_support import ns as _ns


def _base_picture(
    header: str = "Root",
    *,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
    moduletype_defs: list[ModuleTypeDef] | None = None,
    origin_file: str | None = None,
    origin_lib: str | None = None,
) -> BasePicture:
    return BasePicture(
        header=hdr(header),
        datatype_defs=[],
        moduletype_defs=moduletype_defs or [],
        localvariables=[],
        submodules=submodules or [],
        modulecode=None,
        moduledef=None,
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def _single_module(
    name: str,
    *,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
) -> SingleModule:
    return SingleModule(
        header=hdr(name),
        moduledef=None,
        moduleparameters=[],
        localvariables=[],
        submodules=submodules or [],
        modulecode=None,
        parametermappings=[],
    )


def _frame_module(name: str) -> FrameModule:
    return FrameModule(header=hdr(name), submodules=[], moduledef=None, modulecode=None)


def _instance(name: str, moduletype_name: str) -> ModuleTypeInstance:
    return ModuleTypeInstance(header=hdr(name), moduletype_name=moduletype_name, parametermappings=[])


def _moduletype(
    name: str,
    *,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None,
    origin_file: str | None = "ColumnLib.s",
    origin_lib: str | None = "ColumnLib",
) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[Variable(name="ColumnParam", datatype=ScalarDatatype.INTEGER)],
        localvariables=[Variable(name="ColumnLocal", datatype=ScalarDatatype.INTEGER)],
        submodules=submodules or [],
        moduledef=None,
        modulecode=None,
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def _span(line: int) -> SourceSpan:
    return SourceSpan(start=0, end=0, line=line, column=1)


def _row(
    *,
    index_token: str,
    index_value: int | None,
    kind: Literal["literal", "variable", "variable_invalid"],
    raw_text: str,
    line: int,
) -> PictureDisplayPathRow:
    return PictureDisplayPathRow(
        record_index=1,
        index_token=index_token,
        index_value=index_value,
        kind=kind,
        raw_text=raw_text,
        span=_span(line),
    )


def test_build_typedef_root_context_indexes_parameters_and_locals() -> None:
    moduletype = _moduletype("Column")
    analyzer = VariablesAnalyzer(_base_picture("BasePicture", moduletype_defs=[moduletype]))

    context = picture_module.build_typedef_root_context(
        analyzer,
        moduletype,
        ["BasePicture", "TypeDef:Column"],
    )

    assert context.env == {
        identifier_key("ColumnParam"): moduletype.moduleparameters[0],
        identifier_key("ColumnLocal"): moduletype.localvariables[0],
    }
    assert context.module_path == ["BasePicture", "TypeDef:Column"]
    assert context.display_module_path == ["BasePicture<BP>", "TypeDef:Column<TD>"]
    assert context.moduleparameter_keys == frozenset({identifier_key("ColumnParam")})
    assert context.current_library == "ColumnLib"
    assert context.current_file == "ColumnLib.s"
    assert context.parent_context is None
    assert analyzer.contexts_by_module_path[("BasePicture", "TypeDef:Column")] is context


def test_build_child_context_for_single_module_restores_builder_issues() -> None:
    child = _single_module("Child")
    analyzer = VariablesAnalyzer(_base_picture(submodules=[child]))
    parent_context = analyzer.context_builder.build_for_basepicture()
    issues_before = analyzer.context_builder.issues

    child_context, returned = picture_module._build_child_picture_display_context(
        analyzer,
        parent_context,
        child,
        ["Root", "Child"],
    )

    assert returned is child
    assert child_context.module_path == ["Root", "Child"]
    assert child_context.display_module_path == ["Root<BP>", "Child<SM>"]
    assert analyzer.context_builder.issues is issues_before


def test_build_child_context_for_frame_module_repaths_the_parent_context() -> None:
    analyzer = VariablesAnalyzer(_base_picture())
    parent_context = analyzer.context_builder.build_for_basepicture()
    frame = _frame_module("Frame")

    child_context, returned = picture_module._build_child_picture_display_context(
        analyzer,
        parent_context,
        frame,
        ["Root", "Frame"],
    )

    assert returned is frame
    assert child_context.module_path == ["Root", "Frame"]
    assert child_context.display_module_path == ["Root<BP>", "Frame<FM>"]


def test_build_child_context_for_module_instance_resolves_the_definition() -> None:
    moduletype = _moduletype("ChildType")
    instance = _instance("Inst", "ChildType")
    analyzer = VariablesAnalyzer(_base_picture(moduletype_defs=[moduletype], submodules=[instance]))
    parent_context = analyzer.context_builder.build_for_basepicture()
    issues_before = analyzer.context_builder.issues

    child_context, returned = picture_module._build_child_picture_display_context(
        analyzer,
        parent_context,
        instance,
        ["Root", "Inst"],
    )

    assert returned is moduletype
    assert child_context.display_module_path == ["Root<BP>", "Inst<MT:ChildType>"]
    assert analyzer.context_builder.issues is issues_before


def test_build_child_context_restores_builder_issues_when_resolution_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    analyzer = VariablesAnalyzer(_base_picture())
    parent_context = analyzer.context_builder.build_for_basepicture()
    issues_before = analyzer.context_builder.issues

    def _raise_missing(*_args: object, **_kwargs: object) -> None:
        raise ValueError("missing module type")

    monkeypatch.setattr(picture_module, "resolve_moduletype_def_strict", _raise_missing)

    with pytest.raises(ValueError, match="missing module type"):
        picture_module._build_child_picture_display_context(
            analyzer,
            parent_context,
            _instance("Inst", "MissingType"),
            ["Root", "Inst"],
        )

    assert analyzer.context_builder.issues is issues_before


def test_build_child_context_rejects_an_unknown_instance_and_restores_builder_issues() -> None:
    analyzer = VariablesAnalyzer(_base_picture())
    parent_context = analyzer.context_builder.build_for_basepicture()
    issues_before = analyzer.context_builder.issues

    with pytest.raises(ValueError, match="Unknown moduletype 'MissingType'"):
        picture_module._build_child_picture_display_context(
            analyzer,
            parent_context,
            _instance("Inst", "MissingType"),
            ["Root", "Inst"],
        )

    assert analyzer.context_builder.issues is issues_before


def test_seed_picture_display_context_returns_none_for_a_foreign_or_shallow_path() -> None:
    analyzer = VariablesAnalyzer(_base_picture("Root"))

    assert picture_module.seed_picture_display_context(analyzer, ["Other"]) is None


def test_seed_picture_display_context_builds_and_reuses_the_root_context() -> None:
    analyzer = VariablesAnalyzer(_base_picture("Root"))

    context = picture_module.seed_picture_display_context(analyzer, ["Root"])

    assert context is not None
    assert context.module_path == ["Root"]
    assert analyzer.contexts_by_module_path[("Root",)] is context
    assert picture_module.seed_picture_display_context(analyzer, ["Root"]) is context


def test_seed_picture_display_context_returns_none_for_an_unknown_root_typedef() -> None:
    analyzer = VariablesAnalyzer(_base_picture("BasePicture"))

    assert picture_module.seed_picture_display_context(analyzer, ["BasePicture", "TypeDef:Missing"]) is None


def test_seed_picture_display_context_builds_a_root_typedef_context() -> None:
    moduletype = _moduletype("Column", origin_file=None, origin_lib=None)
    analyzer = VariablesAnalyzer(_base_picture("BasePicture", moduletype_defs=[moduletype]))

    context = picture_module.seed_picture_display_context(analyzer, ["BasePicture", "TypeDef:Column"])

    assert context is not None
    assert context.module_path == ["BasePicture", "TypeDef:Column"]
    assert context.display_module_path == ["BasePicture<BP>", "TypeDef:Column<TD>"]


def test_seed_picture_display_context_walks_typedef_children() -> None:
    panel = _single_module("Panel")
    moduletype = _moduletype("Column", submodules=[panel], origin_file=None, origin_lib=None)
    analyzer = VariablesAnalyzer(_base_picture("BasePicture", moduletype_defs=[moduletype]))
    root_path = ("BasePicture", "TypeDef:Column")
    root_context = picture_module.build_typedef_root_context(analyzer, moduletype, list(root_path))

    context = picture_module.seed_picture_display_context(analyzer, ["BasePicture", "TypeDef:Column", "Panel"])

    assert context is not None
    assert context.module_path == ["BasePicture", "TypeDef:Column", "Panel"]
    assert context.display_module_path[-1] == "Panel<SM>"
    assert context.parent_context is root_context


def test_seed_picture_display_context_reuses_an_existing_typedef_child_context() -> None:
    inner = _single_module("Inner")
    panel = _single_module("Panel", submodules=[inner])
    moduletype = _moduletype("Column", submodules=[panel], origin_file=None, origin_lib=None)
    analyzer = VariablesAnalyzer(_base_picture("BasePicture", moduletype_defs=[moduletype]))
    root_path = ("BasePicture", "TypeDef:Column")
    root_context = picture_module.build_typedef_root_context(analyzer, moduletype, list(root_path))
    existing_panel_context = analyzer.repath_context(
        root_context,
        module_path=[*root_path, "Panel"],
        display_module_path=["BasePicture<BP>", "TypeDef:Column<TD>", "Panel<SM>"],
    )
    analyzer._contexts_by_module_path[(*root_path, "Panel")] = existing_panel_context

    context = picture_module.seed_picture_display_context(
        analyzer,
        ["BasePicture", "TypeDef:Column", "Panel", "Inner"],
    )

    assert context is not None
    assert context.module_path == ["BasePicture", "TypeDef:Column", "Panel", "Inner"]
    assert context.parent_context is existing_panel_context


def test_seed_picture_display_context_resolves_an_existing_instance_child_context() -> None:
    child_type = _moduletype("ChildType", submodules=[_single_module("Nested")])
    instance = _instance("Inst", "ChildType")
    moduletype = _moduletype(
        "Column",
        submodules=[instance],
        origin_file=None,
        origin_lib=None,
    )
    analyzer = VariablesAnalyzer(
        _base_picture("BasePicture", moduletype_defs=[moduletype, child_type]),
    )
    root_path = ("BasePicture", "TypeDef:Column")
    root_context = picture_module.build_typedef_root_context(analyzer, moduletype, list(root_path))
    existing_instance_context, _resolved = picture_module._build_child_picture_display_context(
        analyzer,
        root_context,
        instance,
        [*root_path, "Inst"],
    )
    analyzer._contexts_by_module_path[(*root_path, "Inst")] = existing_instance_context

    context = picture_module.seed_picture_display_context(
        analyzer,
        ["BasePicture", "TypeDef:Column", "Inst", "Nested"],
    )

    assert context is not None
    assert context.module_path == ["BasePicture", "TypeDef:Column", "Inst", "Nested"]
    assert context.parent_context is existing_instance_context


def test_seed_picture_display_context_returns_none_for_an_unknown_typedef_child() -> None:
    moduletype = _moduletype("Column", origin_file=None, origin_lib=None)
    analyzer = VariablesAnalyzer(_base_picture("BasePicture", moduletype_defs=[moduletype]))

    assert picture_module.seed_picture_display_context(analyzer, ["BasePicture", "TypeDef:Column", "Missing"]) is None


def test_seed_picture_display_context_returns_none_when_a_typedef_child_cannot_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel = _single_module("Panel")
    moduletype = _moduletype("Column", submodules=[panel], origin_file=None, origin_lib=None)
    analyzer = VariablesAnalyzer(_base_picture("BasePicture", moduletype_defs=[moduletype]))

    def _reject(*_args: object, **_kwargs: object) -> object:
        raise ValueError("no context")

    monkeypatch.setattr(picture_module, "_build_child_picture_display_context", _reject)

    assert picture_module.seed_picture_display_context(analyzer, ["BasePicture", "TypeDef:Column", "Panel"]) is None


def test_seed_picture_display_context_returns_none_when_a_cached_instance_cannot_resolve() -> None:
    instance = _instance("Inst", "MissingType")
    moduletype = _moduletype("Column", submodules=[instance], origin_file=None, origin_lib=None)
    analyzer = VariablesAnalyzer(_base_picture("BasePicture", moduletype_defs=[moduletype]))
    root_path = ("BasePicture", "TypeDef:Column")
    root_context = picture_module.build_typedef_root_context(analyzer, moduletype, list(root_path))
    cached_context = analyzer.repath_context(
        root_context,
        module_path=[*root_path, "Inst"],
        display_module_path=["BasePicture<BP>", "TypeDef:Column<TD>", "Inst<MT:MissingType>"],
    )
    analyzer._contexts_by_module_path[(*root_path, "Inst")] = cached_context

    assert (
        picture_module.seed_picture_display_context(analyzer, ["BasePicture", "TypeDef:Column", "Inst", "Nested"])
        is None
    )


def test_runtime_picture_display_context_rejects_empty_and_foreign_paths() -> None:
    analyzer = VariablesAnalyzer(_base_picture("Root"))

    assert picture_module._seed_runtime_picture_display_context(analyzer, []) is None
    assert picture_module._seed_runtime_picture_display_context(analyzer, ["Other"]) is None


def test_runtime_picture_display_context_builds_the_root_context() -> None:
    analyzer = VariablesAnalyzer(_base_picture("Root"))

    context = picture_module._seed_runtime_picture_display_context(analyzer, ["Root"])

    assert context is not None
    assert context.module_path == ["Root"]
    assert analyzer.contexts_by_module_path[("Root",)] is context


def test_runtime_picture_display_context_walks_single_module_children() -> None:
    analyzer = VariablesAnalyzer(_base_picture("Root", submodules=[_single_module("Child")]))

    context = picture_module._seed_runtime_picture_display_context(analyzer, ["Root", "Child"])

    assert context is not None
    assert context.display_module_path == ["Root<BP>", "Child<SM>"]
    assert analyzer.contexts_by_module_path[("Root", "Child")] is context
    assert picture_module._seed_runtime_picture_display_context(analyzer, ["Root", "Child"]) is context


def test_runtime_picture_display_context_walks_module_instance_children() -> None:
    moduletype = _moduletype("ChildType")
    analyzer = VariablesAnalyzer(
        _base_picture("Root", submodules=[_instance("Inst", "ChildType")], moduletype_defs=[moduletype]),
    )

    context = picture_module._seed_runtime_picture_display_context(analyzer, ["Root", "Inst"])

    assert context is not None
    assert context.display_module_path == ["Root<BP>", "Inst<MT:ChildType>"]
    assert picture_module._seed_runtime_picture_display_context(analyzer, ["Root", "Inst"]) is context


def test_runtime_picture_display_context_returns_none_for_a_missing_child() -> None:
    analyzer = VariablesAnalyzer(_base_picture("Root"))

    assert picture_module._seed_runtime_picture_display_context(analyzer, ["Root", "Missing"]) is None


def test_runtime_picture_display_context_returns_none_for_a_cached_unknown_instance() -> None:
    analyzer = VariablesAnalyzer(_base_picture("Root", submodules=[_instance("Inst", "MissingType")]))
    root_context = analyzer.context_builder.build_for_basepicture()
    analyzer._contexts_by_module_path[("Root",)] = root_context
    cached_context = analyzer.repath_context(
        root_context,
        module_path=["Root", "Inst"],
        display_module_path=["Root<BP>", "Inst<MT:MissingType>"],
    )
    analyzer._contexts_by_module_path[("Root", "Inst")] = cached_context

    assert picture_module._seed_runtime_picture_display_context(analyzer, ["Root", "Inst"]) is None


def test_record_picture_display_variable_occurrences_marks_index_rows_and_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marked_rows: list[tuple[str, AccessKind, bool]] = []
    marked_bindings: list[str] = []
    traces: list[tuple[str, dict[str, object]]] = []
    context = _ns(name="context")

    def _mark_ref_access(
        ref: str,
        _context: object,
        _path: list[str],
        kind: AccessKind,
        is_ui_read: bool = False,
    ) -> None:
        marked_rows.append((ref, kind, is_ui_read))

    def _trace(action: str, **data: object) -> None:
        traces.append((action, data))

    def _seed(_self: object, module_path: list[str]) -> object | None:
        return context if module_path[-1] != "Missing" else None

    def _mark_binding(_self: object, binding: GraphicsBinding, _context: object, _path: list[str]) -> int:
        marked_bindings.append(binding.raw_text)
        return 1

    helper = _ns(
        graphics_attachments=graphics_attachments(
            bindings=[
                GraphicsBinding(kind="var", raw_text="NoSpan", value=varref("NoSpan"), span=None),
                GraphicsBinding(kind="var", raw_text="Bound", value=varref("Bound"), span=_span(15)),
                GraphicsBinding(kind="var", raw_text="PathRow", value=varref("PathRow"), span=_span(12)),
                GraphicsBinding(kind="var", raw_text="Outside", value=varref("Outside"), span=_span(25)),
            ],
            picture_display_occurrences=[
                PictureDisplayOccurrence(
                    program_name="Root",
                    declaring_module_path=("Root", "Present"),
                    record=PictureDisplayRecord(
                        record_index=1,
                        record_start_line=10,
                        record_end_line=20,
                        path_row_lines=(12,),
                        path_rows=(
                            _row(index_token="Counter", index_value=None, kind="literal", raw_text="+Counter", line=10),
                            _row(index_token="none", index_value=None, kind="literal", raw_text="+None", line=11),
                            _row(index_token="Indexed", index_value=3, kind="literal", raw_text="+Indexed", line=13),
                            _row(index_token="", index_value=None, kind="variable", raw_text="Value", line=14),
                        ),
                    ),
                ),
                PictureDisplayOccurrence(
                    program_name="Root",
                    declaring_module_path=("Root", "Missing"),
                    record=PictureDisplayRecord(record_index=2, record_start_line=10, record_end_line=20),
                ),
            ],
        ),
        _mark_ref_access=_mark_ref_access,
        _trace=_trace,
    )
    monkeypatch.setattr(picture_module, "seed_picture_display_context", _seed)
    monkeypatch.setattr(picture_module, "_mark_graphics_binding_in_context", _mark_binding)

    picture_module.record_picture_display_variable_occurrences(helper)

    assert marked_rows == [
        ("Counter", AccessKind.READ, True),
        ("Value", AccessKind.READ, True),
    ]
    assert marked_bindings == ["Bound"]
    assert traces == [
        (
            "graphics-picture-display-variable-paths",
            {"occurrence_count": 2, "marked_count": 3},
        )
    ]


def test_record_picture_display_variable_occurrences_ignores_an_empty_attachment() -> None:
    traces: list[str] = []

    def _trace(action: str, **_data: object) -> None:
        traces.append(action)

    helper = _ns(
        graphics_attachments=graphics_attachments(),
        _trace=_trace,
    )

    picture_module.record_picture_display_variable_occurrences(helper)

    assert traces == []


def test_record_graphics_binding_occurrences_reuses_matches_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marked: list[tuple[str, object]] = []
    traces: list[tuple[str, dict[str, object]]] = []
    contexts: dict[tuple[str, ...], object] = {}
    root_context = _ns(name="root")
    occurrence_context = _ns(name="occurrence")
    attachments = graphics_attachments(
        bindings=[
            GraphicsBinding(kind="var", raw_text="Bound", value=varref("Bound"), span=_span(7)),
            GraphicsBinding(kind="var", raw_text="NoSpan", value=varref("NoSpan"), span=None),
        ],
    )

    def _build_for_basepicture() -> object:
        return root_context

    def _trace(action: str, **data: object) -> None:
        traces.append((action, data))

    def _seed(_self: object, module_path: list[str]) -> object | None:
        return occurrence_context if module_path[-1] != "Missing" else None

    def _mark_binding(_self: object, binding: GraphicsBinding, context: object, _path: list[str]) -> int:
        marked.append((binding.raw_text, context))
        return 1

    helper = _ns(
        graphics_attachments=replace(
            attachments,
            composite_occurrences=(
                CompositeRecordOccurrence(
                    record_index=1,
                    declaring_module_path=("Root", "Present"),
                    record_start_line=5,
                    record_end_line=10,
                ),
                CompositeRecordOccurrence(
                    record_index=2,
                    declaring_module_path=("Root", "Present"),
                    record_start_line=1,
                    record_end_line=20,
                ),
                CompositeRecordOccurrence(
                    record_index=3,
                    declaring_module_path=("Root", "Missing"),
                    record_start_line=1,
                    record_end_line=20,
                ),
            ),
        ),
        bp=_base_picture("Root"),
        context_builder=_ns(build_for_basepicture=_build_for_basepicture),
        contexts_by_module_path=contexts,
        _contexts_by_module_path=contexts,
        _trace=_trace,
    )
    monkeypatch.setattr(picture_module, "seed_picture_display_context", _seed)
    monkeypatch.setattr(picture_module, "_mark_graphics_binding_in_context", _mark_binding)

    picture_module.record_graphics_binding_occurrences(helper)

    assert marked == [("Bound", occurrence_context), ("NoSpan", root_context)]
    assert contexts[("Root",)] is root_context
    assert traces == [
        (
            "graphics-binding-occurrences",
            {"occurrence_count": 3, "binding_count": 2, "marked_count": 2},
        )
    ]


def test_graphics_expr_fallback_skips_ignored_duplicate_and_call_candidates() -> None:
    marked: list[tuple[str, AccessKind, bool]] = []

    def _mark_ref_access(
        ref: str,
        _context: object,
        _path: list[str],
        kind: AccessKind,
        is_ui_read: bool = False,
    ) -> None:
        marked.append((ref, kind, is_ui_read))

    helper = _ns(_mark_ref_access=_mark_ref_access)

    count = picture_module._mark_graphics_expr_fallback_reads(
        helper,
        "Foo + foo + Bar(1) + and + True + Foo",
        _ns(name="context"),
        ["Root"],
    )

    assert count == 1
    assert marked == [("Foo", AccessKind.READ, True)]


def test_graphics_binding_marking_dispatches_on_binding_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    walked: list[tuple[object, bool]] = []

    def _walk_stmt_or_expr(
        value: object,
        _context: object,
        _path: list[str],
        is_ui_read: bool = False,
    ) -> None:
        walked.append((value, is_ui_read))

    def _fallback_reads(*_args: object) -> int:
        return 5

    helper = _ns(_walk_stmt_or_expr=_walk_stmt_or_expr)
    context = _ns(name="context")
    monkeypatch.setattr(picture_module, "_mark_graphics_expr_fallback_reads", _fallback_reads)

    assert (
        picture_module._mark_graphics_binding_in_context(
            helper,
            _ns(kind="expr", value="Foo + Bar"),
            context,
            ["Root"],
        )
        == 5
    )
    assert (
        picture_module._mark_graphics_binding_in_context(
            helper,
            _ns(kind="var", value=varref("Demo")),
            context,
            ["Root"],
        )
        == 1
    )
    assert (
        picture_module._mark_graphics_binding_in_context(helper, _ns(kind="other", value=None), context, ["Root"]) == 0
    )
    assert len(walked) == 1
    assert walked[0][1] is True

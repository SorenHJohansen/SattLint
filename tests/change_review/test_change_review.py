# pyright: reportPrivateUsage=false
"""End-to-end Change Review tests: artifacts, output location, serialization."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeComment,
    CodeItem,
    Equation,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    Sequence,
    SFCBodyItem,
    SFCCodeBlocks,
    SFCStep,
    SFCTransition,
    Variable,
)
from sattline_parser.models.expressions import Assignment, VarRef

from sattlint.change_review import (
    ChangeChange,
    ChangeKind,
    ChangeReviewResult,
    build_change_review,
    compute_relevance,
    compute_semantic_diff,
    generate_change_review,
    review_to_markdown,
)
from sattlint.change_review._code_model import _iter_code_statements, build_code_model
from sattlint.change_review._project_view import ProjectVersionView
from sattlint.change_review.artifacts import write_review_artifact
from sattlint.change_review.review import (
    ChangeReview,
    ReviewMetadata,
    ReviewSizeStats,
    _end_line_for_span,
)
from sattlint.change_review.serialization.json_serializer import review_to_json
from sattlint.change_review.source import SourceTextProvider, source_key
from tests.helpers.change_review_support import (
    CONNECTION_PROGRAM,
    CONNECTION_PROGRAM_ALT_SOURCE,
    DRAFT_PROGRAM,
    FUNCTION_BLOCK_DRAFT,
    FUNCTION_BLOCK_OFFICIAL,
    OFFICIAL_PROGRAM,
    RECORD_FIELD_PROGRAM,
    build_cfg,
    load_pair,
    write_project,
)

pytestmark = pytest.mark.unit

_posix_only = pytest.mark.skipif(
    os.name != "posix",
    reason="Windows chmod only toggles the read-only bit, so permission bits cannot be asserted",
)


def test_generate_change_review_writes_only_html(tmp_path: Path):
    cfg = build_cfg(tmp_path)
    output_dir = tmp_path / "change-review"

    result: ChangeReviewResult = generate_change_review(cfg, "Demo", output_dir=output_dir)

    assert result.html_path.is_file()
    assert result.html_path.suffix == ".html"
    assert list(output_dir.iterdir()) == [result.html_path]

    review = result.review
    assert review.metadata.project == "Demo"
    assert review.size_stats.semantic_change_count >= 1
    assert review.size_stats.total_project_source_size > 0
    assert review.size_stats.selected_source_size > 0
    assert review.size_stats.artifact_size == result.html_path.stat().st_size
    assert review.size_stats.source_reduction_percent < 100.0


def test_configured_output_location_is_respected(tmp_path: Path):
    output_dir = tmp_path / "custom" / "nested"
    cfg = build_cfg(tmp_path, review_output_dir=str(output_dir))

    result = generate_change_review(cfg, "Demo", output_dir=output_dir)

    assert result.html_path.parent == output_dir
    assert output_dir.is_dir()


def test_html_shows_unified_diff_under_its_equation_block(tmp_path: Path):
    cfg = build_cfg(tmp_path)
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")
    html = result.html_path.read_text(encoding="utf-8")
    assert "<strong>Context:</strong> equation Main" in html
    assert "<summary>Equation block Main (1)</summary>" in html
    assert '<span class="remove">-ValveOpen = Flow &gt; 0</span>' in html
    assert '<span class="add">+ValveOpen = Flow &gt; 5</span>' in html


def test_html_groups_record_and_module_type_changes_by_sattline_section(tmp_path: Path):
    official = (
        RECORD_FIELD_PROGRAM.replace(
            "   RecType = RECORD DateCode_ 1",
            "   RecType = RECORD DateCode_ 2",
        )
        .replace(
            "   HolderType = MODULEDEFINITION DateCode_ 2",
            "   HolderType = MODULEDEFINITION DateCode_ 3",
        )
        .replace(
            '      Flag "state flag": boolean OpSave := True;',
            '      Flag "state flag": boolean OpSave := True;\n      Count: integer := 0;',
        )
        .replace(
            "   ModuleCode\n",
            "   GraphObjects :\n"
            "      RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n"
            "         OutlineColour : Colour0 = 5\n"
            "   ModuleCode\n",
        )
    )
    draft = (
        official.replace("   RecType = RECORD DateCode_ 2", "   RecType = RECORD DateCode_ 3")
        .replace(
            "   HolderType = MODULEDEFINITION DateCode_ 3",
            "   HolderType = MODULEDEFINITION DateCode_ 4",
        )
        .replace("boolean OpSave := True;", "boolean;")
        .replace("Count: integer := 0;", "Count: integer := 1;\n      EnableCheck: boolean;")
        .replace("   LOCALVARIABLES", "   MODULEPARAMETERS\n      AllowEmpty: boolean;\n   LOCALVARIABLES")
        .replace("Rec: RecType;", "Rec: RecType;\n      Ready: boolean;")
        .replace("Colour0 = 5", "Colour0 = 6")
        .replace("Rec.Flag = True;", "Rec.Flag = False;")
    )
    cfg = build_cfg(tmp_path)
    write_project(Path(str(cfg["program_dir"])), name="Demo", official_text=official, draft_text=draft)

    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    groups = {
        change.symbol: group.path
        for change, group in zip(result.review.changes, result.review.change_groups, strict=True)
    }
    for owner in ("HolderType.Rec", "Demo.Holder.Rec"):
        for field in ("Flag", "Count", "EnableCheck"):
            assert groups[f"{owner}.{field}"] == ("Records", "Record RecType")
    holder_entries = {
        change.detail: group.path
        for change, group in zip(result.review.changes, result.review.change_groups, strict=True)
        if change.symbol == "Demo.Holder"
    }
    assert holder_entries["Graph objects changed"] == ("Module types", "Module type HolderType", "GraphObjects")
    assert holder_entries["Expression changed"] == (
        "Module types",
        "Module type HolderType",
        "ModuleCode",
        "Equation block Eq",
    )
    assert groups["Demo.Holder.Ready"] == ("Module types", "Module type HolderType", "Local variables")
    html = result.html_path.read_text(encoding="utf-8")
    assert html.count("<summary>Record RecType (3)</summary>") == 1
    assert html.count("· Added · EnableCheck ") == 1
    assert "Holder.Rec.EnableCheck" not in html
    assert "HolderType.Rec.EnableCheck" not in html
    assert html.count('<span class="add">+Count: integer := 1;</span>') == 1
    assert html.count("· Added · AllowEmpty ") == 1
    assert html.count("· Added · Ready ") == 1
    assert "<summary>Module parameters (1)</summary>" in html
    assert "<summary>Local variables (1)</summary>" in html
    assert sum(change.symbol.endswith(".AllowEmpty") for change in result.review.changes) == 2
    assert html.count("<summary>Module type HolderType (") == 1
    assert "<input type='checkbox' value='graph_object_changed' checked> Graph object changed" in html
    assert "data-kind='graph_object_changed' data-symbol='HolderType'" in html
    assert '<span class="remove">-         OutlineColour : Colour0 = 5</span>' in html
    assert '<span class="add">+         OutlineColour : Colour0 = 6</span>' in html


@pytest.mark.parametrize("adding", [True, False])
def test_html_shows_changes_to_record_valued_fields(tmp_path: Path, adding: bool) -> None:
    source = RECORD_FIELD_PROGRAM.replace(
        "   RecType = RECORD",
        "   InnerType = RECORD DateCode_ 1\n      Active: boolean;\n   ENDDEF (*InnerType*);\n   RecType = RECORD",
    )
    with_field = source.replace("boolean OpSave := True;", "boolean OpSave := True;\n      Extra: InnerType;")
    official, draft = (source, with_field) if adding else (with_field, source)
    cfg = build_cfg(tmp_path)
    write_project(Path(str(cfg["program_dir"])), name="Demo", official_text=official, draft_text=draft)

    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    html = result.html_path.read_text(encoding="utf-8")
    style, sign = ("add", "+") if adding else ("remove", "-")
    assert "<summary>Record RecType (1)</summary>" in html
    assert f'<span class="{style}">{sign}Extra: InnerType;</span>' in html
    assert "Extra.Active" not in html


def test_retargeting_one_instance_does_not_hide_graphics_edits_to_its_old_type(tmp_path: Path) -> None:
    source = FUNCTION_BLOCK_OFFICIAL.replace(
        "   ModuleCode",
        "   GraphObjects :\n"
        "      RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n"
        "         OutlineColour : Colour0 = 5\n"
        "   ModuleCode",
    )
    module_type = source[source.index("   PumpType =") : source.index("\n\nLOCALVARIABLES")]
    official = source.replace(module_type, f"{module_type}\n{module_type.replace('PumpType', 'SpareType')}").replace(
        "Speed => SpeedRef);",
        "Speed => SpeedRef);\n"
        "   Second Invocation\n"
        "      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5\n"
        "       ) : PumpType (Speed => SpeedRef);",
    )
    draft = (
        official.replace(
            "    ) : MODULEDEFINITION DateCode_ 1",
            "    ) : MODULEDEFINITION DateCode_ 2",
            1,
        )
        .replace("   PumpType = MODULEDEFINITION DateCode_ 1", "   PumpType = MODULEDEFINITION DateCode_ 2", 1)
        .replace("Colour0 = 5", "Colour0 = 6", 1)
        .replace(") : PumpType (", ") : SpareType (", 1)
    )
    cfg = build_cfg(tmp_path)
    write_project(Path(str(cfg["program_dir"])), name="Demo", official_text=official, draft_text=draft)

    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    graphics = [
        (change, group)
        for change, group in zip(result.review.changes, result.review.change_groups, strict=True)
        if change.kind is ChangeKind.GRAPH_OBJECT_CHANGED
    ]
    [(change, group)] = graphics
    assert group.path == ("Module types", "Module type PumpType", "GraphObjects")
    assert "Colour0 = 5" in str(change.official)
    assert "Colour0 = 6" in str(change.draft)


def test_graphics_diff_omits_unchanged_objects(tmp_path: Path) -> None:
    official = OFFICIAL_PROGRAM.replace(
        "ModuleCode",
        "GraphObjects :\n"
        "   RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n"
        "      OutlineColour : Colour0 = 5\n"
        "   RectangleObject ( -0.5 , 0.5 ) ( 0.5 , -0.5 )\n"
        "ModuleCode",
    )
    draft = official.replace(
        "    ) : MODULEDEFINITION DateCode_ 1",
        "    ) : MODULEDEFINITION DateCode_ 2",
    ).replace("Colour0 = 5", "Colour0 = 6")
    cfg = build_cfg(tmp_path)
    write_project(Path(str(cfg["program_dir"])), name="Demo", official_text=official, draft_text=draft)

    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    html = result.html_path.read_text(encoding="utf-8")
    assert "Colour0 = 6" in html
    assert "-0.5 , 0.5" not in html


def test_html_metadata_size_excludes_only_source_rendered_in_the_report(tmp_path: Path) -> None:
    cfg = build_cfg(tmp_path)
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    assert result.review.size_stats.artifact_size - result.review.size_stats.metadata_size == len(
        b"ValveOpen = Flow &gt; 0ValveOpen = Flow &gt; 5"
    )


def test_adding_a_module_instance_does_not_repeat_its_type_declarations(tmp_path: Path):
    draft = FUNCTION_BLOCK_OFFICIAL.replace(
        "Speed => SpeedRef);",
        "Speed => SpeedRef);\n"
        "   Backup Invocation\n"
        "      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5\n"
        "       ) : PumpType (\n"
        "      Speed => SpeedRef);",
    )
    cfg = build_cfg(tmp_path)
    write_project(Path(str(cfg["program_dir"])), name="Demo", official_text=FUNCTION_BLOCK_OFFICIAL, draft_text=draft)

    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    html = result.html_path.read_text(encoding="utf-8")
    assert "<h2>Changes (1)</h2>" in html
    assert "<summary>Backup (1)</summary>" in html
    assert "Module added" in html
    assert "Module parameters" not in html
    assert "Local variables" not in html


def test_nested_module_type_parameter_is_shown_only_at_its_declaration(tmp_path: Path):
    wrapper = (
        "   WrapperType = MODULEDEFINITION DateCode_ 2\n"
        "   LOCALVARIABLES\n"
        "      NestedSpeed: real;\n"
        "   SUBMODULES\n"
        "      NestedPump Invocation\n"
        "         ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5\n"
        "          ) : PumpType (Speed => NestedSpeed);\n"
        "   ModuleDef\n"
        "   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\n"
        "   ENDDEF (*WrapperType*);"
    )
    official = FUNCTION_BLOCK_OFFICIAL.replace("ENDDEF (*PumpType*);", f"ENDDEF (*PumpType*);\n{wrapper}").replace(
        "Speed => SpeedRef);",
        "Speed => SpeedRef);\n   Wrapper Invocation\n      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5\n       ) : WrapperType;",
    )
    draft = official.replace("      Speed: real;", "      Speed: real;\n      EnableCheck: boolean;")
    cfg = build_cfg(tmp_path)
    write_project(Path(str(cfg["program_dir"])), name="Demo", official_text=official, draft_text=draft)

    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    assert any(change.symbol == "WrapperType.NestedPump.EnableCheck" for change in result.review.changes)
    html = result.html_path.read_text(encoding="utf-8")
    assert "<h2>Changes (1)</h2>" in html
    assert "<summary>Module type PumpType (1)</summary>" in html
    assert html.count("· Added · EnableCheck ") == 1
    assert "WrapperType" not in html


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("", "      RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n", "Graph objects added"),
        ("      RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n", "", "Graph objects removed"),
        (
            "      RectangleObject ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n",
            "\n      RectangleObject  ( -1.0 , 1.0 ) ( 1.0 , -1.0 )\n",
            None,
        ),
    ],
)
def test_graph_object_membership_changes_but_formatting_does_not(
    tmp_path: Path, before: str, after: str, expected: str | None
) -> None:
    def with_objects(objects: str, datecode: int) -> str:
        text = OFFICIAL_PROGRAM.replace(
            "    ) : MODULEDEFINITION DateCode_ 1",
            f"    ) : MODULEDEFINITION DateCode_ {datecode}",
        )
        return text.replace("ModuleCode\n", f"GraphObjects :\n{objects}ModuleCode\n") if objects else text

    official, draft, _cfg = load_pair(tmp_path, with_objects(before, 1), with_objects(after, 2))

    changes = compute_semantic_diff(official, draft)

    assert [change.detail for change in changes] == ([expected] if expected else [])


def test_markdown_source_fence_cannot_inject_a_heading():
    source = "Value = 1;\n   ```\n# Not a review heading\n   ```\nNext = 2;"
    review = ChangeReview(
        metadata=ReviewMetadata(
            project="Demo",
            official_revision="official",
            draft_revision="draft",
            generated_at="2026-11-19T10:20:30Z",
        ),
        changes=(
            ChangeChange(
                symbol="Value",
                module_path=("Demo",),
                kind=ChangeKind.ADDED,
                detail="added",
                draft=source,
            ),
        ),
        context=(),
        variable_definitions=(),
        size_stats=ReviewSizeStats(
            total_project_source_size=0,
            selected_source_size=0,
            metadata_size=0,
            artifact_size=0,
            source_reduction_percent=0.0,
            semantic_change_count=1,
            relevant_block_count=0,
            relevant_variable_count=0,
            contextual_block_count=0,
        ),
    )

    lines = review_to_markdown(review).splitlines()

    fences = [index for index, line in enumerate(lines) if line == "````"]
    heading = lines.index("# Not a review heading")
    assert len(fences) == 2
    assert fences[0] < heading < fences[1]


def test_context_and_size_statistics_remain_in_the_review_model(tmp_path: Path):
    cfg = build_cfg(tmp_path)
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")
    html = result.html_path.read_text(encoding="utf-8")
    for label in ("Review scope", "Relevant blocks and sequences", "Relevant variables", "Direct reads:"):
        assert label not in html
    assert result.review.context
    assert result.review.variable_definitions
    context = result.review.changes[0].semantic_context
    assert context is not None and context.reads
    assert result.review.size_stats.artifact_size > 0


def test_review_json_schema_separates_changes_blocks_and_definitions(tmp_path: Path):
    cfg = build_cfg(tmp_path)
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")
    payload = json.loads(review_to_json(result.review))
    assert set(payload) == {"metadata", "size_stats", "changes", "context", "variable_definitions"}
    for change in payload["changes"]:
        assert "symbol" in change and "kind" in change
    for block in payload["context"]:
        assert block.get("reasons")
    for fact in payload["variable_definitions"]:
        assert "reason" in fact


def test_no_static_analyzer_is_invoked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def _fail(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("Static analyzer invoked during Change Review generation")

    monkeypatch.setattr("sattlint.analyzers.registry.get_default_analyzer_catalog", _fail)
    cfg = build_cfg(tmp_path)
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")
    assert result.html_path.exists()


def test_function_block_change_produces_compact_review(tmp_path: Path):
    program_dir = tmp_path / "programs"
    write_project(program_dir, name="Demo", official_text=FUNCTION_BLOCK_OFFICIAL, draft_text=FUNCTION_BLOCK_DRAFT)
    cfg = build_cfg(tmp_path, program_dir=program_dir)
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")
    kinds = {change.kind.value for change in result.review.changes}
    assert "expression_changed" in kinds
    assert result.review.size_stats.source_reduction_percent > 50.0


def _large_program() -> str:
    header = (
        '"Syntax version 2.23, date: 2026-04-20-12:00:00.000 N"\n'
        '"Original file date: ---"\n'
        '"Program date: 2026-04-20-12:00:00.000, name: Demo"\n'
        "\n"
        "BasePicture Invocation\n"
        "   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0\n"
        "    ) : MODULEDEFINITION DateCode_ 1\n"
        "\n"
        "LOCALVARIABLES\n"
    )
    variables = "".join(f"   Var{i}: integer := {i};\n" for i in range(120))
    code: list[str] = ["\nModuleDef\nClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )\nModuleCode\n"]
    code.append("   EQUATIONBLOCK B0 COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n      Var0 = 0;\n")
    for i in range(1, 120):
        code.append(f"   EQUATIONBLOCK B{i} COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\n      Var{i} = Var{i - 1} + 1;\n")
    code.append("\nENDDEF (*BasePicture*);\n")
    return header + variables + "".join(code)


def test_context_is_far_smaller_than_project_for_large_program(tmp_path: Path):
    official = _large_program()
    draft = official.replace(
        "    ) : MODULEDEFINITION DateCode_ 1",
        "    ) : MODULEDEFINITION DateCode_ 2",
    ).replace("      Var1 = Var0 + 1;", "      Var1 = Var0 + 2;")

    official_version, draft_version, _cfg = load_pair(tmp_path, official, draft)
    provider = SourceTextProvider({**official_version.source_files, **draft_version.source_files})
    changes = compute_semantic_diff(official_version, draft_version)
    relevance = compute_relevance(official_version, draft_version, changes)
    review = build_change_review(official_version, draft_version, changes, relevance, snippet_provider=provider)
    assert review.size_stats.semantic_change_count == 1
    assert review.size_stats.selected_source_size < review.size_stats.total_project_source_size / 4


def test_metadata_overhead_is_compact(tmp_path: Path):
    cfg = build_cfg(tmp_path)
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")
    payload = json.loads(review_to_json(result.review))
    for change in payload["changes"]:
        context = change.get("semantic_context")
        if not context:
            continue
        assert all(isinstance(read, str) for read in context["direct_reads"])
        assert all(isinstance(write, str) for write in context["direct_writes"])
    facts = payload["variable_definitions"]
    symbols = [fact["symbol"] for fact in facts]
    assert len(symbols) == len(set(symbols))


def test_draft_and_official_programs_unused_when_unrelated(tmp_path: Path):
    assert OFFICIAL_PROGRAM != DRAFT_PROGRAM


def _moduletype(name: str, *, origin_file: str, origin_lib: str) -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[],
        localvariables=[Variable(name=f"{name}Value", datatype=ScalarDatatype.INTEGER)],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(sequences=[], equationblocks=[]),
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def test_change_review_snapshot_can_exclude_dependency_moduletypes(tmp_path: Path):
    root_type = _moduletype("RootType", origin_file="Demo.s", origin_lib="DemoLib")
    dependency_type = _moduletype("DependencyType", origin_file="Dependency.x", origin_lib="OtherLib")
    bp = BasePicture(
        header=ModuleHeader(name="Demo", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="Demo",
        moduletype_defs=[root_type, dependency_type],
        moduledef=ModuleDef(),
        origin_file="Demo.s",
        origin_lib="DemoLib",
    )

    view = ProjectVersionView.from_picture(
        bp,
        entry_file=tmp_path / "Demo.s",
        workspace_root=tmp_path,
        include_dependency_modules=False,
    )

    paths = {definition.canonical_path for definition in view.definitions}
    assert any(path.startswith("RootType") for path in paths)
    assert not any(path.startswith("DependencyType") for path in paths)


def test_comment_only_edit_keeps_statement_keys_stable() -> None:
    def _module_code(*, with_comments: bool) -> ModuleCode:
        sequence_nodes: list[SFCBodyItem] = []
        if with_comments:
            sequence_nodes.append(CodeComment(text="a note"))
        sequence_nodes.append(SFCStep(kind="step", name="Start", code=SFCCodeBlocks()))
        if with_comments:
            sequence_nodes.append(CodeComment(text="another note"))
        sequence_nodes.append(SFCTransition(name="Go", condition=True))
        equation_code: list[CodeItem] = []
        if with_comments:
            equation_code.append(CodeComment(text="equation note"))
        equation_code.append(Assignment(target=VarRef(name="X"), value=1))
        return ModuleCode(
            sequences=[
                Sequence(
                    name="Main",
                    type="SEQUENCE",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=sequence_nodes,
                )
            ],
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=equation_code,
                )
            ],
        )

    without_keys = [key for key, _statement, _kind, _span in _iter_code_statements(_module_code(with_comments=False))]
    with_keys = [key for key, _statement, _kind, _span in _iter_code_statements(_module_code(with_comments=True))]

    assert with_keys == without_keys


def test_artifacts_include_module_connection_changes(tmp_path: Path):
    program_dir = tmp_path / "programs"
    write_project(
        program_dir,
        name="Demo",
        official_text=CONNECTION_PROGRAM,
        draft_text=CONNECTION_PROGRAM_ALT_SOURCE,
    )
    cfg = build_cfg(tmp_path, program_dir=program_dir)
    result = generate_change_review(cfg, "Demo", output_dir=tmp_path / "out")

    connection_changes = [change for change in result.review.changes if change.kind is ChangeKind.CONNECTION_CHANGED]
    assert len(connection_changes) == 1
    assert connection_changes[0].official == "Open => StartCmd"
    assert connection_changes[0].draft == "Open => AltCmd"

    html = result.html_path.read_text(encoding="utf-8")
    assert "Connection &#x27;Open&#x27; changed" in html
    assert "Open =&gt; StartCmd" in html
    assert "Open =&gt; AltCmd" in html


WATCH_PROGRAM = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Flow: integer := 0;
   ValveOpen: boolean := False;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      ValveOpen = Flow > 0;
   EQUATIONBLOCK Watch COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Flow = Flow + 1;

ENDDEF (*BasePicture*);
"""

WATCH_PROGRAM_DRAFT = """\
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Demo"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 2

LOCALVARIABLES
   Flow: integer := 0;
   ValveOpen: boolean := False;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      ValveOpen = Flow > 5;
   EQUATIONBLOCK Watch COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      ValveOpen = False;

ENDDEF (*BasePicture*);
"""


def test_block_that_stopped_touching_a_variable_stays_in_context(tmp_path: Path):
    official, draft, _cfg = load_pair(tmp_path, WATCH_PROGRAM, WATCH_PROGRAM_DRAFT)
    provider = SourceTextProvider({**official.source_files, **draft.source_files})
    changes = compute_semantic_diff(official, draft)
    relevance = compute_relevance(official, draft, changes)
    review = build_change_review(official, draft, changes, relevance, snippet_provider=provider)

    watch_reasons = [reason for block in review.context if block.name == "Watch" for reason in block.reasons]
    assert any("No longer" in reason and "Flow" in reason for reason in watch_reasons)


def test_removed_call_is_not_listed_as_a_callee(tmp_path: Path):
    official_text = OFFICIAL_PROGRAM.replace(
        "    ) : MODULEDEFINITION DateCode_ 1",
        "    ) : MODULEDEFINITION DateCode_ 2",
    ).replace(
        "      ValveOpen = Flow > 0;",
        "      ValveOpen = Flow > 0;\n      Flow = GetTime();",
    )
    draft_text = OFFICIAL_PROGRAM.replace(
        "    ) : MODULEDEFINITION DateCode_ 1",
        "    ) : MODULEDEFINITION DateCode_ 3",
    ).replace(
        "      ValveOpen = Flow > 0;",
        "      ValveOpen = Flow > 5;",
    )
    official, draft, _cfg = load_pair(tmp_path, official_text, draft_text)
    changes = compute_semantic_diff(official, draft)
    relevance = compute_relevance(official, draft, changes)

    assert changes
    contexts = dict(relevance.change_contexts)
    for index, change in enumerate(changes):
        if change.kind is ChangeKind.REMOVED:
            continue
        context = contexts.get(index)
        if context is not None:
            assert "GetTime" not in {fact.symbol for fact in context.callees}


def test_selected_source_size_uses_utf8_bytes(tmp_path: Path):
    official_text = (
        OFFICIAL_PROGRAM.replace(
            "    ) : MODULEDEFINITION DateCode_ 1",
            "    ) : MODULEDEFINITION DateCode_ 2",
        )
        .replace(
            "   Flow: integer := 0;",
            '   Flow: integer := 0;\n   Msg: string := "Grüße";',
        )
        .replace("      Flow = 0;", '      Flow = 0;\n      Msg = "Grüße";')
    )
    draft_text = official_text.replace(
        "    ) : MODULEDEFINITION DateCode_ 2",
        "    ) : MODULEDEFINITION DateCode_ 3",
    ).replace('Msg = "Grüße";', 'Msg = "Grüße!";')
    official, draft, _cfg = load_pair(tmp_path, official_text, draft_text)
    provider = SourceTextProvider({**official.source_files, **draft.source_files})
    changes = compute_semantic_diff(official, draft)
    relevance = compute_relevance(official, draft, changes)
    review = build_change_review(official, draft, changes, relevance, snippet_provider=provider)

    sources = [
        text
        for block in review.context
        for text in (block.source, block.official_source, block.draft_source)
        if text is not None
    ]
    assert any(any(ord(character) > 127 for character in source) for source in sources)
    assert review.size_stats.selected_source_size == sum(len(source.encode("utf-8")) for source in sources)
    assert review.size_stats.selected_source_size > sum(len(source) for source in sources)


def test_context_reports_the_official_and_draft_location_of_a_changed_block(tmp_path: Path):
    official, draft, _cfg = load_pair(tmp_path, OFFICIAL_PROGRAM, DRAFT_PROGRAM)
    provider = SourceTextProvider({**official.source_files, **draft.source_files})
    changes = compute_semantic_diff(official, draft)
    relevance = compute_relevance(official, draft, changes)
    review = build_change_review(official, draft, changes, relevance, snippet_provider=provider)

    changed = next(block for block in review.context if block.role == "changed")
    assert changed.official_file == "Demo.x"
    assert changed.draft_file == "Demo.s"
    assert changed.official_line_start is not None
    assert changed.draft_line_start is not None


def test_relevant_block_stat_matches_the_blocks_the_review_renders(tmp_path: Path):
    official, draft, _cfg = load_pair(tmp_path, WATCH_PROGRAM, WATCH_PROGRAM_DRAFT)
    provider = SourceTextProvider({**official.source_files, **draft.source_files})
    changes = compute_semantic_diff(official, draft)
    relevance = compute_relevance(official, draft, changes)
    review = build_change_review(official, draft, changes, relevance, snippet_provider=provider)

    assert review.size_stats.relevant_block_count == len(review.context)


def test_ambiguous_root_module_type_fails_instead_of_picking_one(tmp_path: Path) -> None:
    first = _moduletype("Dup", origin_file="Demo.s", origin_lib="DemoLib")
    second = _moduletype("Dup", origin_file="nested/Demo.s", origin_lib="DemoLib")
    instance = ModuleTypeInstance(
        header=ModuleHeader(name="Unit", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduletype_name="Dup",
        parametermappings=[],
    )
    bp = BasePicture(
        header=ModuleHeader(name="Demo", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="Demo",
        moduletype_defs=[first, second],
        submodules=[instance],
        moduledef=ModuleDef(),
        origin_file="Demo.s",
        origin_lib="DemoLib",
    )
    view = ProjectVersionView.from_picture(
        bp,
        entry_file=tmp_path / "Demo.s",
        workspace_root=tmp_path,
        include_dependency_modules=False,
    )

    with pytest.raises(ValueError, match="Ambiguous module type 'Dup'"):
        build_code_model(view, include_dependency_modules=False)


def _review_with_timestamp(generated_at: str):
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


def test_artifact_names_use_the_review_utc_timestamp(tmp_path: Path):
    review = _review_with_timestamp("2026-11-19T10:20:30.123456+02:00")
    html_path, _ = write_review_artifact(review, tmp_path)
    assert html_path.name == "Demo - Change Review - 2026-11-19 08-20-30.123456 UTC.html"

    same_second = _review_with_timestamp("2026-11-19T08:20:30.654321+00:00")
    later_html, _ = write_review_artifact(same_second, tmp_path)
    assert later_html.name != html_path.name
    assert html_path.exists()


@_posix_only
def test_review_artifacts_are_owner_only(tmp_path: Path):
    review = _review_with_timestamp("2026-11-19T10:20:30Z")
    output_dir = tmp_path / "change-review"

    html_path, _ = write_review_artifact(review, output_dir)

    assert stat.S_IMODE(output_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(html_path.stat().st_mode) == 0o600


@_posix_only
def test_configured_review_directory_keeps_its_existing_mode(tmp_path: Path):
    review = _review_with_timestamp("2026-11-19T10:20:30Z")
    output_dir = tmp_path / "docs" / "reviews"
    output_dir.mkdir(parents=True)
    output_dir.chmod(0o755)

    html_path, _ = write_review_artifact(review, output_dir)

    assert stat.S_IMODE(output_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(html_path.stat().st_mode) == 0o600


@_posix_only
def test_missing_configured_review_directory_is_created_owner_only(tmp_path: Path):
    review = _review_with_timestamp("2026-11-19T10:20:30Z")
    output_dir = tmp_path / "configured" / "reviews"

    write_review_artifact(review, output_dir)

    assert stat.S_IMODE(output_dir.stat().st_mode) == 0o700


@_posix_only
def test_default_review_directory_is_narrowed_when_it_exists_broader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    review = _review_with_timestamp("2026-11-19T10:20:30Z")
    output_dir = tmp_path / "change-review"
    output_dir.mkdir()
    output_dir.chmod(0o755)
    monkeypatch.setattr(
        "sattlint.config.review_paths.get_change_review_dir_location",
        lambda: output_dir,
    )

    html_path, _ = write_review_artifact(review, output_dir)

    assert stat.S_IMODE(output_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(html_path.stat().st_mode) == 0o600


@_posix_only
def test_default_review_directory_is_created_owner_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    review = _review_with_timestamp("2026-11-19T10:20:30Z")
    output_dir = tmp_path / "change-review"
    monkeypatch.setattr(
        "sattlint.config.review_paths.get_change_review_dir_location",
        lambda: output_dir,
    )

    write_review_artifact(review, output_dir)

    assert stat.S_IMODE(output_dir.stat().st_mode) == 0o700


@_posix_only
def test_refused_directory_narrowing_does_not_abort_generation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    review = _review_with_timestamp("2026-11-19T10:20:30Z")
    output_dir = tmp_path / "change-review"
    output_dir.mkdir()
    output_dir.chmod(0o755)
    monkeypatch.setattr(
        "sattlint.config.review_paths.get_change_review_dir_location",
        lambda: output_dir,
    )

    def _refuse_chmod(_path: Path, _mode: int, *, follow_symlinks: bool = True) -> None:
        raise PermissionError("read-only filesystem")

    monkeypatch.setattr(Path, "chmod", _refuse_chmod)

    html_path, _ = write_review_artifact(review, output_dir)

    assert html_path.is_file()
    assert stat.S_IMODE(html_path.stat().st_mode) == 0o600


def _span_provider(tmp_path: Path, text: str) -> SourceTextProvider:
    path = tmp_path / "Span.s"
    path.write_bytes(text.encode("windows-1252"))
    return SourceTextProvider({source_key("Span.s", None): path})


def test_end_line_for_span_counts_crlf_lf_and_lone_cr(tmp_path: Path) -> None:
    provider = _span_provider(tmp_path, "a\r\nb\rc\nd")

    assert _end_line_for_span(provider, "Span.s", 1, 0, 1) == 1
    assert _end_line_for_span(provider, "Span.s", 1, 0, 4) == 2
    assert _end_line_for_span(provider, "Span.s", 2, 3, 6) == 3
    assert _end_line_for_span(provider, "Span.s", 3, 5, 8) == 4


def test_end_line_for_span_returns_none_or_the_span_line_on_missing_input(tmp_path: Path) -> None:
    provider = _span_provider(tmp_path, "a\r\nb")

    assert _end_line_for_span(provider, "Span.s", None, 0, 1) is None
    assert _end_line_for_span(provider, "Span.s", 4, None, 1) == 4
    assert _end_line_for_span(provider, "Span.s", 4, 1, None) == 4
    assert _end_line_for_span(provider, "Span.s", 4, 1, 1) == 4
    assert _end_line_for_span(provider, "Span.s", 4, 0, 500) == 4


def test_lone_cr_block_excerpt_keeps_every_line(tmp_path: Path) -> None:
    source = "   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :\r      X = 1;\r      Y = 2;\r   ENDEQUATIONBLOCK;"
    provider = _span_provider(tmp_path, source)
    first = source.index("X = 1;")
    last = source.index("Y = 2;") + len("Y = 2;")

    end_line = _end_line_for_span(provider, "Span.s", 2, first, last)
    excerpt = provider.lines("Span.s", 1, end_line if end_line is not None else 1)

    assert end_line == 3
    assert excerpt is not None
    assert "X = 1;" in excerpt
    assert "Y = 2;" in excerpt


def test_artifact_name_avoids_overwriting_an_existing_report(tmp_path: Path) -> None:
    review = _review_with_timestamp("2026-11-19T10:20:30Z")

    first, _ = write_review_artifact(review, tmp_path)
    second, _ = write_review_artifact(review, tmp_path)

    assert second != first
    assert first.exists()
    assert second.exists()

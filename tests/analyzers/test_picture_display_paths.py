from pathlib import Path

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    Equation,
    FrameModule,
    ModuleCode,
    ModuleDef,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    SourceSpan,
    Variable,
)
from sattline_parser.models.expressions import FuncCall, FuncCallStmt, VarRef

from sattlint.analyzers.picture_display_paths import analyze_picture_display_paths
from sattlint.analyzers.string_inference import ExactStringInferenceEngine, StringProvenanceSegment
from sattlint.config.string_capacities import STANDARD_STRING_CAPACITIES
from sattlint.graphics.picture_display_paths import (
    PictureDisplayOccurrence,
    resolve_picture_display_path,
)
from sattlint.graphics.validation import PictureDisplayPathRow, PictureDisplayRecord
from sattlint.models.project_graph import GraphicsAttachments, ProjectGraph
from tests.helpers.graphics_attachments_support import graph_with_attachments, graphics_attachments
from tests.helpers.parser_project_graph import project_graph_from_pictures
from tests.helpers.picture_display_paths_support import (
    base_picture_with_leading_dash_paths,
    base_picture_with_single_chain,
)

ROOT_PATH_STEP = "0"


def _graph_with_attachments(base_picture: BasePicture, attachments: GraphicsAttachments) -> ProjectGraph:
    return graph_with_attachments(base_picture, attachments)


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def test_wmf_asset_that_exists_on_disk_is_a_silent_skip(tmp_path: Path) -> None:
    (tmp_path / "nne_blue_web.wmf").write_bytes(b"asset")
    bp = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="Root",
        moduledef=ModuleDef(),
        origin_file=str(tmp_path / "Root.s"),
    )

    resolution = resolve_picture_display_path(
        "scr:nne_blue_web.wmf",
        base_picture=bp,
        declaring_module_path=["Root"],
    )

    assert resolution.ok
    assert resolution.failure_reason is None
    assert resolution.detail is None
    assert resolution.resolved_module_path == ("Root",)


def test_wmf_asset_that_is_missing_is_a_silent_skip(tmp_path: Path) -> None:
    bp = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="Root",
        moduledef=ModuleDef(),
        origin_file=str(tmp_path / "Root.s"),
    )

    resolution = resolve_picture_display_path(
        "scr:missing.wmf",
        base_picture=bp,
        declaring_module_path=["Root"],
    )

    assert resolution.ok
    assert resolution.failure_reason is None
    assert resolution.detail is None
    assert resolution.resolved_module_path == ("Root",)


def _string_length_call(name: str) -> FuncCall:
    return FuncCall(name="StringLength", args=(VarRef(name=name),))


def _build_operation_path_base_picture() -> BasePicture:
    path_builder = ModuleTypeDef(
        name="PathBuilder",
        origin_file="Root.s",
        moduleparameters=[
            Variable(name="Prefix", datatype=ScalarDatatype.STRING),
            Variable(name="Name", datatype=ScalarDatatype.IDENTSTRING),
            Variable(name="Paths", datatype="PathsType"),
        ],
        localvariables=[Variable(name="BuilderStatus", datatype=ScalarDatatype.INTEGER)],
        moduledef=ModuleDef(),
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[
                        FuncCallStmt(call=FuncCall(name="ClearString", args=(_varref("Paths.OperationPath"),))),
                        FuncCallStmt(
                            call=FuncCall(
                                name="InsertString",
                                args=(
                                    _varref("Paths.OperationPath"),
                                    _varref("Prefix"),
                                    _string_length_call("Prefix"),
                                    _varref("BuilderStatus"),
                                ),
                            )
                        ),
                        FuncCallStmt(
                            call=FuncCall(
                                name="InsertString",
                                args=(
                                    _varref("Paths.OperationPath"),
                                    _varref("Name"),
                                    _string_length_call("Name"),
                                    _varref("BuilderStatus"),
                                ),
                            )
                        ),
                    ],
                )
            ]
        ),
    )

    return BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="Root",
        moduledef=ModuleDef(),
        origin_file="Root.s",
        moduletype_defs=[path_builder],
        submodules=[
            SingleModule(
                header=ModuleHeader(name="UnitControl", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduledef=ModuleDef(),
                localvariables=[
                    Variable(name="Paths", datatype="PathsType"),
                    Variable(name="OprPath", datatype=ScalarDatatype.STRING, init_value="+L2+Operations+L2*"),
                    Variable(
                        name="FyldOprName",
                        datatype=ScalarDatatype.IDENTSTRING,
                        const=True,
                        init_value="FyldAppl",
                    ),
                ],
                submodules=[
                    ModuleTypeInstance(
                        header=ModuleHeader(name="Builder", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                        moduletype_name="PathBuilder",
                        parametermappings=[
                            ParameterMapping(
                                target=_varref("Prefix"),
                                source_type=MappingSource.VARIABLE,
                                is_duration=False,
                                is_source_global=False,
                                source=_varref("OprPath"),
                                source_literal=None,
                            ),
                            ParameterMapping(
                                target=_varref("Name"),
                                source_type=MappingSource.VARIABLE,
                                is_duration=False,
                                is_source_global=False,
                                source=_varref("FyldOprName"),
                                source_literal=None,
                            ),
                            ParameterMapping(
                                target=_varref("Paths"),
                                source_type=MappingSource.VARIABLE,
                                is_duration=False,
                                is_source_global=False,
                                source=_varref("Paths"),
                                source_literal=None,
                            ),
                        ],
                    )
                ],
            )
        ],
    )


def test_picture_display_path_analyzer_reports_unresolved_paths() -> None:
    base_picture = base_picture_with_single_chain()
    base_picture_attachments = graphics_attachments(
        picture_display_occurrences=[
            PictureDisplayOccurrence(
                program_name="Root",
                declaring_module_path=("Root",),
                record=PictureDisplayRecord(
                    record_index=1,
                    record_start_line=1,
                    record_end_line=5,
                    path_rows=(
                        PictureDisplayPathRow(
                            record_index=1,
                            index_token=ROOT_PATH_STEP,
                            index_value=0,
                            kind="literal",
                            raw_text="+MissingPanel",
                            span=SourceSpan(start=0, end=0, line=1, column=1),
                        ),
                    ),
                ),
            )
        ]
    )

    report = analyze_picture_display_paths(
        base_picture,
        string_capacities=STANDARD_STRING_CAPACITIES,
        graph=_graph_with_attachments(base_picture, base_picture_attachments),
    )

    assert len(report.issues) == 1
    assert report.issues[0].module_path == ["Root"]
    assert (
        report.issues[0].message == "PictureDisplay in module 'Root' path '+MissingPanel' could not be resolved: "
        "module 'MissingPanel' was not found under 'Root'"
    )


def test_picture_display_path_analyzer_marks_library_target_findings_as_info() -> None:
    base_picture = base_picture_with_single_chain()
    base_picture_attachments = graphics_attachments(
        picture_display_occurrences=[
            PictureDisplayOccurrence(
                program_name="Root",
                declaring_module_path=("Root",),
                record=PictureDisplayRecord(
                    record_index=1,
                    record_start_line=1,
                    record_end_line=5,
                    path_rows=(
                        PictureDisplayPathRow(
                            record_index=1,
                            index_token=ROOT_PATH_STEP,
                            index_value=0,
                            kind="literal",
                            raw_text="+MissingPanel",
                            span=SourceSpan(start=0, end=0, line=1, column=1),
                        ),
                    ),
                ),
            )
        ]
    )

    report = analyze_picture_display_paths(
        base_picture,
        string_capacities=STANDARD_STRING_CAPACITIES,
        graph=_graph_with_attachments(base_picture, base_picture_attachments),
        analyzed_target_is_library=True,
    )

    assert len(report.issues) == 1


def test_picture_display_path_analyzer_library_target_reports_intra_library_failures() -> None:
    base_picture = base_picture_with_single_chain()
    base_picture_attachments = graphics_attachments(
        picture_display_occurrences=[
            PictureDisplayOccurrence(
                program_name="Root",
                declaring_module_path=("Root",),
                record=PictureDisplayRecord(
                    record_index=1,
                    record_start_line=1,
                    record_end_line=5,
                    path_rows=(
                        PictureDisplayPathRow(
                            record_index=1,
                            index_token=ROOT_PATH_STEP,
                            index_value=0,
                            kind="literal",
                            raw_text="+MissingPanel",
                            span=SourceSpan(start=0, end=0, line=1, column=1),
                        ),
                    ),
                ),
            )
        ]
    )

    report = analyze_picture_display_paths(
        base_picture,
        string_capacities=STANDARD_STRING_CAPACITIES,
        graph=_graph_with_attachments(base_picture, base_picture_attachments),
        analyzed_target_is_library=True,
    )

    assert len(report.issues) == 1
    assert report.issues[0].kind == "picture_display_paths.unresolved"
    assert (report.issues[0].data or {}).get("failure_reason") == "missing_named_child"


def test_picture_display_path_analyzer_library_target_suppresses_above_base_but_reports_program_coupling() -> None:
    base_picture = base_picture_with_single_chain()
    base_picture_attachments = graphics_attachments(
        picture_display_occurrences=[
            PictureDisplayOccurrence(
                program_name="Root",
                declaring_module_path=("Root",),
                record=PictureDisplayRecord(
                    record_index=1,
                    record_start_line=1,
                    record_end_line=5,
                    path_rows=(
                        PictureDisplayPathRow(
                            record_index=1,
                            index_token="-",
                            index_value=0,
                            kind="literal",
                            raw_text="-Test",
                            span=SourceSpan(start=0, end=0, line=1, column=1),
                        ),
                        PictureDisplayPathRow(
                            record_index=2,
                            index_token="+",
                            index_value=0,
                            kind="literal",
                            raw_text="+External:Program:*Panel",
                            span=SourceSpan(start=0, end=0, line=1, column=1),
                        ),
                    ),
                ),
            )
        ]
    )

    report = analyze_picture_display_paths(
        base_picture,
        string_capacities=STANDARD_STRING_CAPACITIES,
        graph=_graph_with_attachments(base_picture, base_picture_attachments),
        analyzed_target_is_library=True,
    )

    assert len(report.issues) == 1
    assert report.issues[0].kind == "picture_display_paths.unresolved"
    assert (report.issues[0].data or {}).get("failure_reason") == "missing_program"


def test_picture_display_path_analyzer_ignores_resolved_paths() -> None:
    base_picture = base_picture_with_single_chain()
    base_picture_attachments = graphics_attachments(
        picture_display_occurrences=[
            PictureDisplayOccurrence(
                program_name="Root",
                declaring_module_path=("Root",),
                record=PictureDisplayRecord(
                    record_index=1,
                    record_start_line=1,
                    record_end_line=5,
                    path_rows=(
                        PictureDisplayPathRow(
                            record_index=1,
                            index_token=ROOT_PATH_STEP,
                            index_value=0,
                            kind="literal",
                            raw_text="++Panel",
                            span=SourceSpan(start=0, end=0, line=1, column=1),
                        ),
                    ),
                ),
            )
        ]
    )

    report = analyze_picture_display_paths(
        base_picture,
        string_capacities=STANDARD_STRING_CAPACITIES,
        graph=_graph_with_attachments(base_picture, base_picture_attachments),
    )

    assert report.issues == []


def _ambiguous_suffix_base_picture() -> BasePicture:
    def module(
        name: str, submodules: list[SingleModule | FrameModule | ModuleTypeInstance] | None = None
    ) -> SingleModule:
        return SingleModule(
            header=ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
            moduledef=ModuleDef(),
            submodules=submodules or [],
        )

    return BasePicture(
        header=ModuleHeader(name="BasePicture", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="BasePicture",
        moduledef=ModuleDef(),
        submodules=[
            module("Short", [module("A", [module("B", [module("C")])])]),
            module("Long", [module("S", [module("A", [module("B", [module("C", [module("Target")])])])])]),
        ],
    )


def test_picture_display_path_analyzer_reports_ambiguous_declaring_module() -> None:
    base_picture = _ambiguous_suffix_base_picture()
    base_picture_attachments = graphics_attachments(
        picture_display_occurrences=[
            PictureDisplayOccurrence(
                program_name="BasePicture",
                declaring_module_path=("BasePicture", "Missing", "Parent", "A", "B", "C"),
                record=PictureDisplayRecord(
                    record_index=1,
                    record_start_line=1,
                    record_end_line=2,
                    path_rows=(
                        PictureDisplayPathRow(
                            record_index=1,
                            index_token=ROOT_PATH_STEP,
                            index_value=0,
                            kind="literal",
                            raw_text="+Target",
                            span=SourceSpan(start=0, end=0, line=1, column=1),
                        ),
                    ),
                ),
            )
        ]
    )

    report = analyze_picture_display_paths(
        base_picture,
        string_capacities=STANDARD_STRING_CAPACITIES,
        graph=_graph_with_attachments(base_picture, base_picture_attachments),
    )

    assert len(report.issues) == 1
    issue = report.issues[0]
    assert issue.kind == "picture_display_paths.unresolved"
    assert (issue.data or {}).get("failure_reason") == "ambiguous_declaring_module"
    assert "matches several modules" in issue.message


def test_picture_display_path_analyzer_reports_generic_variable_path_candidates() -> None:
    base_picture = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="Root",
        moduledef=ModuleDef(),
        localvariables=[
            Variable(name="DisplayPath", datatype=ScalarDatatype.STRING),
            Variable(name="Prefix", datatype=ScalarDatatype.STRING, init_value="+"),
            Variable(name="PanelName", datatype=ScalarDatatype.IDENTSTRING, init_value="MissingPanel"),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[
                        FuncCallStmt(call=FuncCall(name="ClearString", args=(_varref("DisplayPath"),))),
                        FuncCallStmt(
                            call=FuncCall(
                                name="InsertString",
                                args=(
                                    _varref("DisplayPath"),
                                    _varref("Prefix"),
                                    _string_length_call("Prefix"),
                                    _varref("Status"),
                                ),
                            )
                        ),
                        FuncCallStmt(
                            call=FuncCall(
                                name="InsertString",
                                args=(
                                    _varref("DisplayPath"),
                                    _varref("PanelName"),
                                    _string_length_call("PanelName"),
                                    _varref("Status"),
                                ),
                            )
                        ),
                    ],
                )
            ]
        ),
    )
    base_picture_attachments = graphics_attachments(
        picture_display_occurrences=[
            PictureDisplayOccurrence(
                program_name="Root",
                declaring_module_path=("Root",),
                record=PictureDisplayRecord(
                    record_index=1,
                    record_start_line=1,
                    record_end_line=5,
                    path_rows=(
                        PictureDisplayPathRow(
                            record_index=1,
                            index_token=str(1),
                            index_value=1,
                            kind="variable",
                            raw_text="DisplayPath",
                            span=SourceSpan(start=0, end=0, line=1, column=1),
                        ),
                    ),
                ),
            )
        ]
    )

    report = analyze_picture_display_paths(
        base_picture,
        string_capacities=STANDARD_STRING_CAPACITIES,
        graph=_graph_with_attachments(base_picture, base_picture_attachments),
    )

    assert len(report.issues) == 1
    assert "DisplayPath" in report.issues[0].message
    assert "+MissingPanel" in report.issues[0].message


def test_picture_display_path_analyzer_reports_unresolved_operationpath_candidate_from_oprframe_name() -> None:
    base_picture = _build_operation_path_base_picture()
    base_picture_attachments = graphics_attachments(
        picture_display_occurrences=[
            PictureDisplayOccurrence(
                program_name="Root",
                declaring_module_path=("Root", "UnitControl"),
                record=PictureDisplayRecord(
                    record_index=1,
                    record_start_line=1,
                    record_end_line=5,
                    path_rows=(
                        PictureDisplayPathRow(
                            record_index=1,
                            index_token=str(1),
                            index_value=1,
                            kind="variable",
                            raw_text="Paths.OperationPath",
                            span=SourceSpan(start=0, end=0, line=1, column=1),
                        ),
                    ),
                ),
            )
        ]
    )

    report = analyze_picture_display_paths(
        base_picture,
        string_capacities=STANDARD_STRING_CAPACITIES,
        graph=_graph_with_attachments(base_picture, base_picture_attachments),
    )

    assert len(report.issues) == 1
    assert "Paths.OperationPath" in report.issues[0].message
    assert "+L2+Operations+L2*FyldAppl" in report.issues[0].message
    assert "FyldAppl" in report.issues[0].message


def test_picture_display_path_analyzer_reports_above_base_as_distinct_kind() -> None:
    base_picture = base_picture_with_single_chain()
    base_picture_attachments = graphics_attachments(
        picture_display_occurrences=[
            PictureDisplayOccurrence(
                program_name="Root",
                declaring_module_path=("Root",),
                record=PictureDisplayRecord(
                    record_index=1,
                    record_start_line=1,
                    record_end_line=5,
                    path_rows=(
                        PictureDisplayPathRow(
                            record_index=1,
                            index_token="-",
                            index_value=0,
                            kind="literal",
                            raw_text="-Test",
                            span=SourceSpan(start=0, end=0, line=1, column=1),
                        ),
                    ),
                ),
            )
        ]
    )

    report = analyze_picture_display_paths(
        base_picture,
        string_capacities=STANDARD_STRING_CAPACITIES,
        graph=_graph_with_attachments(base_picture, base_picture_attachments),
    )

    above_base = [issue for issue in report.issues if issue.kind == "picture_display_paths.above_base"]
    assert len(above_base) == 1
    assert "above the base picture" in above_base[0].message
    assert not any(issue.kind == "picture_display_paths.unresolved" for issue in report.issues)


def test_resolve_picture_display_path_stepping_above_base_uses_missing_parent() -> None:
    base_picture = base_picture_with_single_chain()

    resolution = resolve_picture_display_path(
        "-Test",
        base_picture=base_picture,
        declaring_module_path=("Root",),
    )

    assert resolution.ok is False
    assert resolution.failure_reason == "missing_parent"
    assert resolution.detail == "path stepped above BasePicture"


def test_resolve_picture_display_path_stepping_above_base_supports_wildcard() -> None:
    base_picture = base_picture_with_single_chain()

    resolution = resolve_picture_display_path(
        "-------*Test",
        base_picture=base_picture,
        declaring_module_path=("Root",),
    )

    assert resolution.ok is False
    assert resolution.failure_reason == "missing_parent"
    assert resolution.detail == "path stepped above BasePicture"


def test_exact_string_inference_tracks_provenance_segments_across_mapped_module_writes() -> None:
    base_picture = _build_operation_path_base_picture()

    result = ExactStringInferenceEngine(base_picture, capacities=STANDARD_STRING_CAPACITIES).infer(
        "Paths.OperationPath",
        module_path=("Root", "UnitControl"),
    )

    assert result.texts == ("+L2+Operations+L2*FyldAppl",)
    assert result.candidates[0].segments == (
        StringProvenanceSegment(
            text="+L2+Operations+L2*",
            source_kind="initializer",
            source_label="OprPath",
            source_module_path=("Root", "UnitControl"),
        ),
        StringProvenanceSegment(
            text="FyldAppl",
            source_kind="initializer",
            source_label="FyldOprName",
            source_module_path=("Root", "UnitControl"),
        ),
    )


def test_exact_string_inference_tracks_setstringpos_and_cutstring() -> None:
    base_picture = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="Root",
        moduledef=ModuleDef(),
        localvariables=[
            Variable(name="Tag", datatype=ScalarDatatype.STRING),
            Variable(name="Source", datatype=ScalarDatatype.STRING, init_value="ABCD"),
            Variable(name="Status", datatype=ScalarDatatype.INTEGER),
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Main",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[
                        FuncCallStmt(call=FuncCall(name="ClearString", args=(_varref("Tag"),))),
                        FuncCallStmt(
                            call=FuncCall(
                                name="InsertString",
                                args=(
                                    _varref("Tag"),
                                    _varref("Source"),
                                    _string_length_call("Source"),
                                    _varref("Status"),
                                ),
                            )
                        ),
                        FuncCallStmt(call=FuncCall(name="SetStringPos", args=(_varref("Tag"), 2, _varref("Status")))),
                        FuncCallStmt(call=FuncCall(name="CutString", args=(_varref("Tag"), 2, _varref("Status")))),
                    ],
                )
            ]
        ),
    )

    result = ExactStringInferenceEngine(base_picture, capacities=STANDARD_STRING_CAPACITIES).infer(
        "Tag", module_path=("Root",)
    )

    assert result.texts == ("AD",)
    assert result.cursor_positions == (2,)
    assert result.candidates[0].segments == (
        StringProvenanceSegment(
            text="AD",
            source_kind="initializer",
            source_label="Source",
            source_module_path=("Root",),
        ),
    )


def test_resolve_picture_display_path_treats_single_plus_as_named_child_step() -> None:
    panel = SingleModule(
        header=ModuleHeader(name="Panel", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduledef=ModuleDef(),
    )
    l2 = SingleModule(
        header=ModuleHeader(name="L2", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduledef=ModuleDef(),
        submodules=[panel],
    )
    l1 = SingleModule(
        header=ModuleHeader(name="L1", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduledef=ModuleDef(),
        submodules=[l2],
    )
    base_picture = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="Root",
        moduledef=ModuleDef(),
        submodules=[l1],
    )

    resolution = resolve_picture_display_path(
        "+L2+Panel",
        base_picture=base_picture,
        declaring_module_path=("Root", "L1"),
    )

    assert resolution.ok is True
    assert resolution.resolved_module_path == ("Root", "L1", "L2", "Panel")


def test_resolve_picture_display_path_uses_extra_plus_for_implicit_descent() -> None:
    base_picture = base_picture_with_single_chain()

    resolution = resolve_picture_display_path(
        "++Panel",
        base_picture=base_picture,
        declaring_module_path=("Root",),
    )

    assert resolution.ok is True
    assert resolution.resolved_module_path == ("Root", "L1", "Panel")


def test_resolve_picture_display_path_skips_wmf_asset() -> None:
    base_picture = base_picture_with_single_chain()

    resolution = resolve_picture_display_path(
        "scr:vendor_blue_web.wmf",
        base_picture=base_picture,
        declaring_module_path=("Root",),
    )

    assert resolution.ok is True
    assert resolution.failure_reason is None
    assert resolution.detail is None
    assert resolution.resolved_module_path == ("Root",)


def test_resolve_picture_display_path_skips_env_var_wmf_asset() -> None:
    base_picture = base_picture_with_single_chain()

    resolution = resolve_picture_display_path(
        "sg_pictures:vendor_blue_web.wmf",
        base_picture=base_picture,
        declaring_module_path=("Root",),
    )

    assert resolution.ok is True
    assert resolution.failure_reason is None
    assert resolution.detail is None
    assert resolution.resolved_module_path == ("Root",)


def test_resolve_picture_display_path_skips_emf_asset() -> None:
    base_picture = base_picture_with_single_chain()

    resolution = resolve_picture_display_path(
        "Vendor Background.emf",
        base_picture=base_picture,
        declaring_module_path=("Root",),
    )

    assert resolution.ok is True
    assert resolution.failure_reason is None
    assert resolution.detail is None
    assert resolution.resolved_module_path == ("Root",)


def test_resolve_picture_display_path_keeps_local_moduletype_defs_when_graph_has_dependencies() -> None:
    panel = SingleModule(
        header=ModuleHeader(name="Panel", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduledef=ModuleDef(),
    )
    local_typedef = ModuleTypeDef(
        name="LocalType",
        moduledef=ModuleDef(),
        submodules=[
            SingleModule(
                header=ModuleHeader(name="L1", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduledef=ModuleDef(),
                submodules=[panel],
            )
        ],
        origin_lib="RootLib",
        origin_file="RootLib.s",
    )
    dependency_typedef = ModuleTypeDef(
        name="DependencyType",
        moduledef=ModuleDef(),
        origin_lib="DepLib",
        origin_file="DepLib.s",
    )
    base_picture = BasePicture(
        header=ModuleHeader(name="BasePicture", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="BasePicture",
        moduledef=ModuleDef(),
        submodules=[
            ModuleTypeInstance(
                header=ModuleHeader(name="Instance", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduletype_name="LocalType",
            )
        ],
        moduletype_defs=[local_typedef],
        origin_lib="RootLib",
        origin_file="RootLib.s",
    )
    dependency_picture = BasePicture(
        header=ModuleHeader(name="DepLib", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="DepLib",
        moduledef=ModuleDef(),
        moduletype_defs=[dependency_typedef],
        origin_lib="DepLib",
        origin_file="DepLib.s",
    )
    graph = project_graph_from_pictures(
        {"BasePicture": base_picture, "DepLib": dependency_picture},
        dependencies={"BasePicture": ("DepLib",)},
        source_paths={"BasePicture": Path("RootLib.s"), "DepLib": Path("DepLib.s")},
        libraries={"BasePicture": "RootLib", "DepLib": "DepLib"},
    )

    resolution = resolve_picture_display_path(
        "++Panel",
        base_picture=base_picture,
        declaring_module_path=("BasePicture", "Instance"),
        graph=graph,
    )

    assert resolution.ok is True
    assert resolution.resolved_module_path == ("BasePicture", "Instance", "L1", "Panel")


def test_resolve_picture_display_path_implicit_plus_uses_first_declared_child() -> None:
    inlet_outlet_steps = SingleModule(
        header=ModuleHeader(name="InletOutletSteps", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduledef=ModuleDef(),
    )
    logic = SingleModule(
        header=ModuleHeader(name="Logic", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduledef=ModuleDef(),
        submodules=[
            SingleModule(
                header=ModuleHeader(name="L1", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduledef=ModuleDef(),
                submodules=[inlet_outlet_steps],
            )
        ],
    )
    startup_panel = SingleModule(
        header=ModuleHeader(name="StartupPanel", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduledef=ModuleDef(),
    )
    opr_frame = SingleModule(
        header=ModuleHeader(name="OprFrame", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduledef=ModuleDef(),
        submodules=[
            SingleModule(
                header=ModuleHeader(name="Produktion", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduledef=ModuleDef(),
                submodules=[
                    SingleModule(
                        header=ModuleHeader(name="L1", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                        moduledef=ModuleDef(),
                        submodules=[
                            SingleModule(
                                header=ModuleHeader(name="L2", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                                moduledef=ModuleDef(),
                                submodules=[logic],
                            )
                        ],
                    )
                ],
            )
        ],
    )
    operations = SingleModule(
        header=ModuleHeader(name="Operations", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        moduledef=ModuleDef(),
        submodules=[
            SingleModule(
                header=ModuleHeader(name="L2", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduledef=ModuleDef(),
                submodules=[opr_frame],
            ),
            startup_panel,
        ],
    )
    base_picture = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="Root",
        moduledef=ModuleDef(),
        submodules=[
            SingleModule(
                header=ModuleHeader(name="First", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduledef=ModuleDef(),
                submodules=[operations],
            )
        ],
    )

    resolution = resolve_picture_display_path(
        "++Operations++OprFrame+Produktion+++Logic++InletOutletSteps",
        base_picture=base_picture,
        declaring_module_path=("Root",),
    )

    assert resolution.ok is True
    assert resolution.resolved_module_path == (
        "Root",
        "First",
        "Operations",
        "L2",
        "OprFrame",
        "Produktion",
        "L1",
        "L2",
        "Logic",
        "L1",
        "InletOutletSteps",
    )


def test_resolve_picture_display_path_leading_dash_reaches_sibling_branch() -> None:
    base_picture = base_picture_with_leading_dash_paths()

    resolution = resolve_picture_display_path(
        "-------UnitHold+Udkobling",
        base_picture=base_picture,
        declaring_module_path=(
            "BasePicture",
            "Column",
            "L1",
            "L2",
            "UnitControl",
            "L1",
            "L2",
            "Operations",
            "L2",
            "OprFrame",
            "Produktion",
            "L1",
            "L2",
            "Display",
            "L2",
        ),
    )

    assert resolution.ok is True
    assert resolution.resolved_module_path == (
        "BasePicture",
        "Column",
        "L1",
        "L2",
        "UnitControl",
        "L1",
        "L2",
        "UnitHold",
        "Udkobling",
    )


def test_resolve_picture_display_path_leading_dash_supports_followup_wildcard() -> None:
    base_picture = base_picture_with_leading_dash_paths()

    resolution = resolve_picture_display_path(
        "------CalculateVR_AS+AlarmsAndWarnings*Form",
        base_picture=base_picture,
        declaring_module_path=(
            "BasePicture",
            "Column",
            "L1",
            "L2",
            "UnitControl",
            "L1",
            "L2",
            "Operations",
            "L2",
            "OprFrame",
            "Produktion",
            "L1",
            "L2",
            "Displays",
            "L1",
            "L2",
            "AlarmDisp",
            "L1",
            "L2",
            "Form",
        ),
    )

    assert resolution.ok is True
    assert resolution.resolved_module_path == (
        "BasePicture",
        "Column",
        "L1",
        "L2",
        "UnitControl",
        "L1",
        "L2",
        "Operations",
        "L2",
        "OprFrame",
        "Produktion",
        "L1",
        "L2",
        "CalculateVR_AS",
        "AlarmsAndWarnings",
        "Form",
    )


def test_resolve_picture_display_path_single_dash_plus_climbs_to_parent_module() -> None:
    base_picture = BasePicture(
        header=ModuleHeader(name="BasePicture", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="BasePicture",
        moduledef=ModuleDef(),
        submodules=[
            SingleModule(
                header=ModuleHeader(name="XAppl_231XY", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduledef=ModuleDef(),
                submodules=[
                    SingleModule(
                        header=ModuleHeader(name="L1", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                        moduledef=ModuleDef(),
                        submodules=[
                            SingleModule(
                                header=ModuleHeader(name="L2", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                                moduledef=ModuleDef(),
                                submodules=[
                                    SingleModule(
                                        header=ModuleHeader(name="OpMessage1", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                                        moduledef=ModuleDef(),
                                    ),
                                    SingleModule(
                                        header=ModuleHeader(name="UnitControl", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                                        moduledef=ModuleDef(),
                                        submodules=[
                                            SingleModule(
                                                header=ModuleHeader(name="L1", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                                                moduledef=ModuleDef(),
                                                submodules=[
                                                    SingleModule(
                                                        header=ModuleHeader(
                                                            name="L2", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)
                                                        ),
                                                        moduledef=ModuleDef(),
                                                        submodules=[
                                                            SingleModule(
                                                                header=ModuleHeader(
                                                                    name="Operations",
                                                                    invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
                                                                ),
                                                                moduledef=ModuleDef(),
                                                                submodules=[
                                                                    SingleModule(
                                                                        header=ModuleHeader(
                                                                            name="L2",
                                                                            invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0),
                                                                        ),
                                                                        moduledef=ModuleDef(),
                                                                        submodules=[
                                                                            SingleModule(
                                                                                header=ModuleHeader(
                                                                                    name="OpMessage",
                                                                                    invoke_coord=(
                                                                                        0.0,
                                                                                        0.0,
                                                                                        0.0,
                                                                                        1.0,
                                                                                        1.0,
                                                                                    ),
                                                                                ),
                                                                                moduledef=ModuleDef(),
                                                                                submodules=[
                                                                                    SingleModule(
                                                                                        header=ModuleHeader(
                                                                                            name="L1",
                                                                                            invoke_coord=(
                                                                                                0.0,
                                                                                                0.0,
                                                                                                0.0,
                                                                                                1.0,
                                                                                                1.0,
                                                                                            ),
                                                                                        ),
                                                                                        moduledef=ModuleDef(),
                                                                                        submodules=[
                                                                                            SingleModule(
                                                                                                header=ModuleHeader(
                                                                                                    name="L2",
                                                                                                    invoke_coord=(
                                                                                                        0.0,
                                                                                                        0.0,
                                                                                                        0.0,
                                                                                                        1.0,
                                                                                                        1.0,
                                                                                                    ),
                                                                                                ),
                                                                                                moduledef=ModuleDef(),
                                                                                                submodules=[
                                                                                                    SingleModule(
                                                                                                        header=ModuleHeader(
                                                                                                            name="OperatorMessage1",
                                                                                                            invoke_coord=(
                                                                                                                0.0,
                                                                                                                0.0,
                                                                                                                0.0,
                                                                                                                1.0,
                                                                                                                1.0,
                                                                                                            ),
                                                                                                        ),
                                                                                                        moduledef=ModuleDef(),
                                                                                                    )
                                                                                                ],
                                                                                            )
                                                                                        ],
                                                                                    )
                                                                                ],
                                                                            )
                                                                        ],
                                                                    )
                                                                ],
                                                            )
                                                        ],
                                                    )
                                                ],
                                            )
                                        ],
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            )
        ],
    )

    resolution = resolve_picture_display_path(
        "-+UnitControl+l1+l2+Operations+l2+Opmessage+l1+l2+Operatormessage1",
        base_picture=base_picture,
        declaring_module_path=("BasePicture", "XAppl_231XY", "L1", "L2", "OpMessage1"),
    )

    assert resolution.ok is True
    assert resolution.resolved_module_path == (
        "BasePicture",
        "XAppl_231XY",
        "L1",
        "L2",
        "UnitControl",
        "L1",
        "L2",
        "Operations",
        "L2",
        "OpMessage",
        "L1",
        "L2",
        "OperatorMessage1",
    )


def test_analyzer_reuses_precomputed_picture_display_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    base_picture = BasePicture(header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)))
    attachments = graphics_attachments(picture_display_diagnostics_computed=True)
    graph = _graph_with_attachments(base_picture, attachments)
    recomputed: list[bool] = []

    def fake_diagnose(*_args: object, **_kwargs: object) -> tuple[object, ...]:
        recomputed.append(True)
        return ()

    monkeypatch.setattr(
        "sattlint.analyzers.picture_display_paths.diagnose_picture_display_paths",
        fake_diagnose,
    )

    report = analyze_picture_display_paths(base_picture, string_capacities=STANDARD_STRING_CAPACITIES, graph=graph)

    assert report.issues == []
    assert recomputed == []


def test_analyzer_resolves_a_path_into_a_nested_private_dependency_type() -> None:
    private_panel = ModuleTypeDef(
        name="Panel",
        moduledef=ModuleDef(),
        submodules=[
            SingleModule(
                header=ModuleHeader(name="L1", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduledef=ModuleDef(),
            )
        ],
        origin_lib="DepLib",
        origin_file="Dep.s",
        is_private=True,
    )
    container = ModuleTypeDef(
        name="Container",
        moduledef=ModuleDef(),
        submodules=[
            ModuleTypeInstance(
                header=ModuleHeader(name="Panel", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduletype_name="Panel",
            )
        ],
        origin_lib="RootLib",
        origin_file="Root.s",
    )
    base_picture = BasePicture(
        header=ModuleHeader(name="BasePicture", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
        name="BasePicture",
        moduledef=ModuleDef(),
        submodules=[
            ModuleTypeInstance(
                header=ModuleHeader(name="Instance", invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0)),
                moduletype_name="Container",
            )
        ],
        moduletype_defs=[container, private_panel],
        origin_lib="RootLib",
        origin_file="Root.s",
    )
    occurrence = PictureDisplayOccurrence(
        program_name="BasePicture",
        declaring_module_path=("BasePicture", "Instance"),
        record=PictureDisplayRecord(
            record_index=1,
            record_start_line=1,
            record_end_line=2,
            path_rows=(
                PictureDisplayPathRow(
                    record_index=1,
                    index_token="0",
                    index_value=0,
                    kind="literal",
                    raw_text="+Panel+L1",
                    span=SourceSpan(start=0, end=0, line=1, column=1),
                ),
            ),
        ),
    )
    graph = _graph_with_attachments(
        base_picture,
        graphics_attachments(picture_display_occurrences=(occurrence,)),
    )

    report = analyze_picture_display_paths(base_picture, string_capacities=STANDARD_STRING_CAPACITIES, graph=graph)

    assert report.issues == []

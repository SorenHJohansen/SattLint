"""Behavior contracts for the semantic-layer helper functions.

The helpers format datatype and module-type labels, cap long name lists,
render workspace snapshot failures, compare module paths, and resolve a field
path to its leaf datatype. Each test here pins the formatted result or the
resolution outcome, including the branches that only appear with an empty
graph, an unknown record, or an unresolved module-type instance.
"""

from __future__ import annotations

import pytest
from sattline_parser.models.ast_model import (
    BasePicture,
    DataType,
    FrameModule,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ScalarDatatype,
    SingleModule,
    Variable,
)

from sattlint.core._semantic_helpers import (
    child_module_items,
    dedupe_moduletype_defs,
    format_datatype,
    format_moduletype_label,
    format_name_list,
    format_workspace_snapshot_failure,
    identifier_contains_column,
    normalize_mode,
    path_startswith,
    resolve_field_datatype,
)
from sattlint.core.syntax import CodeMode
from sattlint.models.load_diagnostics import LoadDiagnostics
from sattlint.models.project_graph import ProjectFailure, ProjectGraph
from sattlint.resolution import TypeGraph
from sattlint.utils.casefolding import identifier_key


def _header(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _picture(name: str) -> BasePicture:
    return BasePicture(header=_header(name))


def _single(name: str) -> SingleModule:
    return SingleModule(header=_header(name))


def _frame(name: str) -> FrameModule:
    return FrameModule(header=_header(name))


def _instance(name: str, moduletype_name: str) -> ModuleTypeInstance:
    return ModuleTypeInstance(header=_header(name), moduletype_name=moduletype_name)


def _record(
    name: str,
    fields: tuple[tuple[str, ScalarDatatype | str], ...] = (),
    *,
    library: str | None = None,
) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=[Variable(name=field_name, datatype=datatype) for field_name, datatype in fields],
        origin_file=f"{library}.s" if library else None,
        origin_lib=library,
    )


# ---------------------------------------------------------------------------
# Datatype and module-type labels
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("datatype", "expected"),
    [
        (None, None),
        (ScalarDatatype.INTEGER, "integer"),
        (ScalarDatatype.BOOLEAN, "boolean"),
        ("HeaderRecord", "HeaderRecord"),
        ("", ""),
    ],
)
def test_format_datatype_renders_none_scalar_and_named_types(
    datatype: ScalarDatatype | str | None,
    expected: str | None,
) -> None:
    assert format_datatype(datatype) == expected


@pytest.mark.parametrize(
    ("moduletype", "expected"),
    [
        (
            ModuleTypeDef(name="CIP", origin_lib="LibA", origin_file="LibA.s"),
            "LibA:CIP (LibA.s)",
        ),
        (
            ModuleTypeDef(name="CIP", origin_lib="LibA"),
            "LibA:CIP",
        ),
        (
            ModuleTypeDef(name="CIP", origin_file="LibA.s"),
            "CIP",
        ),
        (
            ModuleTypeDef(name="CIP"),
            "CIP",
        ),
    ],
)
def test_format_moduletype_label_qualifies_only_library_owned_definitions(
    moduletype: ModuleTypeDef,
    expected: str,
) -> None:
    assert format_moduletype_label(moduletype) == expected


def test_dedupe_moduletype_defs_keeps_the_first_definition_per_case_insensitive_origin() -> None:
    first = ModuleTypeDef(name="CIP", origin_lib="LibA", origin_file="Alpha.s")
    repeated = ModuleTypeDef(name="cip", origin_lib="LIBA", origin_file="alpha.s")
    other_file = ModuleTypeDef(name="CIP", origin_lib="LibA", origin_file="Beta.s")
    other_library = ModuleTypeDef(name="CIP", origin_lib="LibB", origin_file="Alpha.s")

    result = dedupe_moduletype_defs([first, repeated, other_file, other_library])

    assert result[0] is first
    assert result[1] is other_file
    assert result[2] is other_library
    assert len(result) == 3


@pytest.mark.parametrize(
    ("items", "limit", "expected"),
    [
        (["Alpha", "Beta"], 12, "Alpha, Beta"),
        ([f"Target{index:02d}" for index in range(12)], 12, ", ".join(f"Target{index:02d}" for index in range(12))),
        (
            [f"Target{index:02d}" for index in range(13)],
            12,
            f"{', '.join(f'Target{index:02d}' for index in range(12))}, ... (+1 more)",
        ),
        (["Alpha", "Beta", "Gamma"], 2, "Alpha, Beta, ... (+1 more)"),
        (["Alpha", "Beta", "Gamma"], 0, ", ... (+3 more)"),
        ([], 12, ""),
    ],
)
def test_format_name_list_joins_up_to_the_limit_and_states_the_remainder(
    items: list[str],
    limit: int,
    expected: str,
) -> None:
    assert format_name_list(items, limit=limit) == expected


# ---------------------------------------------------------------------------
# Workspace snapshot failure text
# ---------------------------------------------------------------------------


def test_workspace_snapshot_failure_without_detail_states_the_target_was_not_parsed() -> None:
    message = format_workspace_snapshot_failure("Entry", ProjectGraph())

    assert message == "Target 'Entry' was not parsed."


def test_workspace_snapshot_failure_lists_resolved_targets_unavailable_libraries_and_warnings() -> None:
    failures = {"entry failed": ProjectFailure(name="Entry", message="Entry failed")}
    graph = ProjectGraph(
        ast_by_name={
            "zeta": _picture("zeta"),
            "Alpha": _picture("Alpha"),
            "beta": _picture("beta"),
        },
        diagnostics=LoadDiagnostics(
            missing=["Entry failed", "Dep one", "Dep two"],
            warnings=["warn one"],
            failures=failures,
            unavailable_libraries={"LibZ", "liba"},
        ),
    )

    message = format_workspace_snapshot_failure("Entry", graph, detail="unexpected token at line 3")

    assert message == "\n".join(
        [
            "Target 'Entry' failed parse/transform: unexpected token at line 3",
            "Resolved targets (3): Alpha, beta, zeta",
            "Unavailable libraries (2):",
            "- liba",
            "- LibZ",
            "Other dependency issues (2):",
            "- Dep one",
            "- Dep two",
            "Validation warnings (1):",
            "- warn one",
        ]
    )


def test_workspace_snapshot_failure_keeps_a_missing_message_whose_failure_names_another_target() -> None:
    graph = ProjectGraph(
        diagnostics=LoadDiagnostics(
            missing=["Shared dependency message"],
            failures={"other": ProjectFailure(name="Other", message="Shared dependency message")},
        ),
    )

    message = format_workspace_snapshot_failure("Entry", graph)

    assert message == "\n".join(
        [
            "Target 'Entry' was not parsed.",
            "Other dependency issues (1):",
            "- Shared dependency message",
        ]
    )


def test_workspace_snapshot_failure_truncates_long_lists_and_omits_the_dependency_remainder() -> None:
    resolved_names = [f"Target{index:02d}" for index in range(13)]
    unavailable = [f"Lib{index}" for index in range(9)]
    dependency_issues = [f"Dep{index}" for index in range(9)]
    warnings = [f"Warn{index}" for index in range(9)]
    graph = ProjectGraph(
        ast_by_name={name: _picture(name) for name in resolved_names},
        diagnostics=LoadDiagnostics(
            missing=dependency_issues,
            warnings=warnings,
            unavailable_libraries=set(unavailable),
        ),
    )

    message = format_workspace_snapshot_failure("Entry", graph, detail="parse failed")
    lines = message.splitlines()

    assert lines[0] == "Target 'Entry' failed parse/transform: parse failed"
    assert lines[1] == ("Resolved targets (13): " + ", ".join(resolved_names[:12]) + ", ... (+1 more)")
    assert lines[2] == "Unavailable libraries (9):"
    assert lines[3:11] == [f"- {name}" for name in unavailable[:8]]
    assert lines[11] == "- ... (+1 more)"
    assert lines[12] == "Other dependency issues (9):"
    assert lines[13:21] == [f"- {name}" for name in dependency_issues[:8]]
    # The dependency section has no remainder line; the shared warning cap does.
    assert lines[21] == "Validation warnings (9):"
    assert lines[22:30] == [f"- {name}" for name in warnings[:8]]
    assert lines[30] == "- ... (+1 more)"
    assert len(lines) == 31


# ---------------------------------------------------------------------------
# Path and mode normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "prefix", "expected"),
    [
        (("BasePicture", "CIP", "Value"), ("basepicture", "cip"), True),
        (("BasePicture", "CIP", "Value"), ("basepicture", "cip", "value"), True),
        (("BasePicture", "CIP", "Value"), ("basepicture", "cip", "other"), False),
        (("BasePicture",), ("basepicture", "cip"), False),
        (("BasePicture", "CIP"), (), True),
        ((), (), True),
    ],
)
def test_path_startswith_compares_each_segment_case_insensitively(
    path: tuple[str, ...],
    prefix: tuple[str, ...],
    expected: bool,
) -> None:
    assert path_startswith(path, prefix) is expected


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (CodeMode.DRAFT, CodeMode.DRAFT),
        (CodeMode.OFFICIAL, CodeMode.OFFICIAL),
        (" DRAFT ", CodeMode.DRAFT),
        ("Official", CodeMode.OFFICIAL),
    ],
)
def test_normalize_mode_accepts_the_enum_or_a_case_insensitive_spelling(
    mode: CodeMode | str,
    expected: CodeMode,
) -> None:
    assert normalize_mode(mode) is expected


def test_normalize_mode_rejects_an_unknown_spelling() -> None:
    with pytest.raises(ValueError, match="not a valid CodeMode"):
        normalize_mode("compile")


@pytest.mark.parametrize(
    ("start_column", "text", "column", "expected"),
    [
        (0, "Name", 0, False),
        (-2, "Name", -2, False),
        (4, "", 4, False),
        (4, "Name", 3, False),
        (4, "Name", 4, True),
        (4, "Name", 5, True),
        (4, "Name", 7, True),
        (4, "Name", 8, False),
    ],
)
def test_identifier_contains_column_covers_the_inclusive_span(
    start_column: int,
    text: str,
    column: int,
    expected: bool,
) -> None:
    assert identifier_contains_column(start_column, text, column) is expected


# ---------------------------------------------------------------------------
# Field datatype resolution
# ---------------------------------------------------------------------------


def _library_graph() -> TypeGraph:
    return TypeGraph.from_datatypes(
        [
            _record("Outer", (("Inner", "InnerAlpha"), ("Direct", ScalarDatatype.INTEGER)), library="LibA"),
            _record("InnerAlpha", (("Value", ScalarDatatype.INTEGER),), library="LibA"),
            _record("SharedRecord", (("Alpha", ScalarDatatype.INTEGER), ("Inner", "SharedInner")), library="LibA"),
            _record("SharedInner", (("Leaf", ScalarDatatype.INTEGER),), library="LibA"),
            _record("SharedRecord", (("Beta", ScalarDatatype.BOOLEAN), ("Inner", "SharedInner")), library="LibB"),
            _record("SharedInner", (("Leaf", ScalarDatatype.BOOLEAN),), library="LibB"),
        ]
    )


def test_resolve_field_datatype_returns_a_scalar_root_before_walking() -> None:
    assert resolve_field_datatype(_library_graph(), ScalarDatatype.INTEGER, ("Value",)) is ScalarDatatype.INTEGER


def test_resolve_field_datatype_returns_the_root_for_an_empty_path() -> None:
    assert resolve_field_datatype(_library_graph(), "Outer", ()) == "Outer"


def test_resolve_field_datatype_returns_none_for_an_unknown_record() -> None:
    assert resolve_field_datatype(_library_graph(), "MissingRecord", ("Value",)) is None


def test_resolve_field_datatype_returns_none_for_an_unknown_field() -> None:
    assert resolve_field_datatype(_library_graph(), "Outer", ("MissingField",)) is None


def test_resolve_field_datatype_walks_nested_records_to_the_leaf_scalar() -> None:
    assert (
        resolve_field_datatype(_library_graph(), "Outer", ("Inner", "Value"), library="LibA") is ScalarDatatype.INTEGER
    )


def test_resolve_field_datatype_uses_the_requesting_library_and_then_the_declaring_library() -> None:
    graph = _library_graph()

    assert resolve_field_datatype(graph, "SharedRecord", ("Inner", "Leaf"), library="LibA") is ScalarDatatype.INTEGER
    assert resolve_field_datatype(graph, "SharedRecord", ("Inner", "Leaf"), library="LibB") is ScalarDatatype.BOOLEAN


def test_resolve_field_datatype_returns_none_when_the_record_name_is_ambiguous() -> None:
    assert resolve_field_datatype(_library_graph(), "SharedRecord", ("Alpha",)) is None


def test_resolve_field_datatype_returns_a_named_record_at_the_end_of_the_path() -> None:
    assert resolve_field_datatype(_library_graph(), "Outer", ("Inner",), library="LibA") == "InnerAlpha"


# ---------------------------------------------------------------------------
# Child module items
# ---------------------------------------------------------------------------


def test_child_module_items_classifies_every_direct_child_kind() -> None:
    picture = BasePicture(
        header=_header("Root"),
        submodules=[_single("Child"), _frame("Pane"), _instance("Transfer", "Type")],
    )

    items = child_module_items(picture, picture, {}, set())

    assert items == [
        ("Child", "module"),
        ("Pane", "frame"),
        ("Transfer", "moduletype-instance"),
    ]


@pytest.mark.parametrize(
    ("node", "expected"),
    [
        (
            SingleModule(header=_header("Container"), submodules=[_single("Nested")]),
            [("Nested", "module")],
        ),
        (
            FrameModule(header=_header("Container"), submodules=[_frame("Nested")]),
            [("Nested", "frame")],
        ),
        (
            ModuleTypeDef(name="Container", submodules=[_instance("Nested", "Type")]),
            [("Nested", "moduletype-instance")],
        ),
    ],
)
def test_child_module_items_reads_submodules_from_a_direct_container(
    node: SingleModule | FrameModule | ModuleTypeDef,
    expected: list[tuple[str, str]],
) -> None:
    assert child_module_items(_picture("Root"), node, {}, set()) == expected


def test_child_module_items_resolves_a_moduletype_instance_to_its_definition_children() -> None:
    typedef = ModuleTypeDef(
        name="Type",
        submodules=[_single("Child"), _frame("Pane"), _instance("Nested", "Other")],
    )
    instance = _instance("Transfer", "Type")

    items = child_module_items(
        _picture("Root"),
        instance,
        {identifier_key("Type"): [typedef]},
        set(),
    )

    assert items == [
        ("Child", "module"),
        ("Pane", "frame"),
        ("Nested", "moduletype-instance"),
    ]


def test_child_module_items_returns_nothing_for_an_unresolvable_moduletype_instance() -> None:
    assert child_module_items(_picture("Root"), _instance("Transfer", "Unknown"), {}, set()) == []

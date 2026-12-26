# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

"""Regression coverage for per-type dependency module usage reuse."""

from __future__ import annotations

import pytest
from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    Assignment,
    BasePicture,
    CodeItem,
    DataType,
    Equation,
    FrameModule,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    SingleModule,
    Variable,
)
from sattline_parser.models.expressions import VarRef

from sattlint.analyzers.variables import IssueKind, VariablesAnalyzer
from sattlint.reporting.variables_report import DATATYPE_FIELD_ANALYSIS_KINDS
from sattlint.resolution import ScopeContext


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _mapping(target: str, source: str) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref(source),
        source_literal=None,
    )


def _equation(name: str, code: list[CodeItem]) -> Equation:
    return Equation(
        name=name,
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=code,
    )


def _record_type(name: str, *, origin_file: str, origin_lib: str) -> DataType:
    return DataType(
        name=name,
        description=None,
        datecode=None,
        var_list=[Variable(name="Field", datatype=ScalarDatatype.INTEGER)],
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def _diamond_picture(*, library_target: bool) -> tuple[BasePicture, list[Variable]]:
    leaf = ModuleTypeDef(
        name="Leaf",
        moduleparameters=[Variable(name="Input", datatype="Payload")],
        localvariables=[Variable(name="Context", datatype="Payload")],
        modulecode=ModuleCode(
            equationblocks=[_equation("Read", [Assignment(target=_varref("Input"), value=_varref("Input.Field"))])]
        ),
        origin_file="Dep.s",
        origin_lib="DepLib",
    )

    def middle(name: str) -> ModuleTypeDef:
        return ModuleTypeDef(
            name=name,
            moduleparameters=[Variable(name="Input", datatype="Payload")],
            submodules=[
                ModuleTypeInstance(
                    header=_hdr(f"Leaf{index}"),
                    moduletype_name="Leaf",
                    parametermappings=[_mapping("Input", "Input")],
                )
                for index in range(2)
            ],
            origin_file="Dep.s",
            origin_lib="DepLib",
        )

    first_middle = middle("FirstMiddle")
    second_middle = middle("SecondMiddle")
    top_submodules: list[SingleModule | FrameModule | ModuleTypeInstance] = []
    for index in range(2):
        top_submodules.append(
            ModuleTypeInstance(
                header=_hdr(f"First{index}"),
                moduletype_name="FirstMiddle",
                parametermappings=[_mapping("Input", "Input")],
            )
        )
        top_submodules.append(
            ModuleTypeInstance(
                header=_hdr(f"Second{index}"),
                moduletype_name="SecondMiddle",
                parametermappings=[_mapping("Input", "Input")],
            )
        )
    top = ModuleTypeDef(
        name="Top",
        moduleparameters=[Variable(name="Input", datatype="Payload")],
        submodules=top_submodules,
        origin_file="Dep.s",
        origin_lib="DepLib",
    )

    actuals = [Variable(name=f"Actual{index}", datatype="Payload") for index in range(4)]
    origin_file = "RootLib.s" if library_target else "Root.s"
    origin_lib = "RootLib" if library_target else "Root"
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[_record_type("Payload", origin_file=origin_file, origin_lib=origin_lib)],
        moduletype_defs=[leaf, first_middle, second_middle, top],
        localvariables=actuals,
        submodules=[
            ModuleTypeInstance(
                header=_hdr(f"Top{index}"),
                moduletype_name="Top",
                parametermappings=[_mapping("Input", actual.name)],
            )
            for index, actual in enumerate(actuals)
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file=origin_file,
        origin_lib=origin_lib,
    )
    return bp, actuals


@pytest.mark.parametrize("library_target", [False, True])
def test_diamond_dependency_types_walk_each_type_body_once(
    monkeypatch: pytest.MonkeyPatch,
    library_target: bool,
) -> None:
    bp, actuals = _diamond_picture(library_target=library_target)
    analyzer = VariablesAnalyzer(
        bp,
        analyzed_target_is_library=library_target,
        include_dependency_moduletype_usage=library_target,
        selected_issue_kinds=frozenset({IssueKind.UNUSED_DATATYPE_FIELD, IssueKind.NEVER_READ}),
    )
    walk_counts: dict[str, int] = {}
    original = analyzer._analyze_typedef_with_context

    def _count_walk(moduletype: ModuleTypeDef, context: ScopeContext, path: list[str]) -> None:
        walk_counts[moduletype.name] = walk_counts.get(moduletype.name, 0) + 1
        original(moduletype, context, path)

    monkeypatch.setattr(analyzer, "_analyze_typedef_with_context", _count_walk)

    issues = analyzer.run()

    assert walk_counts == {"Top": 1, "FirstMiddle": 1, "Leaf": 1, "SecondMiddle": 1}
    assert sum(walk_counts.values()) == 4
    assert not any(issue.kind is IssueKind.UNUSED_DATATYPE_FIELD for issue in issues)
    for index, actual in enumerate(actuals):
        usage = analyzer.get_usage(actual)
        assert usage.read is True
        assert any(tuple(location) == ("Root", f"Top{index}") for location in usage.field_reads["Field"])


def test_repeated_dependency_instances_replay_writes_for_every_mapping() -> None:
    record_type = _record_type("Payload", origin_file="Root.s", origin_lib="Root")
    dependency = ModuleTypeDef(
        name="Writer",
        moduleparameters=[Variable(name="Output", datatype="Payload")],
        modulecode=ModuleCode(
            equationblocks=[
                _equation(
                    "Write",
                    [Assignment(target=_varref("Output.Field"), value=1)],
                )
            ]
        ),
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    first = Variable(name="FirstOut", datatype="Payload")
    second = Variable(name="SecondOut", datatype="Payload")
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[record_type],
        moduletype_defs=[dependency],
        localvariables=[first, second],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("WriterOne"),
                moduletype_name="Writer",
                parametermappings=[_mapping("Output", first.name)],
            ),
            ModuleTypeInstance(
                header=_hdr("WriterTwo"),
                moduletype_name="Writer",
                parametermappings=[_mapping("Output", second.name)],
            ),
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="Root",
    )
    analyzer = VariablesAnalyzer(bp, selected_issue_kinds=frozenset(DATATYPE_FIELD_ANALYSIS_KINDS))

    analyzer.run()

    for instance_name, variable in (("WriterOne", first), ("WriterTwo", second)):
        usage = analyzer.get_usage(variable)
        assert usage.written is True
        assert any(tuple(location) == ("Root", instance_name) for location in usage.field_writes["Field"])


def _writer_type(name: str = "Writer") -> ModuleTypeDef:
    return ModuleTypeDef(
        name=name,
        moduleparameters=[Variable(name="Output", datatype="Payload")],
        modulecode=ModuleCode(
            equationblocks=[_equation("Write", [Assignment(target=_varref("Output.Field"), value=1)])]
        ),
        origin_file="Dep.s",
        origin_lib="DepLib",
    )


def test_recursive_dependency_type_reuses_active_declaration_context() -> None:
    payload = _record_type("Payload", origin_file="Root.s", origin_lib="Root")
    recursive = ModuleTypeDef(
        name="Recursive",
        moduleparameters=[Variable(name="Input", datatype="Payload")],
        localvariables=[Variable(name="Observed", datatype=ScalarDatatype.INTEGER)],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("Self"),
                moduletype_name="Recursive",
                parametermappings=[_mapping("Input", "Input")],
            )
        ],
        modulecode=ModuleCode(
            equationblocks=[_equation("Read", [Assignment(target=_varref("Observed"), value=_varref("Input.Field"))])]
        ),
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    actual = Variable(name="Actual", datatype="Payload")
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[payload],
        moduletype_defs=[recursive],
        localvariables=[actual],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("RecursiveOne"),
                moduletype_name="Recursive",
                parametermappings=[_mapping("Input", "Actual")],
            )
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="Root",
    )
    analyzer = VariablesAnalyzer(
        bp,
        selected_issue_kinds=frozenset({IssueKind.UNUSED_DATATYPE_FIELD, IssueKind.NEVER_READ}),
    )

    analyzer.run()

    usage = analyzer.get_usage(actual)
    assert usage.read is True
    assert any(tuple(location) == ("Root", "RecursiveOne") for location in usage.field_reads["Field"])


def test_dependency_mapping_skips_literal_and_unresolved_sources() -> None:
    payload = _record_type("Payload", origin_file="Root.s", origin_lib="Root")
    actual = Variable(name="Actual", datatype="Payload")
    literal_mapping = ParameterMapping(
        target=_varref("Output"),
        source_type=MappingSource.VALUE,
        is_duration=False,
        is_source_global=False,
        source=None,
        source_literal=1,
    )
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[payload],
        moduletype_defs=[_writer_type()],
        localvariables=[actual],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("LiteralInstance"),
                moduletype_name="Writer",
                parametermappings=[literal_mapping],
            ),
            ModuleTypeInstance(
                header=_hdr("MissingInstance"),
                moduletype_name="Writer",
                parametermappings=[_mapping("Output", "AbsentActual")],
            ),
            ModuleTypeInstance(
                header=_hdr("GoodInstance"),
                moduletype_name="Writer",
                parametermappings=[_mapping("Output", "Actual")],
            ),
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="Root",
    )
    analyzer = VariablesAnalyzer(bp, selected_issue_kinds=frozenset(DATATYPE_FIELD_ANALYSIS_KINDS))

    analyzer.run()

    usage = analyzer.get_usage(actual)
    assert [tuple(location) for location in usage.field_writes["Field"]] == [("Root", "GoodInstance")]


def test_dependency_mapping_resolves_global_source_field() -> None:
    payload = _record_type("Payload", origin_file="Root.s", origin_lib="Root")
    actual = Variable(name="Actual", datatype="Payload")
    global_mapping = ParameterMapping(
        target=_varref("Output"),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=True,
        source=_varref("Actual"),
        source_literal=None,
    )
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[payload],
        moduletype_defs=[_writer_type()],
        localvariables=[actual],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("GlobalInstance"),
                moduletype_name="Writer",
                parametermappings=[global_mapping],
            )
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="Root",
    )
    analyzer = VariablesAnalyzer(bp, selected_issue_kinds=frozenset(DATATYPE_FIELD_ANALYSIS_KINDS))

    analyzer.run()

    usage = analyzer.get_usage(actual)
    assert usage.written is True
    assert any(tuple(location) == ("Root", "GlobalInstance") for location in usage.field_writes["Field"])


def test_mapping_source_cache_keeps_each_instance_override_actual() -> None:
    payload = _record_type("Payload", origin_file="Root.s", origin_lib="Root")
    writer = _writer_type()
    wrapper_input = Variable(name="Input", datatype="Payload")
    wrapper = ModuleTypeDef(
        name="Wrapper",
        moduleparameters=[wrapper_input],
        localvariables=[],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("NestedWriter"),
                moduletype_name="Writer",
                parametermappings=[_mapping("Output", "Input")],
            )
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    first_actual = Variable(name="FirstActual", datatype="Payload")
    second_actual = Variable(name="SecondActual", datatype="Payload")
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[payload],
        moduletype_defs=[writer, wrapper],
        localvariables=[first_actual, second_actual],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("WrapperOne"),
                moduletype_name="Wrapper",
                parametermappings=[_mapping("Input", first_actual.name)],
            ),
            ModuleTypeInstance(
                header=_hdr("WrapperTwo"),
                moduletype_name="Wrapper",
                parametermappings=[_mapping("Input", second_actual.name)],
            ),
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="Root",
    )
    analyzer = VariablesAnalyzer(bp, selected_issue_kinds=frozenset(DATATYPE_FIELD_ANALYSIS_KINDS))

    analyzer.run()

    for instance_name, actual in (("WrapperOne", first_actual), ("WrapperTwo", second_actual)):
        usage = analyzer.get_usage(actual)
        assert any(tuple(location) == ("Root", instance_name) for location in usage.field_writes["Field"])


def test_nested_dependency_field_write_reaches_enclosing_formal() -> None:
    payload = _record_type("Payload", origin_file="Root.s", origin_lib="Root")
    writer = _writer_type()
    wrapper_input = Variable(name="Input", datatype="Payload")
    wrapper = ModuleTypeDef(
        name="Wrapper",
        moduleparameters=[wrapper_input],
        localvariables=[],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("NestedWriter"),
                moduletype_name="Writer",
                parametermappings=[_mapping("Output", "Input")],
            )
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Dep.s",
        origin_lib="DepLib",
    )
    actual = Variable(name="Actual", datatype="Payload")
    bp = BasePicture(
        header=_hdr("Root"),
        datatype_defs=[payload],
        moduletype_defs=[writer, wrapper],
        localvariables=[actual],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("WrapperInstance"),
                moduletype_name="Wrapper",
                parametermappings=[_mapping("Input", "Actual")],
            )
        ],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
        origin_file="Root.s",
        origin_lib="Root",
    )
    analyzer = VariablesAnalyzer(bp, selected_issue_kinds=frozenset(DATATYPE_FIELD_ANALYSIS_KINDS))

    analyzer.run()

    wrapper_usage = analyzer.get_usage(wrapper_input)
    assert any(
        tuple(location) == ("Root", "TypeDef:Wrapper", "NestedWriter")
        for location in wrapper_usage.field_writes["Field"]
    )
    actual_usage = analyzer.get_usage(actual)
    assert any(tuple(location) == ("Root", "WrapperInstance") for location in actual_usage.field_writes["Field"])

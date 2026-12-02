"""Unit coverage for the shared dependency module-type usage helper."""

from types import SimpleNamespace

from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    Equation,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    ModuleTypeInstance,
    ParameterMapping,
    ScalarDatatype,
    Variable,
)
from sattline_parser.models.expressions import Assignment, VarRef

from sattlint.analyzers.dataflow import analyze_dataflow
from sattlint.analyzers.framework import AnalysisSharedArtifacts, build_analysis_context
from sattlint.analyzers.shared.dependency_moduletype_usage import (
    DependencyParameterUsage,
    dependency_mapping_accesses,
    dependency_parameter_usage,
    dependency_write_site_accesses,
)
from sattlint.analyzers.variables import analyze_variables
from sattlint.resolution.scope import ScopeContext
from sattlint.utils.casefolding import identifier_key


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _dependency() -> ModuleTypeDef:
    return ModuleTypeDef(
        name="DepWriter",
        moduleparameters=[Variable(name="Out", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="Write",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("Out"), value=1)],
                )
            ],
            sequences=[],
        ),
        origin_file="Dependency.s",
        origin_lib="DependencyLib",
    )


def _base_picture() -> BasePicture:
    dependency = _dependency()
    return BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="GlobalTarget", datatype=ScalarDatatype.INTEGER)],
        moduletype_defs=[dependency],
        submodules=[
            ModuleTypeInstance(
                header=_hdr("DepInst"),
                moduletype_name="DepWriter",
                parametermappings=[
                    ParameterMapping(
                        target=_varref("Out"),
                        source_type=MappingSource.VARIABLE,
                        is_duration=False,
                        is_source_global=False,
                        source=_varref("GlobalTarget"),
                    )
                ],
            )
        ],
        modulecode=ModuleCode(
            equationblocks=[
                Equation(
                    name="RootWrite",
                    position=(0.0, 0.0),
                    size=(1.0, 1.0),
                    code=[Assignment(target=_varref("GlobalTarget"), value=0)],
                )
            ],
            sequences=[],
        ),
        origin_file="Root.s",
        origin_lib="RootLib",
    )


def test_mapping_accesses_of_an_unused_module_type_are_empty() -> None:
    instance = ModuleTypeInstance(header=_hdr("DepInst"), moduletype_name="DepWriter", parametermappings=[])

    accesses = list(
        dependency_mapping_accesses(
            instance,
            DependencyParameterUsage(reads=frozenset(), writes=frozenset()),
        )
    )

    assert accesses == []


def test_literal_and_repeated_mappings_do_not_produce_accesses() -> None:
    instance = ModuleTypeInstance(
        header=_hdr("DepInst"),
        moduletype_name="DepWriter",
        parametermappings=[
            ParameterMapping(
                target=_varref("Out"),
                source_type=MappingSource.VALUE,
                is_duration=False,
                is_source_global=False,
                source_literal=1,
            ),
            ParameterMapping(
                target=_varref("Out"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("GlobalTarget"),
            ),
            ParameterMapping(
                target=_varref("Out"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("GlobalTarget"),
            ),
        ],
    )

    accesses = list(
        dependency_mapping_accesses(
            instance,
            DependencyParameterUsage(reads=frozenset(), writes=frozenset({identifier_key("Out")})),
        )
    )

    assert [(access.source_ref, access.is_write) for access in accesses] == [("GlobalTarget", True)]


def test_published_variable_usage_is_reused_by_the_dataflow_mapping_walk() -> None:
    bp = _base_picture()
    context = build_analysis_context(bp, create_shared_artifacts=True)
    analyze_variables(bp, analysis_context=context)

    shared = context.shared_artifacts
    assert shared is not None
    usage = dependency_parameter_usage(
        bp,
        bp.moduletype_defs[0],
        shared_artifacts=shared,
        analyzed_target_is_library=False,
    )

    assert usage.writes == frozenset({identifier_key("Out")})
    report = analyze_dataflow(bp, shared_artifacts=shared)
    assert [issue.kind for issue in report.issues] == ["dataflow.non_state_multi_site"]


def test_published_analyzer_without_the_typedef_falls_back_to_analysis() -> None:
    bp = _base_picture()
    shared = AnalysisSharedArtifacts()
    shared.variable_analyzer = SimpleNamespace(param_reads_by_typedef={}, param_writes_by_typedef={})

    usage = dependency_parameter_usage(bp, bp.moduletype_defs[0], shared_artifacts=shared)

    assert usage.writes == frozenset({identifier_key("Out")})


def test_write_site_accesses_dedupe_repeated_mappings() -> None:
    bp = _base_picture()
    dependency = bp.moduletype_defs[0]
    instance = ModuleTypeInstance(
        header=_hdr("DepInst"),
        moduletype_name="DepWriter",
        parametermappings=[
            ParameterMapping(
                target=_varref("Out"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("GlobalTarget"),
            ),
            ParameterMapping(
                target=_varref("Out"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("GlobalTarget"),
            ),
        ],
    )
    parent_context = ScopeContext(
        env={"globaltarget": Variable(name="GlobalTarget", datatype=ScalarDatatype.INTEGER)},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root"],
    )

    accesses = list(
        dependency_write_site_accesses(
            instance,
            dependency_parameter_usage(bp, dependency),
            parent_context,
            ["Root", "DepInst"],
        )
    )

    assert [(access.source_ref, access.continuous_site) for access in accesses] == [("GlobalTarget", "INSTANCE")]


def test_write_site_accesses_skip_a_mapping_without_a_target() -> None:
    bp = _base_picture()
    dependency = bp.moduletype_defs[0]
    instance = ModuleTypeInstance(
        header=_hdr("DepInst"),
        moduletype_name="DepWriter",
        parametermappings=[
            ParameterMapping(
                target=_varref(""),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("GlobalTarget"),
            ),
            ParameterMapping(
                target=_varref("Out"),
                source_type=MappingSource.VARIABLE,
                is_duration=False,
                is_source_global=False,
                source=_varref("GlobalTarget"),
            ),
        ],
    )
    parent_context = ScopeContext(
        env={identifier_key("GlobalTarget"): Variable(name="GlobalTarget", datatype=ScalarDatatype.INTEGER)},
        param_mappings={},
        module_path=["Root"],
        display_module_path=["Root"],
    )

    accesses = list(
        dependency_write_site_accesses(
            instance,
            dependency_parameter_usage(bp, dependency),
            parent_context,
            ["Root", "DepInst"],
        )
    )

    assert [(access.source_ref, access.continuous_site) for access in accesses] == [("GlobalTarget", "INSTANCE")]


def test_write_site_detail_matches_with_and_without_a_published_analyzer() -> None:
    bp = _base_picture()
    context = build_analysis_context(bp, create_shared_artifacts=True)
    analyze_variables(bp, analysis_context=context)

    published = dependency_parameter_usage(bp, bp.moduletype_defs[0], shared_artifacts=context.shared_artifacts)
    isolated = dependency_parameter_usage(bp, bp.moduletype_defs[0])

    assert published.write_sites
    assert published.write_sites == isolated.write_sites

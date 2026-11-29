"""Writes through dependency module-type parameter mappings reach the parent scope."""

from sattline_parser.ast import MappingSource
from sattline_parser.models.ast_model import (
    BasePicture,
    CodeItem,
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
from sattline_parser.models.expressions import Assignment, SLExpression, VarRef

from sattlint.analyzers.dataflow import analyze_dataflow
from sattlint.analyzers.framework import Issue

_MULTI_SITE_KIND = "dataflow.non_state_multi_site"


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _eq(name: str, code: list[CodeItem]) -> Equation:
    return Equation(name=name, position=(0.0, 0.0), size=(1.0, 1.0), code=code)


def _varref(name: str) -> VarRef:
    return VarRef(name=name)


def _assign(name: str, value: SLExpression) -> Assignment:
    return Assignment(target=_varref(name), value=value)


def _mapping(target: str, source: str) -> ParameterMapping:
    return ParameterMapping(
        target=_varref(target),
        source_type=MappingSource.VARIABLE,
        is_duration=False,
        is_source_global=False,
        source=_varref(source),
    )


def _dependency_writer() -> ModuleTypeDef:
    return ModuleTypeDef(
        name="DepWriter",
        moduleparameters=[Variable(name="Out", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=[_eq("Write", [_assign("Out", 1)])], sequences=[]),
        origin_file="Dependency.s",
        origin_lib="DependencyLib",
    )


def _instance(name: str, *, mappings: list[ParameterMapping], moduletype_name: str = "DepWriter") -> ModuleTypeInstance:
    return ModuleTypeInstance(header=_hdr(name), moduletype_name=moduletype_name, parametermappings=mappings)


def _root(
    *,
    submodules: list[SingleModule | FrameModule | ModuleTypeInstance],
    moduletype_defs: list[ModuleTypeDef],
    modulecode: ModuleCode,
    origin_file: str = "Root.s",
    origin_lib: str = "RootLib",
) -> BasePicture:
    return BasePicture(
        header=_hdr("Root"),
        localvariables=[Variable(name="GlobalTarget", datatype=ScalarDatatype.INTEGER)],
        moduletype_defs=moduletype_defs,
        submodules=submodules,
        modulecode=modulecode,
        origin_file=origin_file,
        origin_lib=origin_lib,
    )


def _multi_site_issues(bp: BasePicture) -> list[Issue]:
    return [issue for issue in analyze_dataflow(bp).issues if issue.kind == _MULTI_SITE_KIND]


def _root_write() -> ModuleCode:
    return ModuleCode(equationblocks=[_eq("RootWrite", [_assign("GlobalTarget", 0)])], sequences=[])


def test_dependency_mapped_write_conflicts_with_a_root_write() -> None:
    bp = _root(
        submodules=[_instance("DepInst", mappings=[_mapping("Out", "GlobalTarget")])],
        moduletype_defs=[_dependency_writer()],
        modulecode=_root_write(),
    )

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].module_path == ["Root"]
    assert issues[0].data is not None
    assert issues[0].data["symbol"] == "Root.GlobalTarget"


def test_two_dependency_instances_mapped_to_one_global_conflict() -> None:
    bp = _root(
        submodules=[
            _instance("DepInstA", mappings=[_mapping("Out", "GlobalTarget")]),
            _instance("DepInstB", mappings=[_mapping("Out", "GlobalTarget")]),
        ],
        moduletype_defs=[_dependency_writer()],
        modulecode=ModuleCode(equationblocks=[], sequences=[]),
    )

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["symbol"] == "Root.GlobalTarget"


def test_unmapped_dependency_instance_contributes_no_write() -> None:
    bp = _root(
        submodules=[_instance("DepInst", mappings=[])],
        moduletype_defs=[_dependency_writer()],
        modulecode=_root_write(),
    )

    assert _multi_site_issues(bp) == []


def test_dependency_instance_read_mapping_is_not_a_write() -> None:
    dependency = ModuleTypeDef(
        name="DepReader",
        moduleparameters=[Variable(name="In", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        moduledef=None,
        modulecode=ModuleCode(equationblocks=[_eq("Read", [_assign("Sink", _varref("In"))])], sequences=[]),
        origin_file="Dependency.s",
        origin_lib="DependencyLib",
    )
    bp = _root(
        submodules=[
            _instance("DepInst", mappings=[_mapping("In", "GlobalTarget")], moduletype_name="DepReader"),
        ],
        moduletype_defs=[dependency],
        modulecode=_root_write(),
    )

    assert _multi_site_issues(bp) == []


def test_single_module_mapping_still_reaches_the_parent_scope() -> None:
    single = SingleModule(
        header=_hdr("Single"),
        moduledef=None,
        moduleparameters=[Variable(name="Out", datatype=ScalarDatatype.INTEGER)],
        localvariables=[],
        submodules=[],
        modulecode=ModuleCode(equationblocks=[_eq("Write", [_assign("Out", 1)])], sequences=[]),
        parametermappings=[_mapping("Out", "GlobalTarget")],
    )
    bp = _root(
        submodules=[single],
        moduletype_defs=[],
        modulecode=_root_write(),
    )

    issues = _multi_site_issues(bp)

    assert len(issues) == 1
    assert issues[0].data is not None
    assert issues[0].data["symbol"] == "Root.GlobalTarget"

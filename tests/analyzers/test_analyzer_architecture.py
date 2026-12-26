# These tests deliberately exercise private analyzer seams.
# pyright: reportPrivateUsage=false

from __future__ import annotations

import ast
import re
from importlib.metadata import EntryPoints
from pathlib import Path
from types import SimpleNamespace

import pytest
from sattline_parser.models.ast_model import BasePicture, ModuleHeader

from sattlint.analyzers import plugin as plugin_module
from sattlint.analyzers import registry as registry_module
from sattlint.analyzers._registry_dispatch import run_registry_analyzer
from sattlint.analyzers._registry_spec_templates import AnalyzerSpecTemplate, default_spec_templates
from sattlint.analyzers.dataflow import DataflowAnalyzer
from sattlint.analyzers.framework import (
    AnalysisContext,
    AnalysisSharedArtifacts,
    AnalyzerLifecycleMixin,
    BasePictureAnalyzer,
    SimpleReport,
    VariableAnalysisArtifacts,
    build_analysis_context,
)
from sattlint.analyzers.plugin import (
    clear_registered_plugin_analyzers,
    get_registered_plugin_analyzers,
    register_analyzer,
)
from sattlint.analyzers.reset_contamination import ResetContaminationAnalyzer
from sattlint.analyzers.same_cycle import SameCycleAnalyzer
from sattlint.analyzers.shared.foundation import build_variable_analysis_artifacts as _build_foundation
from sattlint.analyzers.shared.variable_utils import VariablesConstMixin
from sattlint.analyzers.variables import VariablesAnalyzer
from sattlint.analyzers.variables._variable_issue_collection import VariablesIssueCollectionMixin
from sattlint.analyzers.variables._variable_traversal import VariablesTraversalMixin
from sattlint.analyzers.variables._variables_access import VariablesAccessMixin
from sattlint.analyzers.variables._variables_contracts import VariablesContractsMixin
from sattlint.analyzers.variables._variables_execution import VariablesExecutionMixin
from sattlint.analyzers.variables._variables_output_bindings import VariablesOutputBindingMixin
from sattlint.analyzers.variables._variables_submodules import VariablesSubmodulesMixin
from sattlint.models.load_diagnostics import LoadDiagnostics
from sattlint.models.project_graph import ProjectGraph

ANALYZER_DIR = Path(__file__).resolve().parents[2] / "src" / "sattlint" / "analyzers"
KEBAB_CASE_KEY = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _iter_analyzer_modules() -> list[Path]:
    module_paths = [
        path for path in ANALYZER_DIR.glob("*.py") if path.name != "__init__.py" and not path.name.startswith("_")
    ]
    module_paths.extend(path for path in ANALYZER_DIR.glob("*/__init__.py") if not path.parent.name.startswith("_"))
    return sorted(module_paths)


def _analyzer_module_name(path: Path) -> str:
    return f"{path.parent.name}.py" if path.name == "__init__.py" else path.name


def _top_level_function_names(module_path: Path) -> set[str]:
    module = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
    return {node.name for node in module.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _uses_absolute_analyzer_import(module: ast.Module) -> bool:
    for node in ast.walk(module):
        if (
            isinstance(node, ast.ImportFrom)
            and node.module
            and (node.module == "sattlint.analyzers" or node.module.startswith("sattlint.analyzers."))
        ):
            return True
    return False


def _uses_relative_analyzer_import(module: ast.Module) -> bool:
    return any(isinstance(node, ast.ImportFrom) and node.level == 1 for node in ast.walk(module))


def _module_level_private_module_aliases(module: ast.Module) -> list[str]:
    aliases: list[str] = []
    for node in module.body:
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None:
            for alias in node.names:
                if alias.name.startswith("_") and alias.asname and alias.asname.endswith("_module"):
                    aliases.append(alias.name)
        if not isinstance(node, ast.Assign):
            continue
        value = node.value
        if not isinstance(value, ast.Attribute) or not isinstance(value.value, ast.Name):
            continue
        if not value.value.id.endswith("_module"):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id.startswith("_"):
                aliases.append(target.id)
    return aliases


_BANNED_ANALYZER_BOUNDARY_PREFIXES = (
    "analyzers._registry_dispatch",
    "analyzers.registry._registry_dispatch",
    "analyzers.registry._registry_specs",
    "analyzers.registry._registry_spec_templates",
    "sattlint.analyzers._registry_dispatch",
    "sattlint.analyzers.registry._registry_dispatch",
    "sattlint.analyzers.registry._registry_specs",
    "sattlint.analyzers.registry._registry_spec_templates",
)


def _imports_banned_analyzer_boundary(module: ast.Module) -> bool:
    for node in ast.walk(module):
        if isinstance(node, ast.ImportFrom):
            imported_module = node.module or ""
            if any(
                imported_module == prefix or imported_module.startswith(f"{prefix}.")
                for prefix in _BANNED_ANALYZER_BOUNDARY_PREFIXES
            ):
                return True
            if imported_module in {"analyzers", "sattlint.analyzers"} and any(
                alias.name == "_registry_dispatch" for alias in node.names
            ):
                return True
        if isinstance(node, ast.Import):
            for alias in node.names:
                if any(
                    alias.name == prefix or alias.name.startswith(f"{prefix}.")
                    for prefix in _BANNED_ANALYZER_BOUNDARY_PREFIXES
                ):
                    return True
    return False


def test_registry_keys_are_kebab_case() -> None:
    invalid_keys = sorted(
        template.key for template in default_spec_templates() if not KEBAB_CASE_KEY.fullmatch(template.key)
    )
    assert invalid_keys == []


def test_every_template_entrypoint_exists_in_its_own_module() -> None:
    from importlib.util import find_spec  # noqa: PLC0415

    missing: list[tuple[str, str, str]] = []
    for template in default_spec_templates():
        module_spec = find_spec(template.module)
        origin = None if module_spec is None else module_spec.origin
        if origin is None:
            missing.append((template.key, template.module, template.entrypoint))
            continue
        if template.entrypoint not in _top_level_function_names(Path(origin)):
            missing.append((template.key, template.module, template.entrypoint))

    assert missing == []


def test_analyzer_modules_do_not_mix_absolute_and_relative_package_imports() -> None:
    mixed_import_modules: list[str] = []
    for path in _iter_analyzer_modules():
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if _uses_absolute_analyzer_import(module) and _uses_relative_analyzer_import(module):
            mixed_import_modules.append(_analyzer_module_name(path))

    assert mixed_import_modules == []


def test_non_analyzer_layers_reach_the_registry_only_through_its_public_package() -> None:
    project_dir = ANALYZER_DIR.parent
    direct_registry_importers: list[str] = []

    for path in sorted(project_dir.rglob("*.py")):
        if path.is_relative_to(ANALYZER_DIR):
            continue
        if path.name in {"analysis_catalog.py", "analysis_dispatch.py"}:
            continue
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if _imports_banned_analyzer_boundary(module):
            direct_registry_importers.append(str(path.relative_to(project_dir)))

    assert direct_registry_importers == []


def test_registry_package_compat_helpers_are_removed() -> None:
    assert not (ANALYZER_DIR / "registry" / "_registry_dispatch.py").exists()
    assert not (ANALYZER_DIR / "registry" / "_registry_specs.py").exists()
    assert not (ANALYZER_DIR / "registry" / "_registry_spec_templates.py").exists()


def test_variables_analyzer_uses_helper_mixins_instead_of_local_method_injection() -> None:
    expected_mixins = (
        VariablesIssueCollectionMixin,
        VariablesTraversalMixin,
        VariablesAccessMixin,
        VariablesContractsMixin,
        VariablesOutputBindingMixin,
        VariablesSubmodulesMixin,
        VariablesExecutionMixin,
        VariablesConstMixin,
    )

    for mixin in expected_mixins:
        assert mixin in VariablesAnalyzer.__mro__

    assert "_add_field_usage_asymmetry_issues" not in VariablesAnalyzer.__dict__
    assert "_repath_context" not in VariablesAnalyzer.__dict__
    assert "_canonical_path" not in VariablesAnalyzer.__dict__
    assert "_check_param_mapping" not in VariablesAnalyzer.__dict__
    assert "_has_out_of_origin_consumer" not in VariablesAnalyzer.__dict__
    assert "_walk_submodules" not in VariablesAnalyzer.__dict__
    assert "run" not in VariablesAnalyzer.__dict__
    assert "_is_const_candidate" not in VariablesAnalyzer.__dict__

    assert VariablesAnalyzer._add_field_usage_asymmetry_issues.__qualname__.startswith("VariablesIssueCollectionMixin.")
    assert VariablesAnalyzer._repath_context.__qualname__.startswith("VariablesTraversalMixin.")
    assert VariablesAnalyzer._canonical_path.__qualname__.startswith("VariablesAccessMixin.")
    assert VariablesAnalyzer._check_param_mapping.__qualname__.startswith("VariablesContractsMixin.")
    assert VariablesAnalyzer._has_out_of_origin_consumer.__qualname__.startswith("VariablesOutputBindingMixin.")
    assert VariablesAnalyzer._walk_submodules.__qualname__.startswith("VariablesSubmodulesMixin.")
    assert VariablesAnalyzer.run.__qualname__.startswith("VariablesExecutionMixin.")
    assert VariablesAnalyzer._is_const_candidate.__qualname__.startswith("VariablesConstMixin.")
    assert not (ANALYZER_DIR / "variables.py").exists()


def test_dataflow_analyzer_uses_shared_lifecycle_mixin() -> None:
    assert AnalyzerLifecycleMixin in DataflowAnalyzer.__mro__


def test_reset_contamination_module_uses_single_class_backed_owner() -> None:
    assert BasePictureAnalyzer in ResetContaminationAnalyzer.__mro__

    module_path = ANALYZER_DIR / "reset_contamination" / "__init__.py"
    module = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
    assert _module_level_private_module_aliases(module) == []
    assert not (ANALYZER_DIR / "_reset_contamination.py").exists()


_SHARED_ANALYZER_PACKAGES = frozenset({"framework", "shared"})
_ANALYZER_MODULE_DOTTED_PREFIX = "sattlint.analyzers."


def _analyzer_package(path: Path, analyzer_dir: Path = ANALYZER_DIR) -> str:
    relative = path.relative_to(analyzer_dir)
    if len(relative.parts) > 1:
        return relative.parts[0]
    return relative.stem


def _analyzer_absolute_module(path: Path, analyzer_dir: Path = ANALYZER_DIR) -> str:
    relative = path.relative_to(analyzer_dir.parents[1])
    parts = list(relative.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imported_modules_and_names(
    path: Path,
    node: ast.Import | ast.ImportFrom,
    analyzer_dir: Path = ANALYZER_DIR,
) -> tuple[list[str], list[str]]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names], []
    base_parts = _analyzer_absolute_module(path, analyzer_dir).split(".")
    if node.level > 0:
        upward = node.level - 1 if path.name == "__init__.py" else node.level
        root_parts = base_parts[: len(base_parts) - upward]
        root = ".".join(root_parts)
        imported_module = root if not node.module else f"{root}.{node.module}"
    else:
        imported_module = node.module or ""
    names = [alias.name for alias in node.names]
    return ([imported_module] if imported_module else []), names


def _analyzer_import_targets(path: Path, analyzer_dir: Path = ANALYZER_DIR) -> list[tuple[str, list[str]]]:
    module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    targets: list[tuple[str, list[str]]] = []
    for node in ast.walk(module):
        if not isinstance(node, ast.Import | ast.ImportFrom):
            continue
        modules, names = _imported_modules_and_names(path, node, analyzer_dir)
        for imported_module in modules:
            if imported_module.startswith(_ANALYZER_MODULE_DOTTED_PREFIX):
                targets.append((imported_module, names))
            elif isinstance(node, ast.ImportFrom) and imported_module == "sattlint.analyzers":
                for name in names:
                    targets.append((f"{imported_module}.{name}", []))
    return targets


def _private_analyzer_import_violations(analyzer_dir: Path = ANALYZER_DIR) -> list[str]:
    violations: list[str] = []
    for path in sorted(analyzer_dir.rglob("*.py")):
        source_package = _analyzer_package(path, analyzer_dir)
        for imported_module, names in _analyzer_import_targets(path, analyzer_dir):
            remainder = imported_module[len(_ANALYZER_MODULE_DOTTED_PREFIX) :].split(".")
            if not remainder or not remainder[0]:
                continue
            target_package = remainder[0]
            if target_package == source_package or target_package in _SHARED_ANALYZER_PACKAGES:
                continue
            module_segments = remainder[1:]
            private_module = any(segment.startswith("_") for segment in module_segments)
            private_name = any(name.startswith("_") for name in names)
            if private_module or private_name:
                relative = path.relative_to(analyzer_dir).as_posix()
                violations.append(f"{relative} imports private {imported_module} names={names}")
    return violations


def _shared_policy_import_violations(analyzer_dir: Path = ANALYZER_DIR) -> list[str]:
    violations: list[str] = []
    for package in sorted(_SHARED_ANALYZER_PACKAGES):
        for path in sorted((analyzer_dir / package).rglob("*.py")):
            for imported_module, _names in _analyzer_import_targets(path, analyzer_dir):
                remainder = imported_module[len(_ANALYZER_MODULE_DOTTED_PREFIX) :].split(".")
                if remainder and remainder[0] and remainder[0] not in _SHARED_ANALYZER_PACKAGES:
                    relative = path.relative_to(analyzer_dir).as_posix()
                    violations.append(f"{relative} imports {imported_module}")
    return violations


def test_analyzer_packages_import_each_other_only_through_public_or_shared_surfaces() -> None:
    assert _private_analyzer_import_violations() == []


def test_shared_foundation_packages_do_not_import_analyzer_policy() -> None:
    assert _shared_policy_import_violations() == []


def test_private_import_guard_covers_root_level_analyzer_modules(tmp_path: Path) -> None:
    analyzer_dir = tmp_path / "src" / "sattlint" / "analyzers"
    (analyzer_dir / "producer").mkdir(parents=True)
    (analyzer_dir / "producer" / "__init__.py").write_text("", encoding="utf-8")
    (analyzer_dir / "producer" / "_private.py").write_text("VALUE = 1\n", encoding="utf-8")
    (analyzer_dir / "root_consumer.py").write_text(
        "from .producer._private import VALUE\n",
        encoding="utf-8",
    )
    (analyzer_dir / "shared").mkdir()
    (analyzer_dir / "shared" / "__init__.py").write_text("", encoding="utf-8")
    (analyzer_dir / "shared" / "policy_breach.py").write_text(
        "from ..root_consumer import VALUE\n",
        encoding="utf-8",
    )

    assert _private_analyzer_import_violations(analyzer_dir) == [
        "root_consumer.py imports private sattlint.analyzers.producer._private names=['VALUE']"
    ]
    assert _shared_policy_import_violations(analyzer_dir) == [
        "shared/policy_breach.py imports sattlint.analyzers.root_consumer"
    ]


def test_analyzer_resolution_stays_on_parser_owned_apis() -> None:
    direct_parser_importers: list[str] = []
    local_resolution_definitions: list[str] = []
    for path in sorted(ANALYZER_DIR.rglob("*.py")):
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(module):
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".", 1)[0] == "sattline_parser":
                direct_parser_importers.append(str(path.relative_to(ANALYZER_DIR)))
            elif isinstance(node, ast.Import):
                if any(alias.name.split(".", 1)[0] == "sattline_parser" for alias in node.names):
                    direct_parser_importers.append(str(path.relative_to(ANALYZER_DIR)))
            elif isinstance(node, ast.ClassDef) and node.name in {
                "ContextBuilder",
                "ConcreteInstanceScopes",
                "ProjectIndex",
                "RecordGraph",
                "ScopeContext",
                "ScopeGraph",
                "SemanticSession",
            }:
                local_resolution_definitions.append(f"{path.relative_to(ANALYZER_DIR)}:{node.name}")

    assert direct_parser_importers == []
    assert local_resolution_definitions == []


def test_resolution_adapter_consumes_parser_owned_semantic_apis() -> None:
    adapter_path = ANALYZER_DIR.parent / "resolution" / "adapter.py"
    module = ast.parse(adapter_path.read_text(encoding="utf-8"), filename=str(adapter_path))
    imported_names: set[str] = set()
    for node in ast.walk(module):
        if isinstance(node, ast.ImportFrom) and node.module == "sattlint.parser_api":
            imported_names.update(alias.name for alias in node.names)

    assert {
        "ConcreteInstanceScopes",
        "InstanceBindingResolution",
        "InstanceVariableResolution",
        "ProjectIndex",
        "RecordGraph",
        "ScopeGraph",
        "expand_leaf_paths",
    } <= imported_names


def test_same_cycle_analyzer_composes_shared_services_instead_of_variables_base() -> None:
    assert VariablesAnalyzer not in SameCycleAnalyzer.__mro__
    assert not issubclass(SameCycleAnalyzer, VariablesAnalyzer)


def test_registry_runners_resolve_the_declared_entrypoint_lazily(monkeypatch: pytest.MonkeyPatch) -> None:
    from sattlint.analyzers import _registry_specs as registry_specs_module  # noqa: PLC0415

    base_picture = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    context = AnalysisContext(
        base_picture=base_picture,
        graph=ProjectGraph(diagnostics=LoadDiagnostics(unavailable_libraries={"MissingVendorLib"})),
        debug=True,
        target_is_library=True,
        config={"mode": "test"},
    )
    seen: list[str] = []

    def _run(analysis_context: AnalysisContext) -> SimpleReport:
        seen.append(analysis_context.base_picture.header.name)
        return SimpleReport(name=analysis_context.base_picture.header.name)

    module = SimpleNamespace(run=_run)
    imported: list[str] = []

    def _import(name: str) -> SimpleNamespace:
        imported.append(name)
        return module

    monkeypatch.setattr(registry_specs_module, "import_module", _import)
    template = AnalyzerSpecTemplate(
        key="demo",
        name="Demo",
        description="demo",
        module="sattlint.analyzers.demo",
        entrypoint="run",
        version="test-version",
    )
    monkeypatch.setattr(registry_specs_module, "default_spec_templates", lambda: (template,))

    built = registry_specs_module.build_default_analyzers()
    assert [spec.key for spec in built] == ["demo"]
    assert imported == []
    report = built[0].run(context)
    assert isinstance(report, SimpleReport)
    assert report.name == "Root"
    assert imported == ["sattlint.analyzers.demo"]
    assert seen == ["Root"]


def test_build_analysis_context_normalizes_config_and_shared_artifacts() -> None:
    base_picture = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )

    config = {"mode": "workspace"}
    context = build_analysis_context(
        base_picture,
        graph=ProjectGraph(diagnostics=LoadDiagnostics(unavailable_libraries={"MissingVendorLib"})),
        config=config,
        create_shared_artifacts=True,
    )

    assert context.config == {"mode": "workspace"}
    assert context.config is not config
    assert context.shared_artifacts is not None
    assert context.shared_artifacts.counters.shared_artifact_holders_created == 1
    assert context.unavailable_libraries == {"MissingVendorLib"}


def _make_foundation() -> VariableAnalysisArtifacts:
    base_picture = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    return _build_foundation(base_picture)


def test_ensure_foundation_builds_once_and_memoizes() -> None:
    shared = AnalysisSharedArtifacts()
    build_calls: list[int] = []

    def build_fn() -> VariableAnalysisArtifacts:
        build_calls.append(1)
        return _make_foundation()

    first = shared.ensure_foundation(build_fn)
    second = shared.ensure_foundation(build_fn)

    assert shared.variable_analysis is first
    assert second is first
    assert len(build_calls) == 1
    assert shared.counters.variable_foundation_builds == 1


# ---- Phase G: public register_analyzer developer API ----


def _no_entry_points(*, group: str) -> EntryPoints:
    del group
    return EntryPoints()


@pytest.fixture(autouse=True)
def _clean_plugin_registry(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(plugin_module, "entry_points", _no_entry_points)
    clear_registered_plugin_analyzers()
    yield
    clear_registered_plugin_analyzers()


def test_register_analyzer_builds_context_spec_with_contributes() -> None:
    @register_analyzer(
        key="my-plugin",
        version="test-1",
        contributes="my-plugin-artifacts",
        name="My Plugin",
        description="A plugin analyzer",
    )
    def run(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name="my-plugin")

    specs = get_registered_plugin_analyzers()
    assert len(specs) == 1
    spec = specs[0]
    assert spec.key == "my-plugin"
    assert spec.name == "My Plugin"
    assert spec.description == "A plugin analyzer"
    assert spec.contributes == "my-plugin-artifacts"
    assert spec.default_severity == "warning"
    assert spec.kinds == ()
    assert spec.enabled is True
    assert spec.slow is False
    assert spec.run is run


def test_register_analyzer_defaults_and_casefold_key() -> None:
    @register_analyzer(key="My-Upper", version="test-1")
    def run(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name="x")

    (spec,) = get_registered_plugin_analyzers()
    assert spec.name == "My-Upper"
    assert spec.contributes is None
    assert spec.default_severity == "warning"

    # Keys are canonicalized case-insensitively, so a second registration with
    # a different case is a duplicate key, not a silent replacement.
    with pytest.raises(ValueError, match="already registered"):

        @register_analyzer(key="my-upper", version="test-1")
        def run2(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name="y")

    (spec,) = get_registered_plugin_analyzers()
    assert spec.run is run


def test_disabled_plugin_is_not_selectable() -> None:
    @register_analyzer(key="disabled-plugin", version="test-1", enabled=False)
    def run(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name="disabled-plugin")

    assert "disabled-plugin" in {spec.key for spec in registry_module.get_default_analyzers()}
    assert "disabled-plugin" not in registry_module.get_selectable_analyzer_keys()


def test_plugin_order_is_independent_of_registration_order() -> None:
    @register_analyzer(key="zeta-plugin", version="test-1")
    def zeta(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name="zeta")

    @register_analyzer(key="alpha-plugin", version="test-1")
    def alpha(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name="alpha")

    assert [spec.key for spec in get_registered_plugin_analyzers()] == ["alpha-plugin", "zeta-plugin"]


def test_register_analyzer_rejects_a_builtin_key() -> None:
    with pytest.raises(ValueError, match="reserved by a built-in analyzer"):

        @register_analyzer(key="variables", version="test-1")
        def run(context: AnalysisContext) -> SimpleReport:
            return SimpleReport(name="shadow")

    assert get_registered_plugin_analyzers() == ()
    keys = [item.spec.key for item in registry_module.get_default_analyzer_catalog().analyzers]
    assert keys.count("variables") == 1


def test_plugin_registered_after_catalog_build_reaches_the_catalog() -> None:
    before = registry_module.get_default_analyzer_catalog()

    @register_analyzer(key="late-plugin", version="test-1")
    def run(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name="late")

    after = registry_module.get_default_analyzer_catalog()

    assert after is not before
    assert "late-plugin" in {item.spec.key for item in after.analyzers}
    assert "late-plugin" not in {item.spec.key for item in before.analyzers}


def test_clear_registered_plugin_analyzers_resets_registry() -> None:
    @register_analyzer(key="tmp-plugin", version="test-1")
    def run(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name="x")

    assert len(get_registered_plugin_analyzers()) == 1
    clear_registered_plugin_analyzers()
    assert get_registered_plugin_analyzers() == ()


def test_plugin_analyzers_merged_into_default_analyzers() -> None:
    @register_analyzer(key="merged-plugin", version="test-1")
    def run(context: AnalysisContext) -> SimpleReport:
        return SimpleReport(name="x")

    default_keys = {spec.key for spec in registry_module.get_default_analyzers()}
    assert "merged-plugin" in default_keys


def test_plugin_analyzer_runs_with_full_context_and_shared_artifacts() -> None:
    context_sa: list[AnalysisSharedArtifacts | None] = []

    @register_analyzer(key="context-consumer", version="test-1")
    def run(context: AnalysisContext) -> SimpleReport:
        context_sa.append(context.shared_artifacts)
        return SimpleReport(name="context-consumer")

    (spec,) = get_registered_plugin_analyzers()
    base_picture = BasePicture(
        header=ModuleHeader(name="Root", invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0)),
        datatype_defs=[],
        moduletype_defs=[],
        localvariables=[],
        submodules=[],
        modulecode=None,
        moduledef=None,
    )
    shared = AnalysisSharedArtifacts()
    shared.variable_analysis = _make_foundation()
    context = build_analysis_context(base_picture, shared_artifacts=shared)
    report = run_registry_analyzer(spec, context)

    assert isinstance(report, SimpleReport)
    assert context_sa == [shared]

"""AST/import-graph dependency guard for the layered ownership rules.

Forbids the cross-layer edges listed in the architecture-upgrade plan
(mechanical enforcement): layer code may only depend on the allowed layers.
A violation fails the suite via plain ``assert``, independent of grep.
"""

from __future__ import annotations

import ast
import textwrap
from collections.abc import Iterator
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "sattlint"

# Maps a source layer directory to the root-level import targets it must never use.
# Targets without a dot are matched as the first dotted segment (e.g. "cli" also
# bans "cli.app_commands"); "app_"/"_app_" ban the legacy flat facade modules.
_FORBIDDEN_LAYER_LINKS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("application", ("app", "app_", "_app_")),
    ("core", ("analyzers", "application", "cli")),
    ("project", ("application", "cli")),
    ("resolution", ("application", "project")),
    ("analyzers", ("application",)),
)


def _module_dotted_name(path: Path) -> str:
    """Absolute dotted module name, so relative imports resolve to ``sattlint.*``."""
    rel = path.relative_to(SRC_DIR)
    return ".".join(("sattlint", *rel.with_suffix("").parts))


def _resolve_imports(node: ast.AST, base_dotted: str) -> set[str]:
    resolved: set[str] = set()
    if isinstance(node, ast.Import):
        for alias in node.names:
            resolved.add(alias.name)
    elif isinstance(node, ast.ImportFrom):
        prefix_parts = base_dotted.split(".")
        root = ".".join(prefix_parts[: -node.level]) if node.level > 0 and node.level <= len(prefix_parts) else ""
        if node.module:
            resolved.add(node.module)
            if root:
                resolved.add(f"{root}.{node.module}")
        elif root:
            resolved.add(root)
        for alias in node.names:
            if node.module:
                resolved.add(f"{node.module}.{alias.name}")
                if root:
                    resolved.add(f"{root}.{node.module}.{alias.name}")
            elif root:
                resolved.add(f"{root}.{alias.name}")
    return resolved


def _import_nodes(module: ast.Module) -> Iterator[ast.Import | ast.ImportFrom]:
    """Every import in the module, including nested and ``TYPE_CHECKING`` ones."""
    for node in ast.walk(module):
        if isinstance(node, ast.Import | ast.ImportFrom):
            yield node


def _hits_target(module_name: str, target: str) -> bool:
    if not module_name.startswith("sattlint."):
        return False
    rest = module_name[len("sattlint.") :]
    return rest == target or rest.startswith(f"{target}.")


def test_forbidden_layer_links_are_absent() -> None:
    violations: list[str] = []
    for layer_dir, forbidden_targets in _FORBIDDEN_LAYER_LINKS:
        layer_root = SRC_DIR / layer_dir
        for path in sorted(layer_root.rglob("*.py")):
            base_dotted = _module_dotted_name(path)
            module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in _import_nodes(module):
                for imported in _resolve_imports(node, base_dotted):
                    for target in forbidden_targets:
                        if _hits_target(imported, target):
                            violations.append(f"{path.relative_to(SRC_DIR)}: imports {imported} (forbidden: {target})")

    assert violations == []


def test_guard_resolves_multi_level_relative_imports() -> None:
    module = ast.parse(
        textwrap.dedent(
            """
            from ...project.loading import load_program_ast
            from ..project.loading_support import record_project_warning
            """
        )
    )

    nested = {
        name for node in _import_nodes(module) for name in _resolve_imports(node, "sattlint.analyzers.icf.analyzer")
    }
    sibling = {
        name for node in _import_nodes(module) for name in _resolve_imports(node, "sattlint.graphics.graphics_helpers")
    }

    assert "sattlint.project.loading.load_program_ast" in nested
    assert "sattlint.project.loading_support.record_project_warning" in sibling


def test_guard_sees_imports_nested_in_type_checking_and_functions() -> None:
    module = ast.parse(
        textwrap.dedent(
            """
            from typing import TYPE_CHECKING

            if TYPE_CHECKING:
                from sattlint.cli import startup

            def load() -> None:
                from sattlint.core.syntax import CodeMode
            """
        )
    )
    imported = {name for node in _import_nodes(module) for name in _resolve_imports(node, "sattlint.core.example")}
    assert "sattlint.cli.startup" in imported
    assert "sattlint.core.syntax.CodeMode" in imported


_PROJECT_LOADER_LAYERS = ("core", "models", "resolution", "graphics", "analyzers")
_PROJECT_LOADER_TARGETS = (
    "project.loading",
    "project.loader_config",
    "project.loading_support",
    "project.parser_adapter",
)
#: Non-loader layers allowed to reach the loader. The layer table is complete:
#: no layer outside it may import the project loader, so this set stays empty.
_PROJECT_LOADER_EDGE_EXCEPTIONS: set[str] = set()


def test_only_the_documented_layers_reach_the_project_loader() -> None:
    found: set[str] = set()
    for layer_dir in _PROJECT_LOADER_LAYERS:
        for path in sorted((SRC_DIR / layer_dir).rglob("*.py")):
            base_dotted = _module_dotted_name(path)
            module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in _import_nodes(module):
                for imported in _resolve_imports(node, base_dotted):
                    if any(_hits_target(imported, target) for target in _PROJECT_LOADER_TARGETS):
                        found.add(path.relative_to(SRC_DIR).as_posix())
                        break
                else:
                    continue
                break

    assert found == _PROJECT_LOADER_EDGE_EXCEPTIONS


def test_analyzers_use_only_the_public_reporting_surface() -> None:
    violations: list[str] = []
    analyzers_root = SRC_DIR / "analyzers"
    for path in sorted(analyzers_root.rglob("*.py")):
        base_dotted = _module_dotted_name(path)
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in _import_nodes(module):
            for imported in _resolve_imports(node, base_dotted):
                if imported.startswith("sattlint.reporting._"):
                    violations.append(f"{path.relative_to(SRC_DIR)}: imports reporting internals {imported}")

    assert violations == []


def test_ui_layer_does_not_import_cli() -> None:
    """The UI depends on the application layer, never on the CLI surface.

    The only allowed edge between the two surfaces is the lazy shell launch in
    ``cli/startup.py``. A relative import from any UI module still resolves to
    ``sattlint.cli`` through the shared import resolver, so both spellings are
    caught here.
    """
    violations: list[str] = []
    ui_root = SRC_DIR / "ui"
    for path in sorted(ui_root.rglob("*.py")):
        base_dotted = _module_dotted_name(path)
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in _import_nodes(module):
            for imported in _resolve_imports(node, base_dotted):
                if _hits_target(imported, "cli"):
                    violations.append(f"{path.relative_to(SRC_DIR)}: imports {imported} (forbidden: cli)")

    assert violations == []


def test_reporting_does_not_import_analyzers() -> None:
    """Reporting reads the neutral findings package, never the analyzer layer."""
    violations: list[str] = []
    reporting_root = SRC_DIR / "reporting"
    for path in sorted(reporting_root.rglob("*.py")):
        base_dotted = _module_dotted_name(path)
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in _import_nodes(module):
            for imported in _resolve_imports(node, base_dotted):
                if _hits_target(imported, "analyzers"):
                    violations.append(f"{path.relative_to(SRC_DIR)}: imports {imported} (forbidden: analyzers)")

    assert violations == []


def test_runs_does_not_import_application() -> None:
    """Run history consumes the finding model directly, not application workflows."""
    violations: list[str] = []
    runs_root = SRC_DIR / "runs"
    for path in sorted(runs_root.rglob("*.py")):
        base_dotted = _module_dotted_name(path)
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in _import_nodes(module):
            for imported in _resolve_imports(node, base_dotted):
                if _hits_target(imported, "application"):
                    violations.append(f"{path.relative_to(SRC_DIR)}: imports {imported} (forbidden: application)")

    assert violations == []


def test_engine_is_not_imported_below_the_top_layers() -> None:
    # The project loader is the only path into the parser. A second top-level
    # orchestration module must not reappear; every layer reaches the loader
    # through ``project`` instead.
    violations: list[str] = []
    for path in sorted(SRC_DIR.rglob("*.py")):
        if path.name in {"__init__.py"}:
            continue
        base_dotted = _module_dotted_name(path)
        module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in _import_nodes(module):
            for imported in _resolve_imports(node, base_dotted):
                if _hits_target(imported, "engine"):
                    violations.append(f"{path.relative_to(SRC_DIR)}: imports {imported} (forbidden: engine)")

    assert violations == []


#: The reviewed package-level runtime edge set.
#:
#: This is debt, not a target architecture. A new edge fails the test so a
#: refactor must decide whether to add coupling or move the code. Removing an
#: edge also fails until the baseline is updated, so the graph only ratchets
#: down. Type-checking-only imports are excluded; function-local imports count
#: because they still create a runtime dependency when called.
_KNOWN_PACKAGE_EDGES = frozenset(
    {
        ("__main__", "cli"),
        ("analyzers", "config"),
        ("analyzers", "core"),
        ("analyzers", "findings"),
        ("analyzers", "graphics"),
        ("analyzers", "models"),
        ("analyzers", "project"),
        ("analyzers", "reporting"),
        ("analyzers", "resolution"),
        ("analyzers", "utils"),
        ("application", "analyzers"),
        ("application", "cache"),
        ("application", "change_review"),
        ("application", "config"),
        ("application", "core"),
        ("application", "findings"),
        ("application", "models"),
        ("application", "project"),
        ("application", "reporting"),
        ("application", "resolution"),
        ("application", "runs"),
        ("application", "utils"),
        ("cache", "analyzers"),
        ("cache", "config"),
        ("cache", "core"),
        ("cache", "findings"),
        ("cache", "models"),
        ("cache", "utils"),
        ("change_review", "cache"),
        ("change_review", "config"),
        ("change_review", "core"),
        ("change_review", "models"),
        ("change_review", "project"),
        ("change_review", "utils"),
        ("cli", "analyzers"),
        ("cli", "application"),
        ("cli", "cache"),
        ("cli", "config"),
        ("cli", "core"),
        ("cli", "plugins"),
        ("cli", "project"),
        ("cli", "runs"),
        ("cli", "ui"),
        ("cli", "utils"),
        ("config", "utils"),
        ("console", "utils"),
        ("core", "cache"),
        ("core", "config"),
        ("core", "models"),
        ("core", "resolution"),
        ("core", "utils"),
        ("findings", "models"),
        ("findings", "utils"),
        ("graphics", "config"),
        ("graphics", "core"),
        ("graphics", "models"),
        ("graphics", "resolution"),
        ("graphics", "utils"),
        ("graphics", "validation"),
        ("models", "utils"),
        ("plugins", "analyzers"),
        ("plugins", "application"),
        ("plugins", "config"),
        ("plugins", "utils"),
        ("project", "cache"),
        ("project", "config"),
        ("project", "core"),
        ("project", "graphics"),
        ("project", "models"),
        ("project", "utils"),
        ("project", "validation"),
        ("reporting", "core"),
        ("reporting", "findings"),
        ("reporting", "models"),
        ("reporting", "resolution"),
        ("reporting", "utils"),
        ("resolution", "utils"),
        ("runs", "cache"),
        ("runs", "core"),
        ("runs", "findings"),
        ("runs", "models"),
        ("ui", "analyzers"),
        ("ui", "application"),
        ("ui", "assets"),
        ("ui", "config"),
        ("ui", "core"),
        ("ui", "models"),
        ("ui", "plugins"),
        ("ui", "project"),
        ("ui", "runs"),
        ("ui", "utils"),
        ("validation", "models"),
    }
)


def _package_edges() -> set[tuple[str, str]]:
    """Runtime package-to-package edges, excluding TYPE_CHECKING-only imports."""
    packages = {path.name for path in SRC_DIR.iterdir() if path.is_dir()}
    edges: set[tuple[str, str]] = set()

    class _Visitor(ast.NodeVisitor):
        def __init__(self, path: Path, source: str) -> None:
            self.path = path
            self.source = source

        def visit_If(self, node: ast.If) -> None:
            if isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING":
                return
            self.generic_visit(node)

        def visit_Import(self, node: ast.Import) -> None:
            self._add(node)

        def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
            self._add(node)

        def _add(self, node: ast.Import | ast.ImportFrom) -> None:
            base_dotted = _module_dotted_name(self.path)
            for imported in _resolve_imports(node, base_dotted):
                if not imported.startswith("sattlint."):
                    continue
                target = imported[len("sattlint.") :].split(".", 1)[0]
                if target in packages and target != self.source:
                    edges.add((self.source, target))

    for path in sorted(SRC_DIR.rglob("*.py")):
        relative = path.relative_to(SRC_DIR)
        source = relative.parts[0] if len(relative.parts) > 1 else path.stem
        _Visitor(path, source).visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
    return edges


def test_package_dependency_edges_match_the_reviewed_baseline() -> None:
    actual = _package_edges()
    added = sorted(actual - _KNOWN_PACKAGE_EDGES)
    removed = sorted(_KNOWN_PACKAGE_EDGES - actual)

    assert not added and not removed, (
        "The package dependency graph changed. Review each edge and update the baseline:\n"
        f"added={added}\nremoved={removed}"
    )

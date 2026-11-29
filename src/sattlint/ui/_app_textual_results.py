from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.style import Style
from rich.text import Text

from ..application.findings import AnalysisFinding, finding_data_key, format_source_location, kind_human_label
from ..cli._findings import effective_finding_severity
from ..models._variable_issues import (
    DECLARATION_ROLE_LOCAL_VARIABLE,
    DECLARATION_ROLE_MODULE_PARAMETER,
    IssueKind,
)
from ..models.severity import SEVERITIES, Severity
from ..runs import (
    RunAnalyzerRecord,
    RunModuleRecord,
    RunRecord,
    RunSummary,
    RunTargetRecord,
    delete_run,
    list_runs,
    load_run,
)
from ..utils.casefolding import identifier_key
from ..utils.terminal_text import sanitize_terminal_label
from ._app_textual_shared import (
    _TEXTUAL_LIST_ITEM,
    _TEXTUAL_LIST_VIEW,
    _TEXTUAL_QUERY_ERRORS,
    _TEXTUAL_STATIC,
    _TEXTUAL_TREE,
    _TEXTUAL_VERTICAL,
    InteractionRequest,
    _query_required,
)

if _TEXTUAL_TREE is not None:
    from rich.cells import cell_len as _cell_len  # type: ignore[import-untyped]

    _TREE_TOGGLE_WIDTH = _cell_len(str(_TEXTUAL_TREE.ICON_NODE))
    _TREE_LEAF_ICON = "\u2022 "
    _TREE_LEAF_WIDTH = _cell_len(_TREE_LEAF_ICON)

    class _ResultsTree(_TEXTUAL_TREE):  # pyright: ignore[reportUntypedBaseClass]
        """Results tree that marks leaves and measures labels cheaply.

        A leaf node carries a dot instead of the expand triangle, so it is
        clear it has nothing to open. Textual's ``Tree._build`` re-measures
        every expanded label on each expand/collapse through ``render_label``
        (Rich ``Text`` copy/stylize/assemble). Overriding ``get_label_width``
        to measure the plain label avoids that work; the width is memoized per
        node and invalidated when the node's label or expand affordance
        changes.
        """

        def render_label(self, node: Any, base_style: Style, style: Style) -> Text:
            rendered = super().render_label(node, base_style, style)
            if node.allow_expand:
                return rendered
            return Text.assemble((_TREE_LEAF_ICON, base_style), rendered)

        def get_label_width(self, node: Any) -> int:
            label = node.label
            text = label.plain if isinstance(label, Text) else str(label)
            allow_expand = bool(node.allow_expand)
            cache_key = (text, allow_expand)
            cached = getattr(node, "_sattlint_label_width", None)
            if cached is not None and cached[0] == cache_key:
                return int(cached[1])
            width = _cell_len(text) + (_TREE_TOGGLE_WIDTH if allow_expand else _TREE_LEAF_WIDTH)
            node._sattlint_label_width = (cache_key, width)
            return width

else:  # pragma: no cover - optional dependency path
    _ResultsTree: Any = None


_DECLARATION_ROLE_LABELS: dict[str, str] = {
    DECLARATION_ROLE_MODULE_PARAMETER: "module parameter",
    DECLARATION_ROLE_LOCAL_VARIABLE: "local variable",
}
_DECLARATION_ROLE_ORDER: tuple[str, ...] = (
    DECLARATION_ROLE_MODULE_PARAMETER,
    DECLARATION_ROLE_LOCAL_VARIABLE,
)

# Same ordering and vocabulary the CLI reports for a finding.
_SEVERITY_ORDER: tuple[Severity, ...] = ("error", "warning", "info")
_SEVERITY_RANK: dict[str, int] = {severity: index for index, severity in enumerate(_SEVERITY_ORDER)}
_SEVERITY_STYLES: dict[str, str] = {
    "error": "bold #a30000",
    "warning": "bold #674600",
    "info": "#38545a",
}
_NO_FILTER_MATCH = "No findings match the current filters."
_NO_FINDINGS = "No findings for this module"


@dataclass(frozen=True, slots=True)
class _ResultsFilters:
    """The CLI-equivalent filters the Results view applies to a run."""

    analyzer: str = ""
    severity: str = ""
    module: str = ""

    def active(self) -> bool:
        return bool(self.analyzer or self.severity or self.module)

    def key(self) -> tuple[str, str, str]:
        return (self.analyzer, self.severity, self.module)


_RESULTS_FILTER_FIELDS: tuple[str, ...] = ("analyzer", "severity", "module")
_RESULTS_FILTER_PROMPTS: dict[str, tuple[str, str]] = {
    "analyzer": (
        "Filter by analyzer",
        "Type an analyzer key or name to show only its findings. Leave blank to clear.",
    ),
    "severity": (
        "Filter by severity",
        "Type error, warning, or info. Leave blank or all to clear.",
    ),
    "module": (
        "Filter by module prefix",
        "Type a module path prefix such as Root.A. Leave blank to clear.",
    ),
}


def _normalize_severity_filter(raw: str) -> str | None:
    """A supported severity, an empty clear value, or ``None`` for a typo."""
    text = raw.strip().casefold()
    if not text or text == "all":
        return ""
    return text if text in SEVERITIES else None


def _module_prefix_key(raw: str) -> tuple[str, ...]:
    text = raw.strip().replace("/", ".").removesuffix(".*").strip(".")
    if not text:
        return ()
    return _module_path_key(tuple(part for part in text.split(".") if part))


def _path_matches_prefix(path: tuple[str, ...], prefix: tuple[str, ...]) -> bool:
    return not prefix or _module_path_key(path)[: len(prefix)] == prefix


def _analyzer_matches_filter(analyzer: RunAnalyzerRecord, raw: str) -> bool:
    text = raw.strip().casefold()
    if not text:
        return True
    return text in {analyzer.key.strip().casefold(), analyzer.name.strip().casefold()}


def _severity_for(finding: AnalysisFinding, analyzer_key: str) -> Severity:
    return effective_finding_severity(finding, analyzer_key)


def _highest_severity(severities: list[Severity]) -> Severity:
    return min(severities, key=lambda severity: _SEVERITY_RANK.get(severity, len(_SEVERITY_ORDER)))


def _severity_tag(severity: Severity) -> Text:
    return Text(f"[{severity}] ", style=_SEVERITY_STYLES.get(severity, ""))


def _filtered_findings(
    target: RunTargetRecord,
    root_name: str,
    aliases: dict[str, tuple[str, ...]],
    analyzer: RunAnalyzerRecord,
    filters: _ResultsFilters,
) -> tuple[AnalysisFinding, ...]:
    """The analyzer's findings that satisfy every active filter."""
    if not filters.active():
        return analyzer.findings
    if not _analyzer_matches_filter(analyzer, filters.analyzer):
        return ()
    prefix = _module_prefix_key(filters.module)
    selected: list[AnalysisFinding] = []
    for finding in analyzer.findings:
        if filters.severity and _severity_for(finding, analyzer.key) != filters.severity:
            continue
        if prefix:
            path = _normalized_finding_path(target, root_name, finding, analyzer, aliases)
            if not _path_matches_prefix(path, prefix):
                continue
        selected.append(finding)
    return tuple(selected)


def _filtered_target(target: RunTargetRecord, filters: _ResultsFilters) -> RunTargetRecord:
    if not filters.active():
        return target
    root_name = _target_root_name(target)
    aliases = _module_path_aliases(target, root_name) if filters.module else {}
    return replace(
        target,
        analyzers=tuple(
            replace(
                analyzer,
                findings=_filtered_findings(target, root_name, aliases, analyzer, filters),
            )
            for analyzer in target.analyzers
        ),
    )


def _new_results_tree() -> Any:
    tree = _ResultsTree("", id="results-tree")
    # Selecting a node reveals its findings; only the expand affordance (or
    # space) changes the tree shape. Textual's default also toggles on select.
    tree.auto_expand = False
    return tree


@dataclass(frozen=True, slots=True)
class _ModuleSelection:
    target: RunTargetRecord
    path: tuple[str, ...]
    aliases: dict[str, tuple[str, ...]]


@dataclass(slots=True)
class _ModuleNavigation:
    """The first module selection to reveal after a tree render."""

    first_selection: _ModuleSelection | None = None


def _format_run_timestamp(iso_text: str) -> str:
    """Format an ISO run timestamp without the 'T'/'Z' separators."""
    if not iso_text:
        return iso_text
    try:
        dt = datetime.fromisoformat(iso_text.replace("Z", "+00:00"))
    except ValueError:
        return iso_text
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _run_summary_label(summary: RunSummary) -> str:
    timestamp = _format_run_timestamp(summary.finished_at)
    if len(timestamp) < 16:
        return timestamp
    return f"{timestamp[5:16]} ({summary.finding_count} findings, {summary.issue_count} occurrences)"


_LEADING_MODULE_PATH_RE = re.compile(r"^\[[^\]]+\]\s*")


def _context_label(finding: AnalysisFinding) -> str:
    """The expression/context to show in the findings report.

    Prefers the analyzer-provided ``data["context"]`` (e.g. ``TargetVal =>
    SourceVal``); otherwise falls back to the message with the leading
    ``[Module.Path]`` annotation stripped (the selected module supplies the path).
    """
    message = _LEADING_MODULE_PATH_RE.sub("", finding.message).strip()
    if finding.kind == "unused_datatype" and finding.module_path:
        return finding.module_path[-1].removeprefix("DataType:")
    if finding.kind == "unused_datatype_field" and finding.module_path:
        datatype = finding.module_path[-1].removeprefix("DataType:")
        field_prefix = f"datatype '{datatype}'."
        return message.removeprefix(field_prefix)
    data = finding.data
    if finding.kind in {"field_read_only", "field_never_read"}:
        variable = data.get("variable_name")
        field = data.get("field_path")
        return f"{variable}.{field}" if variable and field else message
    context = data.get("relation", data.get("context"))
    if context:
        return str(context)
    return message


def _site_label(finding: AnalysisFinding) -> str | None:
    """The containing EquationBlock / Sequence / step for a finding, if known."""
    site = finding.data.get("site")
    if site:
        return str(site)
    return None


def _finding_declaration_role(finding: AnalysisFinding) -> str | None:
    """The declaration kind a finding belongs to, when the run recorded it."""
    role = finding.data.get("declaration_role")
    if isinstance(role, str) and role in _DECLARATION_ROLE_LABELS:
        return role
    return None


def _declaration_role_sort_key(role: str | None) -> int:
    if role in _DECLARATION_ROLE_ORDER:
        return _DECLARATION_ROLE_ORDER.index(role)
    return len(_DECLARATION_ROLE_ORDER)


def _finding_group_label(kind: str, role: str | None) -> str:
    if role is None:
        return kind_human_label(kind)
    role_label = _DECLARATION_ROLE_LABELS[role]
    if kind == IssueKind.UNUSED.value:
        return f"Unused {role_label}"
    return f"{kind_human_label(kind)} — {role_label}"


def _module_node_label(label: str, *, has_findings: bool) -> Text:
    """A markup-free tree label for a target or module.

    The content is sanitized so a control character in a module name cannot
    reach the terminal, and ``Text`` keeps it literal instead of parsing
    bracketed text as Rich markup.
    """
    content = sanitize_terminal_label(label)
    return Text(content, style="bold #674600") if has_findings else Text(content)


def _finding_label(finding: AnalysisFinding, *, occurrence_count: int = 1) -> str:
    label = _context_label(finding)
    if label.casefold() == kind_human_label(finding.kind).casefold():
        label = _LEADING_MODULE_PATH_RE.sub("", finding.message).strip()
    if occurrence_count > 1:
        label += f" \u00d7{occurrence_count}"
    return label


def _readable_site(site: str) -> str:
    parts: list[str] = []
    for segment in site.split(" > "):
        tokens = segment.split(":")
        if tokens[0] in {"SQ", "SUBSEQ"} and len(tokens) == 2:
            parts.append(tokens[1])
        elif tokens[0] == "STEP" and len(tokens) == 3:
            parts.extend((tokens[1], tokens[2].capitalize()))
        elif tokens[0] in {"EQ", "TRANS", "TRANS-SUB"} and len(tokens) == 2:
            label = "Equation" if tokens[0] == "EQ" else "Transition"
            parts.append(f"{label} {tokens[1]}")
        elif tokens[0] in {"ALT", "PAR"} and len(tokens) == 3 and tokens[2].isdigit():
            label = "Alternative" if tokens[0] == "ALT" else "Parallel branch"
            parts.append(f"{label} {int(tokens[2]) + 1}")
        else:
            parts.append(segment)
    return " \u203a ".join(parts)


def _finding_location(finding: AnalysisFinding) -> str | None:
    """The one-based source location the finding records, if any."""
    return format_source_location(
        file=finding.file,
        line=finding.line,
        column=finding.column,
        end_line=finding.end_line,
    )


def _finding_details(finding: AnalysisFinding) -> list[str]:
    details: list[str] = []
    location = _finding_location(finding)
    if location:
        details.append(f"Location: {location}")
    message = _LEADING_MODULE_PATH_RE.sub("", finding.message).strip()
    context = _finding_label(finding)
    if message and context.casefold() not in message.casefold():
        details.append(message)
    previous_sites = finding.data.get("previous_sites")
    if isinstance(previous_sites, (list, tuple)):
        details.extend(f"Previous write: {_readable_site(str(site))}" for site in previous_sites)
    for key, label in (("target_display_name", "Target"), ("source_display_name", "Source")):
        value = finding.data.get(key)
        if value:
            details.append(f"{label}: {value}")
    if finding.explanation:
        details.append(f"Why it matters: {finding.explanation}")
    if finding.suggestion:
        details.append(f"Suggested fix: {finding.suggestion}")
    return details


def _finding_groups(
    analyzer: RunAnalyzerRecord,
) -> list[tuple[str, str | None, list[tuple[AnalysisFinding, int]]]]:
    """Group findings by issue kind, declaration role, message, and site.

    Identical findings repeated at the same site across instance paths are
    represented once with an occurrence count. Kinds keep their first-seen
    order; within a kind, module parameters come before local variables, and
    findings with no declaration kind come last.
    """
    counts: dict[tuple[str, str | None, str, str | None, str], int] = {}
    representatives: dict[tuple[str, str | None, str, str | None, str], AnalysisFinding] = {}
    order: list[tuple[str, str | None, str, str | None, str]] = []
    for finding in analyzer.findings:
        key = (
            finding.kind,
            _finding_declaration_role(finding),
            finding.message,
            _site_label(finding),
            finding_data_key(finding),
        )
        if key not in representatives:
            representatives[key] = finding
            counts[key] = 0
            order.append(key)
        counts[key] += 1

    kind_order: list[str] = []
    role_order: dict[str, list[str | None]] = {}
    for kind, role, _message, _site, _data in order:
        if kind not in role_order:
            kind_order.append(kind)
            role_order[kind] = []
        if role not in role_order[kind]:
            role_order[kind].append(role)

    groups: list[tuple[str, str | None, list[tuple[AnalysisFinding, int]]]] = []
    for kind in kind_order:
        roles = sorted(role_order[kind], key=_declaration_role_sort_key)
        for role in roles:
            items = [(representatives[key], counts[key]) for key in order if key[0] == kind and key[1] == role]
            if items:
                groups.append((kind, role, items))
    return groups


def _finding_module_path(finding: AnalysisFinding, analyzer: RunAnalyzerRecord) -> tuple[str, ...]:
    return finding.module_path if finding.module_path else (analyzer.name,)


def _module_path_key(path: tuple[str, ...]) -> tuple[str, ...]:
    """The language identity key for a module path.

    Every segment of a module path is a parser-owned name, so the path keys
    with the CP1252 identity rule rather than Unicode case folding.
    """
    return tuple(identifier_key(part) for part in path)


def _analyzer_label(analyzer: RunAnalyzerRecord) -> str:
    label = analyzer.name
    return label if analyzer.status == "completed" else f"{label} — {analyzer.status}"


def _mark_leaf_nodes(root: Any) -> None:
    """Disallow expansion on nodes without children after the tree is built.

    Nodes are created before their children are attached, so the final child
    count decides which nodes are leaves.
    """
    for node in _walk_tree_nodes(root):
        node.allow_expand = bool(node.children)


def _auto_expand_single_child_chains(root: Any) -> None:
    """Expand every descendant that has exactly one child.

    Chains of single-child branch nodes (common for nested module paths and
    sites) carry no navigation choice, so opening them up front saves the user
    from clicking through each level. The root is left untouched so the hidden
    top level is not implicitly expanded.
    """
    stack = list(root.children)
    while stack:
        node = stack.pop()
        if len(node.children) == 1:
            node.expand()
        stack.extend(node.children)


def _module_label(module: RunModuleRecord) -> str:
    if module.moduletype_name:
        return f"{module.name} {module.moduletype_name}"
    return f"{module.name} ({module.kind})" if module.kind else module.name


def _normalized_finding_path(
    target: RunTargetRecord,
    root_name: str,
    finding: AnalysisFinding,
    analyzer: RunAnalyzerRecord,
    aliases: dict[str, tuple[str, ...]] | None = None,
) -> tuple[str, ...]:
    path = _finding_module_path(finding, analyzer)
    if identifier_key(path[0]) == identifier_key(target.target_name):
        normalized = (root_name, *path[1:])
    elif identifier_key(path[0]) == identifier_key(root_name):
        normalized = path
    else:
        normalized = (root_name, *path)
    if aliases is not None and len(normalized) > 1:
        invoked_path = aliases.get(identifier_key(normalized[1]))
        if invoked_path is not None:
            return (*invoked_path, *normalized[2:])
    return normalized


def _module_path_aliases(target: RunTargetRecord, root_name: str) -> dict[str, tuple[str, ...]]:
    paths = [
        _normalized_finding_path(target, root_name, finding, analyzer)
        for analyzer in target.analyzers
        for finding in analyzer.findings
    ]
    direct_names = {identifier_key(path[1]) for path in paths if len(path) > 1 and ":" not in path[1]}
    candidates: dict[str, dict[tuple[str, ...], tuple[str, ...]]] = {}
    if target.module is not None:
        actual_roots = {identifier_key(child.name) for child in target.module.children}
        pending = [(child, (root_name, child.name)) for child in target.module.children]
        while pending:
            module, path = pending.pop()
            name = identifier_key(module.name)
            if len(path) > 2 and module.moduletype_name and name in direct_names and name not in actual_roots:
                candidates.setdefault(name, {})[_module_path_key(path)] = path
            pending.extend((child, (*path, child.name)) for child in module.children)
    else:
        direct_findings = {identifier_key(path[1]) for path in paths if len(path) == 2}
        for path in paths:
            for length in range(3, len(path) + 1):
                name = identifier_key(path[length - 1])
                if name in direct_names and name not in direct_findings:
                    invoked_path = path[:length]
                    candidates.setdefault(name, {})[_module_path_key(invoked_path)] = invoked_path
    return {name: next(iter(matches.values())) for name, matches in candidates.items() if len(matches) == 1}


def _add_module_children(
    parent: Any,
    children: tuple[RunModuleRecord, ...],
    path: tuple[str, ...],
    target: RunTargetRecord,
    branches: dict[tuple[str, ...], Any],
    finding_paths: set[tuple[str, ...]],
    finding_prefixes: set[tuple[str, ...]],
    aliases: dict[str, tuple[str, ...]],
) -> None:
    for child in children:
        child_path = (*path, child.name)
        if _module_path_key(child_path) not in finding_prefixes:
            continue
        merged_paths = [child_path]
        final = child
        retained_children = tuple(
            descendant
            for descendant in final.children
            if _module_path_key((*child_path, descendant.name)) in finding_prefixes
        )
        while len(retained_children) == 1 and _module_path_key(child_path) not in finding_paths:
            final = retained_children[0]
            child_path = (*child_path, final.name)
            merged_paths.append(child_path)
            retained_children = tuple(
                descendant
                for descendant in final.children
                if _module_path_key((*child_path, descendant.name)) in finding_prefixes
            )
        label = _module_label(final)
        if len(merged_paths) > 1:
            label = f"{'.'.join(segment[-1] for segment in merged_paths)}{label.removeprefix(final.name)}"
        child_key = _module_path_key(child_path)
        child_node = parent.add(
            _module_node_label(
                label,
                has_findings=child_key in finding_paths,
            ),
            data=_ModuleSelection(target, child_path, aliases),
        )
        for merged_path in merged_paths:
            branches[_module_path_key(merged_path)] = child_node
        _add_module_children(
            child_node,
            retained_children,
            child_path,
            target,
            branches,
            finding_paths,
            finding_prefixes,
            aliases,
        )


def _fallback_module_children(
    path: tuple[str, ...], path_children: dict[tuple[str, ...], dict[str, str]]
) -> tuple[RunModuleRecord, ...]:
    key = _module_path_key(path)
    return tuple(
        RunModuleRecord(name=name, children=_fallback_module_children((*path, name), path_children))
        for name in path_children.get(key, {}).values()
    )


def _results_targets(record: RunRecord) -> list[RunTargetRecord]:
    targets = list(record.targets)
    if any(analyzer.findings for analyzer in record.project_analyzers):
        targets.append(
            RunTargetRecord(
                target_name="Project",
                analyzers=record.project_analyzers,
            )
        )
    return targets


def _target_root_name(target: RunTargetRecord) -> str:
    module = target.module
    roots = {
        finding.module_path[0] for analyzer in target.analyzers for finding in analyzer.findings if finding.module_path
    }
    return (
        module.name.split(":", 1)[-1]
        if module is not None
        else next(iter(roots))
        if len(roots) == 1
        else target.target_name
    )


def _populate_module_navigation(
    tree: Any,
    record: RunRecord,
    *,
    filters: _ResultsFilters | None = None,
) -> _ModuleNavigation:
    tree.reset("", data=None)
    tree.show_root = False
    active_filters = filters if filters is not None else _ResultsFilters()
    navigation = _ModuleNavigation()
    for raw_target in _results_targets(record):
        target = _filtered_target(raw_target, active_filters)
        if not any(analyzer.findings for analyzer in target.analyzers):
            continue
        module = target.module
        root_name = _target_root_name(target)
        aliases = _module_path_aliases(target, root_name)
        selection = _ModuleSelection(target, (root_name,), aliases)
        if navigation.first_selection is None:
            navigation.first_selection = selection
        root_label = (
            _module_label(module)
            if module
            else f"{target.target_name}:{root_name}"
            if identifier_key(root_name) != identifier_key(target.target_name)
            else target.target_name
        )
        finding_paths = {
            _module_path_key(_normalized_finding_path(target, root_name, finding, analyzer, aliases))
            for analyzer in target.analyzers
            for finding in analyzer.findings
        }
        finding_prefixes = {path[:length] for path in finding_paths for length in range(1, len(path) + 1)}
        root_key = (identifier_key(root_name),)
        root_node = tree.root.add(
            _module_node_label(
                root_label,
                has_findings=root_key in finding_paths,
            ),
            data=selection,
        )
        branches = {root_key: root_node}

        if module is not None:
            _add_module_children(
                root_node,
                module.children,
                selection.path,
                target,
                branches,
                finding_paths,
                finding_prefixes,
                aliases,
            )
        else:
            path_children: dict[tuple[str, ...], dict[str, str]] = {}
            for analyzer in target.analyzers:
                for finding in analyzer.findings:
                    path = _normalized_finding_path(target, root_name, finding, analyzer, aliases)
                    for length in range(1, len(path)):
                        parent_key = _module_path_key(path[:length])
                        path_children.setdefault(parent_key, {}).setdefault(identifier_key(path[length]), path[length])

            _add_module_children(
                root_node,
                _fallback_module_children(selection.path, path_children),
                selection.path,
                target,
                branches,
                finding_paths,
                finding_prefixes,
                aliases,
            )
        for analyzer in target.analyzers:
            for finding in analyzer.findings:
                path = _normalized_finding_path(target, root_name, finding, analyzer, aliases)
                for length in range(2, len(path) + 1):
                    prefix = path[:length]
                    key = _module_path_key(prefix)
                    if key not in branches:
                        parent_key = _module_path_key(prefix[:-1])
                        node = branches[parent_key].add(
                            _module_node_label(
                                prefix[-1],
                                has_findings=key in finding_paths,
                            ),
                            data=_ModuleSelection(target, prefix, aliases),
                        )
                        branches[key] = node
    _mark_leaf_nodes(tree.root)
    _auto_expand_single_child_chains(tree.root)
    tree.root.expand()
    return navigation


def _details_control_line(detail_index: int, *, expanded: bool) -> Text:
    line = Text("  ")
    control = Text("Hide details" if expanded else "Details", style="underline #001ba3")
    control.stylize(Style(meta={"@click": f"toggle_details({detail_index})"}))
    line.append_text(control)
    return line


@dataclass(frozen=True, slots=True)
class _RenderedFinding:
    """Both states of one finding, so a Details toggle only reassembles text."""

    index: int
    collapsed: tuple[Text, ...]
    expanded: tuple[Text, ...]

    def lines(self, expanded_details: frozenset[int]) -> tuple[Text, ...]:
        return self.expanded if self.index in expanded_details else self.collapsed


@dataclass(frozen=True, slots=True)
class _ReportModel:
    """A rendered findings pane whose entries are already built once."""

    entries: tuple[Text | _RenderedFinding, ...]
    empty_text: str

    def render(self, expanded_details: frozenset[int] = frozenset()) -> Text:
        lines: list[Text] = []
        for entry in self.entries:
            if isinstance(entry, _RenderedFinding):
                lines.extend(entry.lines(expanded_details))
            else:
                lines.append(entry)
        return Text("\n").join(lines) if lines else Text(self.empty_text, style="dim")


def _rendered_finding(
    finding: AnalysisFinding,
    *,
    occurrence_count: int,
    detail_index: int,
    analyzer_key: str,
) -> _RenderedFinding:
    header = Text("  ")
    header.append_text(_severity_tag(_severity_for(finding, analyzer_key)))
    header.append_text(
        Text(
            sanitize_terminal_label(_finding_label(finding, occurrence_count=occurrence_count)),
            style="bold",
        )
    )
    header_lines: list[Text] = [header]
    location = _finding_location(finding)
    if location:
        header_lines.append(Text(sanitize_terminal_label(f"  {location}"), style="#38545a"))
    site = _site_label(finding)
    if site:
        header_lines.append(Text(sanitize_terminal_label(f"  {_readable_site(site)}"), style="#38545a"))
    details = _finding_details(finding)
    if not details:
        lines = tuple(header_lines)
        return _RenderedFinding(detail_index, lines, lines)
    return _RenderedFinding(
        detail_index,
        (*header_lines, _details_control_line(detail_index, expanded=False)),
        (
            *header_lines,
            _details_control_line(detail_index, expanded=True),
            *(Text(sanitize_terminal_label(f"  {detail}")) for detail in details),
        ),
    )


def _build_report_model(
    selection: _ModuleSelection,
    *,
    show_empty_analyzers: bool,
    filters: _ResultsFilters,
) -> _ReportModel:
    target = selection.target
    path = _module_path_key(selection.path)
    entries: list[Text | _RenderedFinding] = []
    detail_index = 0
    # An analyzer with no findings is not a finding that the filters hid, so
    # the empty-analyzer line is only meaningful without active filters.
    show_empty = show_empty_analyzers and not filters.active()
    for analyzer in target.analyzers:
        matching_findings: list[AnalysisFinding] = []
        for finding in analyzer.findings:
            normalized = _normalized_finding_path(target, selection.path[0], finding, analyzer, selection.aliases)
            if _module_path_key(normalized) != path:
                continue
            if not _finding_in_report(finding, analyzer, filters, normalized):
                continue
            matching_findings.append(finding)
        matching = tuple(matching_findings)
        if not matching and not (show_empty and len(path) == 1 and not analyzer.findings):
            continue
        if entries:
            entries.append(Text(""))
        entries.append(Text(sanitize_terminal_label(_analyzer_label(analyzer)), style="bold #001ba3"))
        if not matching:
            entries.append(Text("  No findings", style="dim"))
            continue
        for kind, declaration_role, items in _finding_groups(
            RunAnalyzerRecord(key=analyzer.key, name=analyzer.name, status=analyzer.status, findings=matching)
        ):
            severity = _highest_severity([_severity_for(finding, analyzer.key) for finding, _count in items])
            entries.append(
                Text(
                    sanitize_terminal_label(
                        f"{_finding_group_label(kind, declaration_role)} ({sum(count for _, count in items)}) "
                        f"[{severity}]"
                    ),
                    style="bold #674600",
                )
            )
            for finding_index, (finding, occurrence_count) in enumerate(items):
                if finding_index:
                    entries.append(Text(""))
                entries.append(
                    _rendered_finding(
                        finding,
                        occurrence_count=occurrence_count,
                        detail_index=detail_index,
                        analyzer_key=analyzer.key,
                    )
                )
                detail_index += 1
    return _ReportModel(tuple(entries), _NO_FILTER_MATCH if filters.active() else _NO_FINDINGS)


def _finding_in_report(
    finding: AnalysisFinding,
    analyzer: RunAnalyzerRecord,
    filters: _ResultsFilters,
    normalized_path: tuple[str, ...],
) -> bool:
    """Whether a finding at the selected module passes every active filter."""
    if not filters.active():
        return True
    if not _analyzer_matches_filter(analyzer, filters.analyzer):
        return False
    if filters.severity and _severity_for(finding, analyzer.key) != filters.severity:
        return False
    return _path_matches_prefix(normalized_path, _module_prefix_key(filters.module))


def _module_findings_report(
    selection: _ModuleSelection,
    *,
    show_empty_analyzers: bool,
    expanded_details: frozenset[int] = frozenset(),
    filters: _ResultsFilters | None = None,
) -> Text:
    model = _build_report_model(
        selection,
        show_empty_analyzers=show_empty_analyzers,
        filters=filters if filters is not None else _ResultsFilters(),
    )
    return model.render(expanded_details)


if _TEXTUAL_STATIC is not None:

    class _FindingsReport(_TEXTUAL_STATIC):
        def __init__(
            self,
            content: str = "",
            *,
            id: str | None = None,
            markup: bool = True,
        ) -> None:
            super().__init__(content, id=id, markup=markup)
            self._selection: _ModuleSelection | None = None
            self._show_empty = False
            self._filters = _ResultsFilters()
            self._model: _ReportModel | None = None
            self._expanded_details: set[int] = set()
            self._build_count = 0

        @property
        def build_count(self) -> int:
            """How many times the pane's render model was built."""
            return self._build_count

        def set_selection(
            self,
            selection: _ModuleSelection,
            *,
            show_empty_analyzers: bool,
            filters: _ResultsFilters | None = None,
        ) -> None:
            self._selection = selection
            self._show_empty = show_empty_analyzers
            self._filters = filters if filters is not None else _ResultsFilters()
            self._expanded_details = set()
            self._model = _build_report_model(
                selection,
                show_empty_analyzers=show_empty_analyzers,
                filters=self._filters,
            )
            self._build_count += 1
            self._refresh_report()

        def _refresh_report(self) -> None:
            if self._model is not None:
                self.update(self._model.render(frozenset(self._expanded_details)))

        def action_toggle_details(self, index: int) -> None:
            if index in self._expanded_details:
                self._expanded_details.remove(index)
            else:
                self._expanded_details.add(index)
            # The model is reused: only the expanded lines are swapped in.
            self._refresh_report()

else:
    _FindingsReport = None


def on_tree_node_selected(self: Any, event: Any) -> None:
    node = getattr(event, "node", None)
    data = getattr(node, "data", None)
    if isinstance(data, _ModuleSelection):
        _select_results_module(self, data)


def on_tree_node_highlighted(self: Any, event: Any) -> None:
    data = getattr(getattr(event, "node", None), "data", None)
    if isinstance(data, _ModuleSelection):
        _select_results_module(self, data)


def _select_results_module(self: Any, selection: _ModuleSelection) -> None:
    current = getattr(self, "_selected_results_module", None)
    if current is not None and current.target is selection.target and current.path == selection.path:
        return
    self._selected_results_module = selection
    findings_report = getattr(self, "_results_findings_widget", None)
    if findings_report is not None:
        findings_report.set_selection(
            selection,
            show_empty_analyzers=self._results_show_empty_analyzers(),
            filters=_results_filters(self),
        )


def _current_project_path(self: Any) -> str:
    """The open project file, or an empty string when no project is open.

    Only the project path can identify a stored run. The user config file is
    never a run's project, so runs started before a project is opened are not
    attributed to it.
    """
    raw_path = getattr(self, "_project_path", None)
    return "" if raw_path is None else str(raw_path)


def _project_path_key(path_text: str) -> str:
    """A project path key that ignores separators and relative roots.

    A stored run may report ``C:/work/a.slproj`` while the open project is
    ``C:\\work\\a.slproj``; both name one file. Resolving first folds relative
    and absolute spellings together and uses the platform separator, and the
    platform's own path rule then decides which spellings denote one file, so
    two case-different names stay distinct where the filesystem treats them as
    different files.
    """
    if not path_text.strip():
        return ""
    path = Path(path_text).expanduser()
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    return os.path.normcase(str(resolved))


def _results_run_summaries(self: Any) -> tuple[RunSummary, ...]:
    """Stored runs that belong to the open project file.

    A run stored before the project path was recorded cannot be attributed to a
    project, so it is not listed. Its record stays on disk until it ages out.
    """
    project_path = self._current_project_path()
    if not project_path:
        return ()
    project_key = _project_path_key(str(project_path))
    return tuple(summary for summary in list_runs() if _project_path_key(summary.project_path) == project_key)


def _apply_results_list_index(list_view: Any, index: int) -> None:
    """Sync the ListView index once the rebuilt items are mounted.

    ``ListView.append`` mounts items asynchronously, so assigning ``index``
    during the rebuild can target a still-empty list. This runs after a refresh
    (when the items are present) so arrow-key navigation starts from the
    highlighted run; the ``-highlight`` class is applied at creation in
    ``_refresh_results_runs_list`` and is not affected by this.
    """
    if 0 <= index < len(list_view.children):
        list_view.index = index


def _refresh_results_runs_list(self: Any) -> None:
    try:
        list_view = self.query_one("#results-runs-list", _TEXTUAL_LIST_VIEW)
    except _TEXTUAL_QUERY_ERRORS:
        return

    summaries = _results_run_summaries(self)
    self._results_run_summaries = list(summaries)
    selected_id = getattr(self._selected_run_record, "run_id", None) if self._selected_run_record is not None else None
    highlight_index = None
    if selected_id is not None:
        for index, summary in enumerate(summaries):
            if summary.run_id == selected_id:
                highlight_index = index
                break
    if highlight_index is None and summaries:
        highlight_index = 0

    # Keep the already-mounted items when the content is unchanged so the
    # selected run stays highlighted; only rebuild when the labels differ.
    existing_labels = [
        str(getattr(next(iter(child.children), _TEXTUAL_STATIC("")), "renderable", "")) for child in list_view.children
    ]
    new_labels = [_run_summary_label(summary) for summary in summaries]
    if existing_labels != new_labels:
        # ``ListView.append`` mounts items asynchronously, so ``index`` alone
        # cannot highlight the freshly appended run reliably. Applying the
        # ``-highlight`` class at creation keeps the selected run visible even
        # when the index assignment runs before the items are mounted.
        list_view.clear()
        for index, summary in enumerate(summaries):
            item = _TEXTUAL_LIST_ITEM(_TEXTUAL_STATIC(_run_summary_label(summary)))
            if index == highlight_index:
                item.set_class(True, "-highlight")
            list_view.append(item)
        if highlight_index is not None:
            list_view.call_after_refresh(_apply_results_list_index, list_view, highlight_index)
    elif highlight_index is not None:
        list_view.index = highlight_index


def _render_selected_run(self: Any) -> None:
    record = getattr(self, "_selected_run_record", None)
    if record is None:
        return
    self._render_results_tree(record)


def _render_results_tree(self: Any, record: RunRecord) -> None:
    if _TEXTUAL_TREE is None:
        self._write_output("Results tree is unavailable in the current Textual session.")
        return
    previous_run_id = getattr(self, "_results_tree_run_id", None)
    self._selected_run_record = record
    tree = getattr(self, "_results_tree_widget", None)
    if tree is None:
        tree = _new_results_tree()
        tree_host = _query_required(self, "#results-tree-host", _TEXTUAL_VERTICAL)
        tree_host.mount(tree)
        self._results_tree_widget = tree
        self._results_tree_render_key = None
        self._results_tree_run_id = None
    findings_report = getattr(self, "_results_findings_widget", None)
    if findings_report is None:
        findings_report = _FindingsReport(
            "",
            id="results-findings-report",
            markup=False,
        )
        _query_required(self, "#results-findings-host", _TEXTUAL_VERTICAL).mount(findings_report)
        self._results_findings_widget = findings_report
    filters = _results_filters(self)
    render_key = (record.run_id, filters.key())
    if getattr(self, "_results_tree_render_key", None) != render_key:
        navigation = _populate_module_navigation(tree, record, filters=filters)
        self._results_tree_render_key = render_key
        self._results_tree_run_id = record.run_id
        self._selected_results_module = None
        if navigation.first_selection is not None:
            _select_results_module(self, navigation.first_selection)
        else:
            message = _NO_FILTER_MATCH if filters.active() else "No findings"
            if filters.active():
                tree.reset(message, data=None)
                tree.show_root = True
            findings_report.update(message)
    elif self._selected_results_module is not None:
        findings_report.set_selection(
            self._selected_results_module,
            show_empty_analyzers=self._results_show_empty_analyzers(),
            filters=filters,
        )
    self._refresh_shell_state()
    if record.run_id != previous_run_id:
        self._write_output("Select a module to inspect its findings.")


def _request_results_run_selection(self: Any, run_id: str) -> None:
    """Load the run the user highlighted in the runs list, deferred.

    A highlight used to read the run from disk and rebuild the tree inline, so
    holding an arrow key down through a long list paid for every run on the way
    past. The request is deferred and coalesced instead: only the run the user
    settles on is read and rendered.
    """
    if not run_id or run_id == getattr(self, "_results_tree_run_id", None):
        return
    if run_id == self._results_pending_run_id:
        return
    self._results_pending_run_id = run_id
    self.call_after_refresh(self._apply_pending_results_run_selection)


def _apply_pending_results_run_selection(self: Any) -> None:
    run_id = self._results_pending_run_id
    self._results_pending_run_id = None
    if run_id is None or run_id == getattr(self, "_results_tree_run_id", None):
        return
    record = load_run(run_id)
    if record is None:
        self._report_error("Could not load run", "That run could not be loaded.")
        return
    self._selected_run_record = record
    self._render_selected_run()


def _results_show_empty_analyzers(self: Any) -> bool:
    return bool(getattr(self, "_results_show_empty_analyzers_flag", False))


def _toggle_results_show_empty_analyzers(self: Any) -> None:
    self._results_show_empty_analyzers_flag = not self._results_show_empty_analyzers()
    self._write_output(
        "Now showing analyzers with no findings."
        if self._results_show_empty_analyzers()
        else "Hiding analyzers with no findings."
    )
    self._render_selected_run()


def _results_filters(self: Any) -> _ResultsFilters:
    filters = getattr(self, "_results_filter_state", None)
    return filters if isinstance(filters, _ResultsFilters) else _ResultsFilters()


def _results_filter_summary(filters: _ResultsFilters) -> str:
    if not filters.active():
        return "Cleared all results filters."
    parts = [
        f"analyzer {filters.analyzer}" if filters.analyzer else "",
        f"severity {filters.severity}" if filters.severity else "",
        f"module {filters.module}" if filters.module else "",
    ]
    return "Results filters: " + ", ".join(part for part in parts if part) + "."


def _prompt_results_filter(self: Any, field: str) -> None:
    if field not in _RESULTS_FILTER_FIELDS:
        return
    if getattr(self, "_active_view", None) != "results":
        self._write_output("Results filters are available in the Results view.")
        return
    if self._interaction_screen_active() or getattr(self, "_active_request", None) is not None:
        return
    current = _results_filters(self)
    title, message = _RESULTS_FILTER_PROMPTS[field]
    request = InteractionRequest(
        kind="prompt",
        title=title,
        message=message,
        default=str(getattr(current, field)),
    )
    self.present_request(request, on_response_fn=lambda response: _apply_results_filter(self, field, response))


def _apply_results_filter(self: Any, field: str, raw: object) -> None:
    """Set or clear one Results filter and rebuild the tree with it."""
    if field not in _RESULTS_FILTER_FIELDS:
        return
    text = "" if raw is None else str(raw).strip()
    if field == "severity":
        normalized = _normalize_severity_filter(text)
        if normalized is None:
            self._write_output(f"Unknown severity '{text}'. Use error, warning, info, or all.")
            return
        text = normalized
    current = _results_filters(self)
    if field == "analyzer":
        updated = replace(current, analyzer=text)
    elif field == "severity":
        updated = replace(current, severity=text)
    else:
        updated = replace(current, module=text)
    self._results_filter_state = updated
    self._selected_results_module = None
    self._write_output(_results_filter_summary(updated))
    self._render_selected_run()


def _clear_results_filters(self: Any) -> None:
    self._results_filter_state = _ResultsFilters()
    self._selected_results_module = None
    self._write_output("Cleared all results filters.")
    self._render_selected_run()


def action_filter_results_analyzer(self: Any) -> None:
    _prompt_results_filter(self, "analyzer")


def action_filter_results_severity(self: Any) -> None:
    _prompt_results_filter(self, "severity")


def action_filter_results_module(self: Any) -> None:
    _prompt_results_filter(self, "module")


def action_clear_results_filters(self: Any) -> None:
    _clear_results_filters(self)


def results_filter_help_lines() -> tuple[str, ...]:
    """The Results filter keys and their meaning, for the help popup."""
    return (
        "Results Filters",
        "=" * 16,
        "",
        "  f   Filter by analyzer key or name",
        "  s   Filter by severity (error, warning, info)",
        "  m   Filter by module path prefix, for example Root.A",
        "  r   Clear all results filters",
        "",
        "A filter that matches nothing says so in the module tree and the findings pane.",
    )


def _expand_all_results(self: Any) -> None:
    tree = getattr(self, "_results_tree_widget", None)
    if tree is None:
        self._write_output("No analysis results are available yet.")
        return
    for node in _walk_tree_nodes(tree.root, include_root=True):
        node.expand()
    self._write_output("Expanded all results.")


def _collapse_all_results(self: Any) -> None:
    tree = getattr(self, "_results_tree_widget", None)
    if tree is None:
        self._write_output("No analysis results are available yet.")
        return
    for node in _walk_tree_nodes(tree.root, include_root=True):
        node.collapse()
    tree.root.expand()
    self._write_output("Collapsed all results.")


def _walk_tree_nodes(node: Any, *, include_root: bool = False) -> list[Any]:
    nodes: list[Any] = [node] if include_root else []
    for child in getattr(node, "children", ()):
        nodes.append(child)
        nodes.extend(_walk_tree_nodes(child))
    return nodes


def _refresh_results_view(self: Any) -> None:
    self._refresh_results_runs_list()
    summaries = getattr(self, "_results_run_summaries", [])
    if not summaries:
        self._selected_run_record = None
        self._selected_results_module = None
        self._results_tree_run_id = None
        self._results_tree_render_key = None
        tree = getattr(self, "_results_tree_widget", None)
        if tree is not None:
            tree.reset("No matching runs", data=None)
        findings_report = getattr(self, "_results_findings_widget", None)
        if findings_report is not None:
            findings_report.update("No findings")
        if not bool(getattr(self, "_results_empty_state_written", False)):
            self._results_empty_state_written = True
            self._write_output("No saved runs for this configuration. Run analyses from the Analyze view.")
        return
    self._results_empty_state_written = False
    current_id = getattr(self._selected_run_record, "run_id", None)
    if current_id is None or not any(summary.run_id == current_id for summary in summaries):
        summary = summaries[0]
        record = load_run(summary.run_id)
        if record is None:
            self._report_error("Could not load run", "That run could not be loaded.")
            return
        self._selected_run_record = record
    self._render_selected_run()


def _delete_selected_run(self: Any) -> None:
    record = getattr(self, "_selected_run_record", None)
    if record is None:
        self._write_output("No run is selected.")
        return
    if self._active_request is not None:
        return

    run_label = _format_run_timestamp(record.finished_at)

    def _do_delete(response: object) -> None:
        if not bool(response):
            self._write_output("Delete canceled.")
            return
        if not delete_run(record.run_id):
            self._write_output("That run could not be deleted.")
            return
        self._write_output(f"Deleted run {run_label}.")
        self._selected_run_record = None
        self._refresh_results_view()
        self._refresh_shell_state()

    self.present_request(
        InteractionRequest(
            kind="confirm",
            title="Delete run",
            message=f"Delete the stored run from {run_label}? This cannot be undone.",
            note="The run and its results will be removed from the run history.",
        ),
        on_response_fn=_do_delete,
    )


if TYPE_CHECKING:

    class _TextualResultsMixin:
        def on_tree_node_selected(self, event: Any) -> None: ...
        def on_tree_node_highlighted(self, event: Any) -> None: ...
        def _current_project_path(self) -> str: ...
        def _refresh_results_runs_list(self) -> None: ...
        def _render_results_tree(self, record: RunRecord) -> None: ...
        def _render_selected_run(self) -> None: ...
        def _request_results_run_selection(self, run_id: str) -> None: ...
        def _apply_pending_results_run_selection(self) -> None: ...
        def _expand_all_results(self) -> None: ...
        def _collapse_all_results(self) -> None: ...
        def _results_show_empty_analyzers(self) -> bool: ...
        def _toggle_results_show_empty_analyzers(self) -> None: ...
        def _results_filters(self) -> _ResultsFilters: ...
        def _apply_results_filter(self, field: str, raw: object) -> None: ...
        def _clear_results_filters(self) -> None: ...
        def action_filter_results_analyzer(self) -> None: ...
        def action_filter_results_severity(self) -> None: ...
        def action_filter_results_module(self) -> None: ...
        def action_clear_results_filters(self) -> None: ...
        def _delete_selected_run(self) -> None: ...
        def _refresh_results_view(self) -> None: ...
else:

    class _TextualResultsMixin:
        """Provides the Results view: run selection and the results tree."""

        on_tree_node_selected = on_tree_node_selected
        on_tree_node_highlighted = on_tree_node_highlighted
        _current_project_path = _current_project_path
        _refresh_results_runs_list = _refresh_results_runs_list
        _render_results_tree = _render_results_tree
        _render_selected_run = _render_selected_run
        _request_results_run_selection = _request_results_run_selection
        _apply_pending_results_run_selection = _apply_pending_results_run_selection
        _expand_all_results = _expand_all_results
        _collapse_all_results = _collapse_all_results
        _results_show_empty_analyzers = _results_show_empty_analyzers
        _toggle_results_show_empty_analyzers = _toggle_results_show_empty_analyzers
        _results_filters = _results_filters
        _apply_results_filter = _apply_results_filter
        _clear_results_filters = _clear_results_filters
        action_filter_results_analyzer = action_filter_results_analyzer
        action_filter_results_severity = action_filter_results_severity
        action_filter_results_module = action_filter_results_module
        action_clear_results_filters = action_clear_results_filters
        _delete_selected_run = _delete_selected_run
        _refresh_results_view = _refresh_results_view

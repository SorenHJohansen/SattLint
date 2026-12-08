# pyright: reportPrivateUsage=false
# The UI modules share the private query helper and the _QueryHost protocol by
# design.

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast
from weakref import WeakKeyDictionary

from rich.cells import cell_len as _cell_len
from rich.style import Style
from rich.text import Text
from textual.containers import Vertical as _VerticalBase
from textual.css.query import NoMatches, WrongType
from textual.widgets import ListItem as _ListItemBase
from textual.widgets import ListView as _ListViewBase
from textual.widgets import Tree as _TreeBase

from ..application.findings import (
    AnalysisFinding,
    finding_data_key,
    format_source_location,
    kind_human_label,
)
from ..cli._findings import effective_finding_severity
from ..models._variable_issues import (
    DECLARATION_ROLE_LOCAL_VARIABLE,
    DECLARATION_ROLE_MODULE_PARAMETER,
    IssueKind,
)
from ..models.severity import Severity
from ..runs import (
    RunAnalyzerRecord,
    RunModuleRecord,
    RunRecord,
    RunSummary,
    RunTargetRecord,
    delete_run,
    list_runs,
    load_run,
    load_run_acknowledgements,
    prune_unreadable_runs,
    runs_dir_location,
    save_run_acknowledgements,
)
from ..runs.finding_keys import finding_acknowledgement_key
from ..utils.casefolding import identifier_key
from ..utils.terminal_text import sanitize_terminal_label
from ._app_textual_shared import (
    InteractionRequest,
    _CompatStatic,
    _InteractionResponse,
    _query_required,
    _QueryHost,
)
from ._app_textual_widgets import _ConfirmScreen

if TYPE_CHECKING:
    from textual.widgets._tree import TreeNode as _TreeNode


@dataclass(frozen=True, slots=True)
class _ModuleSelection:
    target: RunTargetRecord
    path: tuple[str, ...]
    aliases: dict[str, tuple[str, ...]]


#: The data a results tree node carries: the module it opens, or ``None`` for
#: the hidden root and for nodes the view builds without a selection.
_ResultsNodeData = _ModuleSelection | None

#: Label widths memoized per node, invalidated when the label or the expand
#: affordance changes.
_LABEL_WIDTH_CACHE: WeakKeyDictionary[_TreeNode[_ResultsNodeData], tuple[tuple[str, bool], int]] = WeakKeyDictionary()


def _new_navigation_nodes() -> dict[tuple[str, tuple[str, ...]], _TreeNode[_ResultsNodeData]]:
    return {}


def _new_navigation_labels() -> dict[tuple[str, tuple[str, ...]], str]:
    return {}


def _new_finding_paths() -> set[tuple[str, ...]]:
    return set()


_TREE_TOGGLE_WIDTH = _cell_len(str(_TreeBase.ICON_NODE))
_TREE_LEAF_ICON = "\u2022 "
_TREE_LEAF_WIDTH = _cell_len(_TREE_LEAF_ICON)


class _ResultsTreeImpl(_TreeBase[_ResultsNodeData]):
    """Results tree that marks leaves and measures labels cheaply.

    A leaf node carries a dot instead of the expand triangle, so it is
    clear it has nothing to open. Textual's ``Tree._build`` re-measures
    every expanded label on each expand/collapse through ``render_label``
    (Rich ``Text`` copy/stylize/assemble). Overriding ``get_label_width``
    to measure the plain label avoids that work; the width is memoized per
    node and invalidated when the node's label or expand affordance
    changes.
    """

    def render_label(self, node: _TreeNode[_ResultsNodeData], base_style: Style, style: Style) -> Text:
        rendered = super().render_label(node, base_style, style)
        if node.allow_expand:
            return rendered
        return Text.assemble((_TREE_LEAF_ICON, base_style), rendered)

    def get_label_width(self, node: _TreeNode[_ResultsNodeData]) -> int:
        label = node.label
        text = label.plain if isinstance(label, Text) else str(label)
        allow_expand = bool(node.allow_expand)
        cache_key = (text, allow_expand)
        cached = _LABEL_WIDTH_CACHE.get(node)
        if cached is not None and cached[0] == cache_key:
            return cached[1]
        width = _cell_len(text) + (_TREE_TOGGLE_WIDTH if allow_expand else _TREE_LEAF_WIDTH)
        _LABEL_WIDTH_CACHE[node] = (cache_key, width)
        return width


_ResultsTree = _ResultsTreeImpl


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
_NO_FINDINGS = "No findings for this module"
_NO_FINDINGS_IN_RUN = "No findings in this run"
_RESULTS_NO_PROJECT = "Open a configuration to browse run history."
_RESULTS_NO_RUNS = "No saved runs for this configuration. Run an analysis from Analyze."
_RESULTS_SELECT_RUN = "Select a run to browse its modules."
_RESULTS_SELECT_MODULE = "Select a module to inspect its findings."
_RESULTS_LOADING = "Loading run..."
_RESULTS_EMPTY_CLASS = "results-empty-state"
#: A run this large took long enough to render that a loading line is worth
#: painting first; smaller runs finish inside one frame.
_RESULTS_LOADING_FINDING_THRESHOLD = 200


def _severity_for(finding: AnalysisFinding, analyzer_key: str) -> Severity:
    return effective_finding_severity(finding, analyzer_key)


def _highest_severity(severities: list[Severity]) -> Severity:
    return min(severities, key=lambda severity: _SEVERITY_RANK.get(severity, len(_SEVERITY_ORDER)))


def _severity_tag(severity: Severity) -> Text:
    return Text(f"[{severity}] ", style=_SEVERITY_STYLES.get(severity, ""))


def _new_results_tree() -> _ResultsTree:
    tree = _ResultsTree("", id="results-tree")
    # Selecting a node reveals its findings; only the expand affordance (or
    # space) changes the tree shape. Textual's default also toggles on select.
    tree.auto_expand = False
    return tree


@dataclass(slots=True)
class _ModuleNavigation:
    """The module tree nodes and the state needed to recolor them.

    Nodes and labels are keyed by the analyzed target and module path, so two
    targets that both contain a module named ``BasePicture`` keep separate
    entries. ``finding_paths`` stays path-only because it only marks whether a
    node that already belongs to a target has a finding under it.
    """

    first_selection: _ModuleSelection | None = None
    nodes: dict[tuple[str, tuple[str, ...]], _TreeNode[_ResultsNodeData]] = field(default_factory=_new_navigation_nodes)
    labels: dict[tuple[str, tuple[str, ...]], str] = field(default_factory=_new_navigation_labels)
    finding_paths: set[tuple[str, ...]] = field(default_factory=_new_finding_paths)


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
    return timestamp[5:16] if len(timestamp) >= 16 else timestamp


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


def _module_node_label(label: str, *, has_findings: bool, fully_acknowledged: bool = False) -> Text:
    """A markup-free tree label for a target or module.

    The content is sanitized so a control character in a module name cannot
    reach the terminal, and ``Text`` keeps it literal instead of parsing
    bracketed text as Rich markup.
    """
    content = sanitize_terminal_label(label)
    if fully_acknowledged:
        return Text(content, style="bold #1b7f3a")
    return Text(content, style="bold #674600") if has_findings else Text(content)


def _finding_label(finding: AnalysisFinding, *, occurrence_count: int = 1) -> str:
    label = _context_label(finding)
    if label.casefold() == kind_human_label(finding.kind).casefold():
        label = _LEADING_MODULE_PATH_RE.sub("", finding.message).strip()
    if occurrence_count > 1:
        label += f" \u00d7{occurrence_count}"
    return label


_SITE_MARKERS: frozenset[str] = frozenset({"SQ", "SUBSEQ", "STEP", "EQ", "TRANS", "TRANS-SUB", "ALT", "PAR"})


def _readable_site_marker(tokens: list[str]) -> str | None:
    """Format one recognized site marker, or return ``None`` for a plain path."""
    if tokens[0] in {"SQ", "SUBSEQ"} and len(tokens) == 2:
        return tokens[1]
    if tokens[0] == "STEP" and len(tokens) == 3:
        return f"{tokens[1]} \u203a {tokens[2].capitalize()}"
    if tokens[0] in {"EQ", "TRANS", "TRANS-SUB"} and len(tokens) == 2:
        label = "Equation" if tokens[0] == "EQ" else "Transition"
        return f"{label} {tokens[1]}"
    if tokens[0] in {"ALT", "PAR"} and len(tokens) == 3 and tokens[2].isdigit():
        label = "Alternative" if tokens[0] == "ALT" else "Parallel branch"
        return f"{label} {int(tokens[2]) + 1}"
    return None


def _readable_site_segment(segment: str) -> str:
    if segment.strip().casefold() == "instance":
        return ""
    tokens = segment.split(":")
    if tokens[0] in _SITE_MARKERS:
        return _readable_site_marker(tokens) or segment
    if ":" not in segment:
        return segment
    while tokens and tokens[-1].strip().casefold() == "instance":
        tokens.pop()
    if not tokens:
        return ""
    marker_index = next(
        (index for index in range(len(tokens) - 1, 0, -1) if tokens[index] in _SITE_MARKERS),
        None,
    )
    if marker_index is None:
        return ".".join(part for part in tokens if part)
    path = ".".join(part for part in tokens[:marker_index] if part)
    marker = _readable_site_marker(tokens[marker_index:])
    if not path:
        return marker or ""
    return f"{path} \u203a {marker}" if marker else path


def _readable_site(site: str) -> str:
    parts = [part for segment in site.split(" > ") if (part := _readable_site_segment(segment))]
    return " \u203a ".join(parts)


def _finding_details(finding: AnalysisFinding) -> list[str]:
    details: list[str] = []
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
            groups.append((kind, role, items))
    return groups


_MODULE_KIND_SUFFIX_RE = re.compile(r"<(?:BP|SM|FM|TD|MT:[^>]*)>$")


def _strip_module_kind_suffix(segment: str) -> str:
    """Drop an analyzer display suffix such as ``<BP>`` or ``<MT:Name>``."""
    return _MODULE_KIND_SUFFIX_RE.sub("", segment)


def _finding_module_path(finding: AnalysisFinding, analyzer: RunAnalyzerRecord) -> tuple[str, ...]:
    path = finding.module_path if finding.module_path else (analyzer.name,)
    return tuple(_strip_module_kind_suffix(segment) for segment in path)


def _module_path_key(path: tuple[str, ...]) -> tuple[str, ...]:
    """The language identity key for a module path.

    Every segment of a module path is a parser-owned name, so the path keys
    with the CP1252 identity rule rather than Unicode case folding.
    """
    return tuple(identifier_key(part) for part in path)


def _analyzer_label(analyzer: RunAnalyzerRecord) -> str:
    label = analyzer.name
    return label if analyzer.status == "completed" else f"{label} — {analyzer.status}"


def _mark_leaf_nodes(root: _TreeNode[_ResultsNodeData]) -> None:
    """Disallow expansion on nodes without children after the tree is built.

    Nodes are created before their children are attached, so the final child
    count decides which nodes are leaves.
    """
    for node in _walk_tree_nodes(root):
        node.allow_expand = bool(node.children)


def _auto_expand_single_child_chains(root: _TreeNode[_ResultsNodeData]) -> None:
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
    return _strip_module_kind_suffix(module.name)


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
        pending: list[tuple[RunModuleRecord, tuple[str, ...]]] = [
            (child, (root_name, child.name)) for child in target.module.children
        ]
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
    parent: _TreeNode[_ResultsNodeData],
    children: tuple[RunModuleRecord, ...],
    path: tuple[str, ...],
    target: RunTargetRecord,
    target_key: str,
    branches: dict[tuple[str, ...], _TreeNode[_ResultsNodeData]],
    finding_paths: set[tuple[str, ...]],
    finding_prefixes: set[tuple[str, ...]],
    aliases: dict[str, tuple[str, ...]],
    navigation: _ModuleNavigation,
    fully_acknowledged: set[tuple[str, tuple[str, ...]]],
) -> None:
    for child in children:
        child_path = (*path, child.name)
        if _module_path_key(child_path) not in finding_prefixes:
            continue
        merged_paths: list[tuple[str, ...]] = [child_path]
        final: RunModuleRecord = child
        retained_children: tuple[RunModuleRecord, ...] = tuple(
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
        node_key = (target_key, child_key)
        child_node = parent.add(
            _module_node_label(
                label,
                has_findings=child_key in finding_paths,
                fully_acknowledged=node_key in fully_acknowledged,
            ),
            data=_ModuleSelection(target, child_path, aliases),
        )
        navigation.nodes[node_key] = child_node
        navigation.labels[node_key] = label
        for merged_path in merged_paths:
            branches[_module_path_key(merged_path)] = child_node
        _add_module_children(
            child_node,
            retained_children,
            child_path,
            target,
            target_key,
            branches,
            finding_paths,
            finding_prefixes,
            aliases,
            navigation,
            fully_acknowledged,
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
                target_name="Configuration",
                analyzers=record.project_analyzers,
            )
        )
    return targets


def _target_root_name(target: RunTargetRecord) -> str:
    module = target.module
    roots = {
        _strip_module_kind_suffix(finding.module_path[0])
        for analyzer in target.analyzers
        for finding in analyzer.findings
        if finding.module_path
    }
    return (
        _strip_module_kind_suffix(module.name.split(":", 1)[-1])
        if module is not None
        else next(iter(roots))
        if len(roots) == 1
        else target.target_name
    )


def _fully_acknowledged_paths(
    record: RunRecord,
    acknowledged: frozenset[str],
) -> set[tuple[str, tuple[str, ...]]]:
    """Target and normalized module path pairs whose displayed findings are all acknowledged."""
    fully_acknowledged: set[tuple[str, tuple[str, ...]]] = set()
    for target in _results_targets(record):
        if not any(analyzer.findings for analyzer in target.analyzers):
            continue
        target_key = identifier_key(target.target_name)
        root_name = _target_root_name(target)
        aliases = _module_path_aliases(target, root_name)
        keys_by_path: dict[tuple[str, ...], list[str]] = {}
        for analyzer in target.analyzers:
            findings_by_path: dict[tuple[str, ...], list[AnalysisFinding]] = {}
            for finding in analyzer.findings:
                path = _normalized_finding_path(target, root_name, finding, analyzer, aliases)
                findings_by_path.setdefault(path, []).append(finding)
            for path, findings in findings_by_path.items():
                groups = _finding_groups(
                    RunAnalyzerRecord(
                        key=analyzer.key,
                        name=analyzer.name,
                        status=analyzer.status,
                        findings=tuple(findings),
                    )
                )
                for _kind, declaration_role, items in groups:
                    for finding, _occurrence_count in items:
                        key = finding_acknowledgement_key(
                            target_name=target.target_name,
                            analyzer_key=analyzer.key,
                            finding=finding,
                            declaration_role=declaration_role,
                        )
                        keys_by_path.setdefault(path, []).append(key)
        for path, keys in keys_by_path.items():
            if keys and all(key in acknowledged for key in keys):
                fully_acknowledged.add((target_key, _module_path_key(path)))
    return fully_acknowledged


def _run_information_lines(record: RunRecord) -> tuple[str, ...]:
    """The compact run summary shown above the target modules."""
    started = _format_run_timestamp(record.started_at)
    finished = _format_run_timestamp(record.finished_at)
    lines = [
        f"Status: {record.effective_status}",
        f"Started: {started}",
        f"Finished: {finished}",
        f"Targets: {record.target_count}",
        f"Analyzers: {record.analyzer_count}",
        f"Findings: {record.finding_count} ({record.occurrence_count} occurrences)",
        f"Run: {finished or started}",
    ]
    if record.cancelled:
        lines.append("Cancelled: yes")
    if record.truncated:
        detail = record.truncation_note or "record detail was truncated"
        lines.append(f"Record: truncated ({detail})")
        reported = record.reported_occurrences
        if reported != record.occurrence_count:
            lines.append(f"Reported occurrences: {reported} (stored {record.occurrence_count})")
    return tuple(lines)


def _run_problem_lines(record: RunRecord) -> tuple[str, ...]:
    """Failed targets and analyzers, in the same order the run recorded them."""
    lines: list[str] = []
    for failure in record.failures:
        subject = failure.target or "(configuration)"
        if failure.analyzer:
            subject = f"{subject}/{failure.analyzer}"
        location = format_source_location(
            file=failure.path,
            line=failure.line,
            column=failure.column,
            end_line=None,
        )
        suffix = f"  {location}" if location else ""
        lines.append(f"{subject}: {failure.message}{suffix}")
    for target in _results_targets(record):
        for analyzer in target.analyzers:
            if analyzer.status != "failed":
                continue
            detail = f" - {analyzer.summary}" if analyzer.summary else ""
            lines.append(f"{target.target_name}/{analyzer.key}: failed{detail}")
    return tuple(dict.fromkeys(lines))


def _add_information_nodes(
    parent: _TreeNode[_ResultsNodeData],
    record: RunRecord,
    warnings: Sequence[str],
) -> None:
    """Add run information, run problems, and warnings above the module roots."""
    information = parent.add(Text("Run information"), data=None)
    for line in _run_information_lines(record):
        information.add_leaf(Text(sanitize_terminal_label(line)), data=None)
    information.expand()

    problems = _run_problem_lines(record)
    if problems:
        problem_node = parent.add(Text("Run problems"), data=None)
        for line in problems:
            problem_node.add_leaf(Text(sanitize_terminal_label(line)), data=None)
        problem_node.expand()

    if warnings:
        warning_node = parent.add(Text("Warnings"), data=None)
        for line in warnings:
            warning_node.add_leaf(Text(sanitize_terminal_label(line)), data=None)
        warning_node.expand()


def _populate_module_navigation(
    tree: _ResultsTree,
    record: RunRecord,
    *,
    acknowledged: frozenset[str] = frozenset(),
    warnings: Sequence[str] = (),
) -> _ModuleNavigation:
    tree.reset("", data=None)
    tree.show_root = False
    navigation = _ModuleNavigation()
    _add_information_nodes(tree.root, record, warnings)
    fully_acknowledged = _fully_acknowledged_paths(record, acknowledged)
    for target in _results_targets(record):
        if not any(analyzer.findings for analyzer in target.analyzers):
            continue
        target_key = identifier_key(target.target_name)
        module = target.module
        root_name = _target_root_name(target)
        aliases = _module_path_aliases(target, root_name)
        selection = _ModuleSelection(target, (root_name,), aliases)
        if navigation.first_selection is None:
            navigation.first_selection = selection
        # One root per analyzed target. Two targets can both contain a module
        # named "BasePicture"; the target name keeps them distinct.
        root_label = target.target_name
        finding_paths = {
            _module_path_key(_normalized_finding_path(target, root_name, finding, analyzer, aliases))
            for analyzer in target.analyzers
            for finding in analyzer.findings
        }
        navigation.finding_paths |= finding_paths
        finding_prefixes = {path[:length] for path in finding_paths for length in range(1, len(path) + 1)}
        root_key = (identifier_key(root_name),)
        root_node_key = (target_key, root_key)
        root_node = tree.root.add(
            _module_node_label(
                root_label,
                has_findings=root_key in finding_paths,
                fully_acknowledged=root_node_key in fully_acknowledged,
            ),
            data=selection,
        )
        navigation.nodes[root_node_key] = root_node
        navigation.labels[root_node_key] = root_label
        branches: dict[tuple[str, ...], _TreeNode[_ResultsNodeData]] = {root_key: root_node}

        if module is not None:
            _add_module_children(
                root_node,
                module.children,
                selection.path,
                target,
                target_key,
                branches,
                finding_paths,
                finding_prefixes,
                aliases,
                navigation,
                fully_acknowledged,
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
                target_key,
                branches,
                finding_paths,
                finding_prefixes,
                aliases,
                navigation,
                fully_acknowledged,
            )
        for analyzer in target.analyzers:
            for finding in analyzer.findings:
                path = _normalized_finding_path(target, root_name, finding, analyzer, aliases)
                for length in range(2, len(path) + 1):
                    prefix = path[:length]
                    key = _module_path_key(prefix)
                    if key not in branches:
                        parent_key = _module_path_key(prefix[:-1])
                        node_key = (target_key, key)
                        node = branches[parent_key].add(
                            _module_node_label(
                                prefix[-1],
                                has_findings=key in finding_paths,
                                fully_acknowledged=node_key in fully_acknowledged,
                            ),
                            data=_ModuleSelection(target, prefix, aliases),
                        )
                        branches[key] = node
                        navigation.nodes[node_key] = node
                        navigation.labels[node_key] = prefix[-1]
    _mark_leaf_nodes(tree.root)
    _auto_expand_single_child_chains(tree.root)
    tree.root.expand()
    return navigation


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
    acknowledgement_keys: tuple[str, ...] = ()

    def render(self, expanded_details: frozenset[int] = frozenset()) -> Text:
        lines: list[Text] = []
        for entry in self.entries:
            if isinstance(entry, _RenderedFinding):
                lines.extend(entry.lines(expanded_details))
            else:
                lines.append(entry)
        return Text("\n").join(lines) if lines else Text(self.empty_text, style="dim")


def _finding_controls(
    *,
    acknowledged: bool,
    acknowledgement_index: int,
    detail_index: int,
    expanded: bool,
    has_details: bool,
) -> Text:
    controls = Text("  ")
    acknowledge_control = Text(
        "Unacknowledge" if acknowledged else "Acknowledge",
        style="dim underline #58787e" if acknowledged else "underline #001ba3",
    )
    acknowledge_control.stylize(Style(meta={"@click": f"toggle_ack({acknowledgement_index})"}))
    controls.append_text(acknowledge_control)
    if has_details:
        controls.append_text(Text("  \u00b7  ", style="dim"))
        details_control = Text("Hide details" if expanded else "Details", style="underline #001ba3")
        details_control.stylize(Style(meta={"@click": f"toggle_details({detail_index})"}))
        controls.append_text(details_control)
    return controls


def _rendered_finding(
    finding: AnalysisFinding,
    *,
    occurrence_count: int,
    detail_index: int,
    analyzer_key: str,
    acknowledged: bool,
    acknowledgement_index: int,
) -> _RenderedFinding:
    header = Text("  ")
    if _severity_for(finding, analyzer_key) == "error":
        header.append_text(_severity_tag("error"))
    marker = "\u2713 " if acknowledged else ""
    header.append_text(
        Text(
            sanitize_terminal_label(f"{marker}{_finding_label(finding, occurrence_count=occurrence_count)}"),
            style="dim bold" if acknowledged else "bold",
        )
    )
    header_lines: list[Text] = [header]
    site = _site_label(finding)
    if site:
        header_lines.append(Text(sanitize_terminal_label(f"  {_readable_site(site)}"), style="#38545a"))
    details = _finding_details(finding)
    collapsed = (
        *header_lines,
        _finding_controls(
            acknowledged=acknowledged,
            acknowledgement_index=acknowledgement_index,
            detail_index=detail_index,
            expanded=False,
            has_details=bool(details),
        ),
    )
    if not details:
        return _RenderedFinding(detail_index, collapsed, collapsed)
    return _RenderedFinding(
        detail_index,
        collapsed,
        (
            *header_lines,
            _finding_controls(
                acknowledged=acknowledged,
                acknowledgement_index=acknowledgement_index,
                detail_index=detail_index,
                expanded=True,
                has_details=True,
            ),
            *(Text(sanitize_terminal_label(f"  {detail}")) for detail in details),
        ),
    )


def _build_report_model(
    selection: _ModuleSelection,
    *,
    show_empty_analyzers: bool,
    acknowledged: frozenset[str] = frozenset(),
) -> _ReportModel:
    target = selection.target
    path = _module_path_key(selection.path)
    entries: list[Text | _RenderedFinding] = []
    acknowledgement_keys: list[str] = []
    detail_index = 0
    show_empty = show_empty_analyzers
    for analyzer in target.analyzers:
        matching_findings: list[AnalysisFinding] = []
        for finding in analyzer.findings:
            normalized = _normalized_finding_path(target, selection.path[0], finding, analyzer, selection.aliases)
            if _module_path_key(normalized) != path:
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
            group_label = f"{_finding_group_label(kind, declaration_role)} ({sum(count for _, count in items)})"
            if severity == "error":
                group_label = f"{group_label} [error]"
            entries.append(Text(sanitize_terminal_label(group_label), style="bold #674600"))
            for finding_index, (finding, occurrence_count) in enumerate(items):
                if finding_index:
                    entries.append(Text(""))
                acknowledgement_key = finding_acknowledgement_key(
                    target_name=target.target_name,
                    analyzer_key=analyzer.key,
                    finding=finding,
                    declaration_role=declaration_role,
                )
                acknowledgement_keys.append(acknowledgement_key)
                entries.append(
                    _rendered_finding(
                        finding,
                        occurrence_count=occurrence_count,
                        detail_index=detail_index,
                        analyzer_key=analyzer.key,
                        acknowledged=acknowledgement_key in acknowledged,
                        acknowledgement_index=len(acknowledgement_keys) - 1,
                    )
                )
                detail_index += 1
    return _ReportModel(tuple(entries), _NO_FINDINGS, tuple(acknowledgement_keys))


def _module_findings_report(
    selection: _ModuleSelection,
    *,
    show_empty_analyzers: bool,
    expanded_details: frozenset[int] = frozenset(),
    acknowledged: frozenset[str] = frozenset(),
) -> Text:
    model = _build_report_model(
        selection,
        show_empty_analyzers=show_empty_analyzers,
        acknowledged=acknowledged,
    )
    return model.render(expanded_details)


class _FindingsReportImpl(_CompatStatic):
    def __init__(
        self,
        content: str = "",
        *,
        on_toggle_ack: Callable[[str, str], None],
        id: str | None = None,
        markup: bool = True,
    ) -> None:
        super().__init__(content, id=id, markup=markup)
        self._on_toggle_ack = on_toggle_ack
        self._selection: _ModuleSelection | None = None
        self._show_empty = False
        self._run_id = ""
        self._acknowledged: frozenset[str] = frozenset()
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
        run_id: str = "",
        acknowledged: frozenset[str] = frozenset(),
    ) -> None:
        self._selection = selection
        self._show_empty = show_empty_analyzers
        self._run_id = run_id
        self._acknowledged = acknowledged
        self._expanded_details = set()
        self._rebuild()

    def set_acknowledged(self, acknowledged: frozenset[str], *, run_id: str) -> None:
        self._run_id = run_id
        self._acknowledged = acknowledged
        self._rebuild()

    def _rebuild(self) -> None:
        if self._selection is None:
            return
        self._model = _build_report_model(
            self._selection,
            show_empty_analyzers=self._show_empty,
            acknowledged=self._acknowledged,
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

    def action_toggle_ack(self, index: int) -> None:
        if self._model is not None and 0 <= index < len(self._model.acknowledgement_keys):
            self._on_toggle_ack(self._run_id, self._model.acknowledgement_keys[index])


_FindingsReport = _FindingsReportImpl


class _ResultsHost(_QueryHost, Protocol):
    """The app state and seams the Results helpers act on."""

    _project_path: Path | None
    _active_request: InteractionRequest | None
    _selected_run_record: RunRecord | None
    _results_selected_run_id: str | None
    _results_unreadable_run_id: str | None
    _results_run_summaries: list[RunSummary]
    _results_run_summaries_cache: tuple[RunSummary, ...]
    _results_run_summaries_cache_key: tuple[str, int, int, int] | None
    _results_run_summaries_cache_epoch: int
    _results_tree_widget: _ResultsTree | None
    _results_tree_render_key: str | None
    _results_tree_run_id: str | None
    _results_pending_run_id: str | None
    _results_findings_widget: _FindingsReport | None
    _results_navigation: _ModuleNavigation | None
    _results_acknowledged: frozenset[str]
    _selected_results_module: _ModuleSelection | None
    _results_show_empty_analyzers_flag: bool
    _project_load_warnings: tuple[str, ...]
    _project_scan_warnings: tuple[str, ...]
    _project_scan_errors: tuple[str, ...]
    _limit_notices: tuple[str, ...]
    _unreadable_runs_pruned: bool

    def call_after_refresh(self, callback: Callable[..., object], *args: object) -> bool: ...
    def push_screen[ScreenResultT](
        self,
        screen: object,
        callback: Callable[[ScreenResultT | None], None] | None = None,
    ) -> object: ...
    def present_request(
        self, request: InteractionRequest, on_response_fn: Callable[[_InteractionResponse], None] | None = None
    ) -> None: ...
    def _write_output(self, text: str) -> None: ...
    def set_status(self, message: str, level: str = "info") -> None: ...
    def _report_error(self, title: str, message: str) -> None: ...
    def _refresh_shell_state(self) -> None: ...
    def _current_project_path(self) -> str: ...
    def _results_show_empty_analyzers(self) -> bool: ...
    def _render_results_tree(self, record: RunRecord) -> None: ...
    def _render_selected_run(self) -> None: ...
    def _refresh_results_runs_list(self, summaries: Sequence[RunSummary] | None = None) -> None: ...
    def _refresh_results_view(self) -> None: ...
    def _apply_pending_results_run_selection(self) -> None: ...
    def _toggle_results_acknowledgement(self, run_id: str, key: str) -> None: ...
    def _results_warning_lines(self) -> tuple[str, ...]: ...
    def _prune_unreadable_runs_once(self) -> None: ...
    def _invalidate_results_run_cache(self) -> None: ...


def on_tree_node_selected(self: _ResultsHost, event: _TreeBase.NodeSelected[_ResultsNodeData]) -> None:
    data = event.node.data
    if isinstance(data, _ModuleSelection):
        _select_results_module(self, data)


def on_tree_node_highlighted(self: _ResultsHost, event: _TreeBase.NodeHighlighted[_ResultsNodeData]) -> None:
    data = event.node.data
    if isinstance(data, _ModuleSelection):
        _select_results_module(self, data)


def _select_results_module(self: _ResultsHost, selection: _ModuleSelection) -> None:
    current = self._selected_results_module
    if current is not None and current.target is selection.target and current.path == selection.path:
        return
    self._selected_results_module = selection
    findings_report = self._results_findings_widget
    if findings_report is not None:
        findings_report.set_selection(
            selection,
            show_empty_analyzers=self._results_show_empty_analyzers(),
            run_id=self._results_tree_run_id or "",
            acknowledged=self._results_acknowledged,
        )


def _refresh_results_module_colors(self: _ResultsHost, acknowledged: frozenset[str]) -> None:
    """Recolor module nodes after an acknowledgement toggle."""
    navigation = self._results_navigation
    record = self._selected_run_record
    if navigation is None or record is None:
        return
    fully_acknowledged = _fully_acknowledged_paths(record, acknowledged)
    for node_key, node in navigation.nodes.items():
        _target_key, path_key = node_key
        node.label = _module_node_label(
            navigation.labels[node_key],
            has_findings=path_key in navigation.finding_paths,
            fully_acknowledged=node_key in fully_acknowledged,
        )
        node.refresh()


def _toggle_results_acknowledgement(self: _ResultsHost, run_id: str, key: str) -> None:
    """Toggle one acknowledged finding on the selected run and persist it."""
    if not run_id or run_id != getattr(self, "_results_tree_run_id", None):
        return
    acknowledged = set(self._results_acknowledged)
    if key in acknowledged:
        acknowledged.remove(key)
        message = "Acknowledgement cleared."
        level = "info"
    else:
        acknowledged.add(key)
        message = "Acknowledged finding."
        level = "success"
    updated = frozenset(acknowledged)
    self._results_acknowledged = updated
    if not save_run_acknowledgements(run_id, updated):
        message = f"{message} It could not be saved to the cache."
        level = "warning"
    findings_report = self._results_findings_widget
    if findings_report is not None:
        findings_report.set_acknowledged(updated, run_id=run_id)
    _refresh_results_module_colors(self, updated)
    self.set_status(message, level)


def _results_warning_lines(self: _ResultsHost) -> tuple[str, ...]:
    """Project and run warnings shown above the module roots."""
    lines = [
        *self._project_load_warnings,
        *self._project_scan_warnings,
        *(f"[error] {message}" for message in self._project_scan_errors),
        *self._limit_notices,
    ]
    return tuple(dict.fromkeys(lines))


def _prune_unreadable_runs_once(self: _ResultsHost) -> None:
    """Remove corrupt run records once per session and report the count."""
    if self._unreadable_runs_pruned:
        return
    self._unreadable_runs_pruned = True
    report = prune_unreadable_runs()
    _invalidate_results_run_cache(self)
    if report.unreadable:
        count = report.unreadable
        label = "record" if count == 1 else "records"
        self.set_status(f"Pruned {count} unreadable run {label}.", "info")


def _current_project_path(self: _ResultsHost) -> str:
    """The open project file, or an empty string when no project is open.

    Only the project path can identify a stored run. The user config file is
    never a run's project, so runs started before a project is opened are not
    attributed to it.
    """
    raw_path = self._project_path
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


def _runs_directory_signature() -> tuple[int, int]:
    """A cheap fingerprint of the run store for the listing cache.

    Another process can save or delete a run while this session is open. The
    directory's modification time changes for either operation, and the record
    count catches a replacement that did not move a coarse timestamp, so a
    cached listing is reused only while the store itself is unchanged.
    """
    runs_dir = runs_dir_location()
    try:
        stat = runs_dir.stat()
        count = sum(1 for _ in runs_dir.glob("*.json"))
    except OSError:
        return (0, 0)
    return (stat.st_mtime_ns, count)


def _results_run_summaries(self: _ResultsHost) -> tuple[RunSummary, ...]:
    """Stored runs that belong to the open project file.

    The store applies the project scope while reading sidecars, so another
    project's records are skipped without parsing their finding sets. The
    result is filtered once more by the view's own path key so a caller that
    lists without the scope still cannot show another project's run.

    A run stored before the project path was recorded cannot be attributed to a
    project, so it is not listed. Its record stays on disk until it ages out.

    The listing is cached per project and invalidated when this session saves,
    deletes, or prunes a run. It is also keyed by a fingerprint of the run
    directory, so a run another process saves or deletes becomes visible
    without switching views or restarting.
    """
    project_path = self._current_project_path()
    if not project_path:
        return ()
    cache_key = (
        project_path,
        getattr(self, "_results_run_summaries_cache_epoch", 0),
        *_runs_directory_signature(),
    )
    if getattr(self, "_results_run_summaries_cache_key", None) == cache_key:
        return cast(tuple[RunSummary, ...], getattr(self, "_results_run_summaries_cache", ()))
    project_key = _project_path_key(str(project_path))
    summaries = tuple(
        summary
        for summary in list_runs(project_path=str(project_path))
        if _project_path_key(summary.project_path) == project_key
    )
    self._results_run_summaries_cache_key = cache_key
    self._results_run_summaries_cache = summaries
    return summaries


def _invalidate_results_run_cache(self: _ResultsHost) -> None:
    self._results_run_summaries_cache_epoch = getattr(self, "_results_run_summaries_cache_epoch", 0) + 1
    self._results_run_summaries_cache_key = None


def _set_results_empty_text(self: _ResultsHost, selector: str, text: str) -> None:
    """Show or hide one in-view empty state inside an existing Results host."""
    try:
        host = _query_required(self, selector, _VerticalBase)
    except (AttributeError, NoMatches, WrongType):
        return
    for child in host.children:
        if isinstance(child, _CompatStatic) and child.has_class(_RESULTS_EMPTY_CLASS):
            child.update(text)
            child.display = bool(text)
            return
    if text:
        host.mount(_CompatStatic(text, classes=_RESULTS_EMPTY_CLASS))


def _set_results_pane_empty_states(
    self: _ResultsHost,
    *,
    runs_text: str,
    tree_text: str,
    findings_text: str,
    hide_panes: bool,
) -> None:
    """Render the run-list, module-tree, and findings empty states together."""
    _set_results_empty_text(self, "#results-runs-col", runs_text)
    _set_results_empty_text(self, "#results-tree-host", tree_text)
    _set_results_empty_text(self, "#results-findings-host", findings_text)
    if not hide_panes:
        return
    tree = self._results_tree_widget
    if tree is not None:
        tree.display = False
    findings_report = getattr(self, "_results_findings_widget", None)
    if findings_report is not None:
        findings_report.display = False


def _show_results_no_runs(self: _ResultsHost) -> None:
    """Explain an empty run history inside the Results panes."""
    _set_results_pane_empty_states(
        self,
        runs_text=_RESULTS_NO_RUNS,
        tree_text=_RESULTS_SELECT_RUN,
        findings_text=_RESULTS_SELECT_MODULE,
        hide_panes=True,
    )


def _show_results_no_project_state(self: _ResultsHost) -> None:
    """Replace any stale run empty state with the no-project guidance."""
    _set_results_pane_empty_states(
        self,
        runs_text="",
        tree_text=_RESULTS_NO_PROJECT,
        findings_text=_RESULTS_NO_PROJECT,
        hide_panes=True,
    )


def _mount_results_empty_states(self: _ResultsHost) -> None:
    """Mount the no-project placeholder panes once the DOM is ready.

    The shell composes the Results hosts but mounts the tree and findings
    widgets only when a run is opened, so a fresh session needs its own text
    in those panes. Mounting here keeps the app compose file free of Results
    state while still giving the panes something to show before a project is
    opened.
    """
    _set_results_pane_empty_states(
        self,
        runs_text="",
        tree_text=_RESULTS_NO_PROJECT,
        findings_text=_RESULTS_NO_PROJECT,
        hide_panes=False,
    )


def _apply_results_list_index(list_view: _ListViewBase, index: int) -> None:
    """Sync the ListView index once the rebuilt items are mounted.

    ``ListView.append`` mounts items asynchronously, so assigning ``index``
    during the rebuild can target a still-empty list. This runs after a refresh
    (when the items are present) so arrow-key navigation starts from the
    highlighted run; the ``-highlight`` class is applied at creation in
    ``_refresh_results_runs_list`` and is not affected by this.
    """
    if 0 <= index < len(list_view.children):
        list_view.index = index


def _refresh_results_runs_list(
    self: _ResultsHost,
    summaries: Sequence[RunSummary] | None = None,
) -> None:
    try:
        list_view = _query_required(self, "#results-runs-list", _ListViewBase)
    except (NoMatches, WrongType):
        return

    if summaries is None:
        summaries = _results_run_summaries(self)
    summaries = tuple(summaries)
    self._results_run_summaries = list(summaries)
    if summaries:
        _set_results_empty_text(self, "#results-runs-col", "")
    else:
        empty_text = _RESULTS_NO_RUNS if self._current_project_path() else _RESULTS_NO_PROJECT
        _set_results_empty_text(self, "#results-runs-col", empty_text)
    record = self._selected_run_record
    selected_id = None if record is None else record.run_id
    highlight_index = None
    if selected_id is not None:
        for index, summary in enumerate(summaries):
            if summary.run_id == selected_id:
                highlight_index = index
                break
    if highlight_index is None and summaries:
        highlight_index = 0
    if highlight_index is not None:
        # The highlighted row is the run an action such as Delete targets, even
        # when the record behind it cannot be opened. A corrupt record listed
        # from its sidecar must still be removable.
        self._results_selected_run_id = summaries[highlight_index].run_id

    # Keep the already-mounted items when the content is unchanged so the
    # selected run stays highlighted; only rebuild when the labels differ.
    existing_labels = [
        str(getattr(next(iter(child.children), _CompatStatic("")), "renderable", "")) for child in list_view.children
    ]
    new_labels = [_run_summary_label(summary) for summary in summaries]
    if existing_labels != new_labels:
        # ``ListView.append`` mounts items asynchronously, so ``index`` alone
        # cannot highlight the freshly appended run reliably. Applying the
        # ``-highlight`` class at creation keeps the selected run visible even
        # when the index assignment runs before the items are mounted.
        list_view.clear()
        for index, summary in enumerate(summaries):
            item = _ListItemBase(_CompatStatic(sanitize_terminal_label(_run_summary_label(summary))))
            if index == highlight_index:
                item.set_class(True, "-highlight")
            list_view.append(item)
        if highlight_index is not None:
            list_view.call_after_refresh(_apply_results_list_index, list_view, highlight_index)
    elif highlight_index is not None:
        list_view.index = highlight_index


def _summary_shell_record(summary: RunSummary) -> RunRecord:
    """An identity-only record for a listed run whose record cannot be opened.

    The Results view cannot render a corrupt record, but the run still appears
    in the list and must be selectable for deletion. This shell carries only
    the fields the selection and delete flows read; it is never rendered as a
    result tree.
    """
    return RunRecord(
        run_id=summary.run_id,
        started_at=summary.started_at,
        finished_at=summary.finished_at,
        project_tag=summary.project_tag,
        project_path=summary.project_path,
        sequence=summary.sequence,
        cancelled=summary.cancelled,
        truncated=summary.truncated,
        status=summary.status,
        reported_occurrence_count=summary.reported_occurrence_count,
    )


def _render_selected_run(self: _ResultsHost) -> None:
    record = self._selected_run_record
    if record is None:
        _set_results_pane_empty_states(
            self,
            runs_text="",
            tree_text=_RESULTS_SELECT_RUN,
            findings_text=_RESULTS_SELECT_MODULE,
            hide_panes=True,
        )
        return
    if record.run_id == getattr(self, "_results_unreadable_run_id", None):
        self._report_error("Could not load run", "That run could not be loaded.")
        return
    self._render_results_tree(record)


def _render_results_tree(self: _ResultsHost, record: RunRecord) -> None:
    self._selected_run_record = record
    self._results_selected_run_id = record.run_id
    self._results_unreadable_run_id = None
    tree = self._results_tree_widget
    if tree is None:
        tree = _new_results_tree()
        tree_host = _query_required(self, "#results-tree-host", _VerticalBase)
        tree_host.mount(tree)
        self._results_tree_widget = tree
        self._results_tree_render_key = None
        self._results_tree_run_id = None
    findings_report = self._results_findings_widget
    if findings_report is None:
        findings_report = _FindingsReport(
            "",
            id="results-findings-report",
            markup=False,
            on_toggle_ack=self._toggle_results_acknowledgement,
        )
        _query_required(self, "#results-findings-host", _VerticalBase).mount(findings_report)
        self._results_findings_widget = findings_report
    # A selected run replaces the placeholder text in both detail panes.
    _set_results_empty_text(self, "#results-tree-host", "")
    _set_results_empty_text(self, "#results-findings-host", "")
    tree.display = True
    findings_report.display = True
    warnings = self._results_warning_lines()
    # The render key is the per-run cache: a refresh that keeps the same run
    # and warnings reuses the mounted nodes instead of rebuilding the tree and
    # rediscovering the first selection.
    render_key = f"{record.run_id}:{hash(warnings)}"
    if getattr(self, "_results_tree_render_key", None) != render_key:
        acknowledged = load_run_acknowledgements(record.run_id)
        navigation = _populate_module_navigation(
            tree,
            record,
            acknowledged=acknowledged,
            warnings=warnings,
        )
        self._results_navigation = navigation
        self._results_tree_render_key = render_key
        self._results_tree_run_id = record.run_id
        self._results_acknowledged = acknowledged
        self._selected_results_module = None
        if navigation.first_selection is not None:
            _select_results_module(self, navigation.first_selection)
        else:
            findings_report.update(_NO_FINDINGS_IN_RUN)
    elif self._selected_results_module is not None:
        findings_report.set_selection(
            self._selected_results_module,
            show_empty_analyzers=self._results_show_empty_analyzers(),
            run_id=record.run_id,
            acknowledged=self._results_acknowledged,
        )
    self._refresh_shell_state()


def _request_results_run_selection(self: _ResultsHost, run_id: str) -> None:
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


def _render_loaded_results_record(self: _ResultsHost, record: RunRecord) -> None:
    """Render a loaded run, painting a loading line first when it is large."""
    self._selected_run_record = record
    if record.occurrence_count >= _RESULTS_LOADING_FINDING_THRESHOLD:
        # A large tree takes long enough to build that the old run or the
        # placeholder would stay on screen without explanation. Paint a
        # loading line, then render on the next refresh.
        _set_results_pane_empty_states(
            self,
            runs_text="",
            tree_text=_RESULTS_LOADING,
            findings_text=_RESULTS_LOADING,
            hide_panes=True,
        )
        self.call_after_refresh(self._render_selected_run)
        return
    self._render_selected_run()


def _apply_pending_results_run_selection(self: _ResultsHost) -> None:
    run_id = self._results_pending_run_id
    self._results_pending_run_id = None
    if run_id is None or run_id == getattr(self, "_results_tree_run_id", None):
        return
    self._results_selected_run_id = run_id
    record = load_run(run_id)
    if record is None:
        self._report_error("Could not load run", "That run could not be loaded.")
        return
    _render_loaded_results_record(self, record)
    self._refresh_results_runs_list()


def _results_show_empty_analyzers(self: _ResultsHost) -> bool:
    return self._results_show_empty_analyzers_flag


def _toggle_results_show_empty_analyzers(self: _ResultsHost) -> None:
    self._results_show_empty_analyzers_flag = not self._results_show_empty_analyzers()
    self.set_status(
        "Now showing analyzers with no findings."
        if self._results_show_empty_analyzers()
        else "Hiding analyzers with no findings.",
        "info",
    )
    self._render_selected_run()


def _expand_all_results(self: _ResultsHost) -> None:
    tree = self._results_tree_widget
    if tree is None:
        self.set_status("No analysis results are available yet.", "warning")
        return
    for node in _walk_tree_nodes(tree.root, include_root=True):
        node.expand()
    self.set_status("Expanded all results.", "info")


def _collapse_all_results(self: _ResultsHost) -> None:
    tree = self._results_tree_widget
    if tree is None:
        self.set_status("No analysis results are available yet.", "warning")
        return
    for node in _walk_tree_nodes(tree.root, include_root=True):
        node.collapse()
    tree.root.expand()
    self.set_status("Collapsed all results.", "info")


def _walk_tree_nodes(
    node: _TreeNode[_ResultsNodeData], *, include_root: bool = False
) -> list[_TreeNode[_ResultsNodeData]]:
    nodes: list[_TreeNode[_ResultsNodeData]] = [node] if include_root else []
    for child in node.children:
        nodes.append(child)
        nodes.extend(_walk_tree_nodes(child))
    return nodes


def _refresh_results_view(self: _ResultsHost) -> None:
    self._prune_unreadable_runs_once()
    self._refresh_results_runs_list()
    summaries = self._results_run_summaries
    if not summaries:
        self._selected_run_record = None
        self._selected_results_module = None
        self._results_selected_run_id = None
        self._results_unreadable_run_id = None
        self._results_tree_run_id = None
        self._results_tree_render_key = None
        self._results_acknowledged = frozenset()
        self._results_navigation = None
        _show_results_no_runs(self)
        return
    selected_record = self._selected_run_record
    current_id = None if selected_record is None else selected_record.run_id
    if current_id is None or not any(summary.run_id == current_id for summary in summaries):
        summary = summaries[0]
        self._results_selected_run_id = summary.run_id
        record = load_run(summary.run_id)
        if record is None:
            # Keep the listed run selected so it can still be deleted, and
            # record that its tree must not be rendered.
            self._results_unreadable_run_id = summary.run_id
            self._selected_run_record = _summary_shell_record(summary)
            self._report_error("Could not load run", "That run could not be loaded.")
            return
        _render_loaded_results_record(self, record)
        return
    self._render_selected_run()


def _apply_deleted_run(self: _ResultsHost, run_id: str) -> None:
    """Remove one run from the view and select the next one that remains.

    The summaries are already in memory, so the run list is rebuilt from them
    instead of rescanning the store. The next run in display order is chosen
    when the deleted run was not the last one, otherwise the new last run.
    """
    _invalidate_results_run_cache(self)
    summaries = list(self._results_run_summaries)
    deleted_index = next((index for index, summary in enumerate(summaries) if summary.run_id == run_id), len(summaries))
    remaining = [summary for summary in summaries if summary.run_id != run_id]
    self._results_run_summaries = remaining
    self._selected_results_module = None
    self._results_tree_run_id = None
    self._results_tree_render_key = None
    self._results_acknowledged = frozenset()
    self._results_navigation = None
    self._results_unreadable_run_id = None
    if not remaining:
        self._selected_run_record = None
        self._results_selected_run_id = None
        self._refresh_results_runs_list(summaries=remaining)
        _show_results_no_runs(self)
        self._refresh_shell_state()
        return
    next_summary = remaining[min(deleted_index, len(remaining) - 1)]
    record = load_run(next_summary.run_id)
    if record is None:
        self._selected_run_record = None
        self._refresh_results_runs_list(summaries=remaining)
        self._report_error("Could not load run", "That run could not be loaded.")
        _set_results_pane_empty_states(
            self,
            runs_text="",
            tree_text=_RESULTS_SELECT_RUN,
            findings_text=_RESULTS_SELECT_MODULE,
            hide_panes=True,
        )
        self._refresh_shell_state()
        return
    self._selected_run_record = record
    self._refresh_results_runs_list(summaries=remaining)
    _render_loaded_results_record(self, record)
    self._refresh_shell_state()


def _delete_selected_run(self: _ResultsHost) -> None:
    record = self._selected_run_record
    # A corrupt record that its sidecar still lists cannot be opened, but the
    # user must be able to remove it. The highlighted run id is tracked
    # independently of whether the record loaded, so it wins over a record that
    # belongs to a different row.
    selected_id = getattr(self, "_results_selected_run_id", None)
    run_id = selected_id or (record.run_id if record is not None else None)
    if not run_id:
        self.set_status("No run is selected.", "warning")
        return
    if self._active_request is not None:
        return

    run_label = _format_run_timestamp(record.finished_at) if record is not None else run_id

    def _do_delete(confirmed: bool | None) -> None:
        if not confirmed:
            self.set_status("Delete canceled.", "info")
            return
        if not delete_run(run_id):
            self.set_status("That run could not be deleted.", "warning")
            return
        self.set_status(f"Deleted run {run_label}.", "success")
        _apply_deleted_run(self, run_id)

    # A modal screen keeps the Results view mounted behind the prompt; the
    # interaction pane used to replace the whole workspace with the question.
    self.push_screen(
        _ConfirmScreen(
            title="Delete run",
            message=f"Delete the stored run from {run_label}? This cannot be undone.",
            note="The run and its results will be removed from the run history.",
        ),
        _do_delete,
    )


class _TextualResultsMixin:
    """Provides the Results view: run selection and the results tree."""

    on_ready = _mount_results_empty_states
    _show_results_no_project_state = _show_results_no_project_state
    on_tree_node_selected = on_tree_node_selected
    on_tree_node_highlighted = on_tree_node_highlighted
    _current_project_path = _current_project_path
    _refresh_results_runs_list = _refresh_results_runs_list
    _render_results_tree = _render_results_tree
    _render_selected_run = _render_selected_run
    _toggle_results_acknowledgement = _toggle_results_acknowledgement
    _request_results_run_selection = _request_results_run_selection
    _apply_pending_results_run_selection = _apply_pending_results_run_selection
    _expand_all_results = _expand_all_results
    _collapse_all_results = _collapse_all_results
    _results_show_empty_analyzers = _results_show_empty_analyzers
    _toggle_results_show_empty_analyzers = _toggle_results_show_empty_analyzers
    _delete_selected_run = _delete_selected_run
    _refresh_results_view = _refresh_results_view
    _results_warning_lines = _results_warning_lines
    _prune_unreadable_runs_once = _prune_unreadable_runs_once
    _invalidate_results_run_cache = _invalidate_results_run_cache


__all__ = ["_TextualResultsMixin", "_module_findings_report"]

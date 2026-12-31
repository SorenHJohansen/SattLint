# pyright: reportPrivateUsage=false
# The UI modules share the private query helper and the _QueryHost protocol by
# design.

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import CancelledError as _FutureCancelledError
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
    effective_finding_severity,
    finding_data_key,
    format_source_location,
    kind_human_label,
)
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
from ..runs.paths import project_path_key as _project_path_key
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


_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _ModuleSelection:
    target: RunTargetRecord
    path: tuple[str, ...]
    aliases: dict[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class _ReportIdentity:
    """What the findings pane renders for, so an unchanged render is skipped.

    The acknowledgement revision is bumped only when the acknowledged set
    really changes, so the pane never hashes the whole set on a plain re-render.
    """

    run_id: str
    target_key: str
    path: tuple[str, ...]
    show_empty: bool
    acknowledgement_revision: int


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
_RESULTS_LOADING_MODULES = "Loading modules..."
_RESULTS_EMPTY_CLASS = "results-empty-state"
#: Nodes mounted per UI turn while a large run's tree is built.
_RESULTS_MOUNT_BATCH_NODES = 200
#: Time budget for one mount batch, so a few expensive labels cannot hold a turn.
_RESULTS_MOUNT_BATCH_SECONDS = 0.008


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


@dataclass(frozen=True, slots=True)
class _AnalyzerFindings:
    """One analyzer's findings for one module path, in the recorded order."""

    analyzer_key: str
    findings: tuple[AnalysisFinding, ...]


#: The navigation node key and the module index key: the analyzed target's
#: identity plus a normalized module path. Two targets can contain the same
#: module path, so the target key keeps their findings apart.
_ModuleNodeKey = tuple[str, tuple[str, ...]]

#: Target and module path pair to the findings under it, grouped by analyzer in
#: the target's analyzer order. The values reference the run's finding objects,
#: so the index adds no finding text of its own.
_ModuleIndex = dict[_ModuleNodeKey, tuple[_AnalyzerFindings, ...]]


def _new_module_index() -> _ModuleIndex:
    return {}


def _module_node_key(target_key: str, path: tuple[str, ...]) -> _ModuleNodeKey:
    """The key the navigation nodes and the module index share for one module.

    ``target_key`` is the analyzed target's identity, the same value the tree
    nodes use, so two targets with one module path never share an entry.
    """
    return target_key, _module_path_key(path)


@dataclass(slots=True)
class _ModuleNavigation:
    """The module tree nodes and the state needed to recolor them.

    Nodes and labels are keyed by the analyzed target and module path, so two
    targets that both contain a module named ``BasePicture`` keep separate
    entries. ``finding_paths`` stays path-only because it only marks whether a
    node that already belongs to a target has a finding under it. ``index``
    uses the same target and path key for each module's findings and is dropped
    with the navigation state when the run changes.
    """

    first_selection: _ModuleSelection | None = None
    nodes: dict[_ModuleNodeKey, _TreeNode[_ResultsNodeData]] = field(default_factory=_new_navigation_nodes)
    labels: dict[_ModuleNodeKey, str] = field(default_factory=_new_navigation_labels)
    finding_paths: set[tuple[str, ...]] = field(default_factory=_new_finding_paths)
    index: _ModuleIndex = field(default_factory=_new_module_index)


@dataclass(slots=True)
class _PreparedNode:
    """One tree node prepared off the UI thread.

    Only plain data lives here: a Rich ``Text`` label (not a Textual widget),
    the module selection the node opens, and its prepared children. The mount
    step turns these into Textual nodes on the UI thread.
    """

    label: Text
    plain_label: str
    data: _ModuleSelection | None
    children: list[_PreparedNode]
    node_key: _ModuleNodeKey | None = None
    expanded: bool = False


@dataclass(frozen=True, slots=True)
class _PreparedNavigation:
    """The plain navigation data a worker computes for one run."""

    warnings: tuple[str, ...]
    acknowledged: frozenset[str]
    show_empty: bool
    first_selection: _ModuleSelection | None
    first_model: _ReportModel | None
    finding_paths: set[tuple[str, ...]]
    index: _ModuleIndex
    top_level: tuple[_PreparedNode, ...]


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
    variable = data.get("variable_name")
    if finding.kind in {"field_read_only", "field_never_read"}:
        field = data.get("field_path")
        if variable and field:
            return f"{variable}.{field}"
        return message
    if variable:
        context = data.get("relation", data.get("context"))
        if context:
            return f"{variable}: {context}"
        return str(variable)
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


def _add_prepared_node(
    parent: _PreparedNode,
    *,
    label: Text,
    plain_label: str,
    data: _ModuleSelection | None,
    node_key: _ModuleNodeKey | None = None,
    expanded: bool = False,
) -> _PreparedNode:
    node = _PreparedNode(
        label=label,
        plain_label=plain_label,
        data=data,
        children=[],
        node_key=node_key,
        expanded=expanded,
    )
    parent.children.append(node)
    return node


def _add_prepared_module_children(
    parent: _PreparedNode,
    children: tuple[RunModuleRecord, ...],
    path: tuple[str, ...],
    target: RunTargetRecord,
    target_key: str,
    branches: dict[tuple[str, ...], _PreparedNode],
    finding_paths: set[tuple[str, ...]],
    finding_prefixes: set[tuple[str, ...]],
    aliases: dict[str, tuple[str, ...]],
    fully_acknowledged: set[_ModuleNodeKey],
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
        node_key = _module_node_key(target_key, child_path)
        child_node = _add_prepared_node(
            parent,
            label=_module_node_label(
                label,
                has_findings=child_key in finding_paths,
                fully_acknowledged=node_key in fully_acknowledged,
            ),
            plain_label=label,
            data=_ModuleSelection(target, child_path, aliases),
            node_key=node_key,
        )
        for merged_path in merged_paths:
            branches[_module_path_key(merged_path)] = child_node
        _add_prepared_module_children(
            child_node,
            retained_children,
            child_path,
            target,
            target_key,
            branches,
            finding_paths,
            finding_prefixes,
            aliases,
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


def _prepare_information_nodes(
    record: RunRecord,
    warnings: Sequence[str],
) -> tuple[_PreparedNode, ...]:
    """Prepare the run information, run problems, and warnings nodes."""
    information = _PreparedNode(
        label=Text("Run information"),
        plain_label="Run information",
        data=None,
        children=[],
        expanded=True,
    )
    for line in _run_information_lines(record):
        information.children.append(
            _PreparedNode(
                label=Text(sanitize_terminal_label(line)),
                plain_label=line,
                data=None,
                children=[],
            )
        )

    top_level: list[_PreparedNode] = [information]
    problems = _run_problem_lines(record)
    if problems:
        problem_node = _PreparedNode(
            label=Text("Run problems"),
            plain_label="Run problems",
            data=None,
            children=[],
            expanded=True,
        )
        for line in problems:
            problem_node.children.append(
                _PreparedNode(
                    label=Text(sanitize_terminal_label(line)),
                    plain_label=line,
                    data=None,
                    children=[],
                )
            )
        top_level.append(problem_node)

    if warnings:
        warning_node = _PreparedNode(
            label=Text("Warnings"),
            plain_label="Warnings",
            data=None,
            children=[],
            expanded=True,
        )
        for line in warnings:
            warning_node.children.append(
                _PreparedNode(
                    label=Text(sanitize_terminal_label(line)),
                    plain_label=line,
                    data=None,
                    children=[],
                )
            )
        top_level.append(warning_node)
    return tuple(top_level)


def _prepare_module_navigation(
    record: RunRecord,
    *,
    acknowledged: frozenset[str] = frozenset(),
    warnings: Sequence[str] = (),
    show_empty: bool = False,
) -> _PreparedNavigation:
    """Prepare the tree nodes and findings model without touching Textual.

    The worker thread calls this with a parsed record. Everything it returns is
    plain data: Rich labels, module selections, the module index, and the first
    selection's findings model. The mount step builds the widgets on the UI
    thread.
    """
    top_level: list[_PreparedNode] = list(_prepare_information_nodes(record, warnings))
    fully_acknowledged = _fully_acknowledged_paths(record, acknowledged)
    index_findings: dict[_ModuleNodeKey, dict[str, list[AnalysisFinding]]] = {}
    finding_paths_all: set[tuple[str, ...]] = set()
    first_selection: _ModuleSelection | None = None
    for target in _results_targets(record):
        if not any(analyzer.findings for analyzer in target.analyzers):
            continue
        target_key = identifier_key(target.target_name)
        module = target.module
        root_name = _target_root_name(target)
        aliases = _module_path_aliases(target, root_name)
        selection = _ModuleSelection(target, (root_name,), aliases)
        if first_selection is None:
            first_selection = selection
        # One root per analyzed target. Two targets can both contain a module
        # named "BasePicture"; the target name keeps them distinct.
        root_label = target.target_name
        finding_paths = {
            _module_path_key(_normalized_finding_path(target, root_name, finding, analyzer, aliases))
            for analyzer in target.analyzers
            for finding in analyzer.findings
        }
        finding_paths_all |= finding_paths
        finding_prefixes = {path[:length] for path in finding_paths for length in range(1, len(path) + 1)}
        root_key = (identifier_key(root_name),)
        root_node_key = _module_node_key(target_key, (root_name,))
        root_node = _PreparedNode(
            label=_module_node_label(
                root_label,
                has_findings=root_key in finding_paths,
                fully_acknowledged=root_node_key in fully_acknowledged,
            ),
            plain_label=root_label,
            data=selection,
            children=[],
            node_key=root_node_key,
        )
        top_level.append(root_node)
        branches: dict[tuple[str, ...], _PreparedNode] = {root_key: root_node}

        if module is not None:
            _add_prepared_module_children(
                root_node,
                module.children,
                selection.path,
                target,
                target_key,
                branches,
                finding_paths,
                finding_prefixes,
                aliases,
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

            _add_prepared_module_children(
                root_node,
                _fallback_module_children(selection.path, path_children),
                selection.path,
                target,
                target_key,
                branches,
                finding_paths,
                finding_prefixes,
                aliases,
                fully_acknowledged,
            )
        for analyzer in target.analyzers:
            for finding in analyzer.findings:
                path = _normalized_finding_path(target, root_name, finding, analyzer, aliases)
                # The path is already normalized for the tree labels and the
                # finding nodes, so the index is filled from this same walk
                # instead of a second scan over the target. The target key keeps
                # two targets with the same module path apart.
                index_findings.setdefault(_module_node_key(target_key, path), {}).setdefault(analyzer.key, []).append(
                    finding
                )
                for length in range(2, len(path) + 1):
                    prefix = path[:length]
                    key = _module_path_key(prefix)
                    if key not in branches:
                        parent_key = _module_path_key(prefix[:-1])
                        node_key = _module_node_key(target_key, prefix)
                        node = _add_prepared_node(
                            branches[parent_key],
                            label=_module_node_label(
                                prefix[-1],
                                has_findings=key in finding_paths,
                                fully_acknowledged=node_key in fully_acknowledged,
                            ),
                            plain_label=prefix[-1],
                            data=_ModuleSelection(target, prefix, aliases),
                            node_key=node_key,
                        )
                        branches[key] = node
    # Dict insertion follows the analyzer order of each target, so the grouped
    # entries stay in analyzer order without a second sort.
    index = {
        node_key: tuple(_AnalyzerFindings(analyzer_key, tuple(findings)) for analyzer_key, findings in grouped.items())
        for node_key, grouped in index_findings.items()
    }
    first_model = (
        None
        if first_selection is None
        else _build_report_model(
            first_selection,
            show_empty_analyzers=show_empty,
            acknowledged=acknowledged,
            index=index,
        )
    )
    return _PreparedNavigation(
        warnings=tuple(warnings),
        acknowledged=acknowledged,
        show_empty=show_empty,
        first_selection=first_selection,
        first_model=first_model,
        finding_paths=finding_paths_all,
        index=index,
        top_level=tuple(top_level),
    )


def _flatten_prepared_nodes(nodes: Sequence[_PreparedNode]) -> list[tuple[int, _PreparedNode]]:
    """Pre-order the prepared nodes with their parent index into the same list."""
    items: list[tuple[int, _PreparedNode]] = []

    def _walk(node: _PreparedNode, parent_index: int) -> None:
        index = len(items)
        items.append((parent_index, node))
        for child in node.children:
            _walk(child, index)

    for node in nodes:
        _walk(node, -1)
    return items


def _mount_prepared_node(
    parent: _TreeNode[_ResultsNodeData],
    prepared_node: _PreparedNode,
    navigation: _ModuleNavigation,
) -> _TreeNode[_ResultsNodeData]:
    node = parent.add(prepared_node.label, data=prepared_node.data)
    if prepared_node.expanded:
        node.expand()
    if prepared_node.node_key is not None:
        navigation.nodes[prepared_node.node_key] = node
        navigation.labels[prepared_node.node_key] = prepared_node.plain_label
    return node


def _finalize_results_tree(tree: _ResultsTree) -> None:
    _mark_leaf_nodes(tree.root)
    _auto_expand_single_child_chains(tree.root)
    tree.root.expand()


def _mount_prepared_navigation(tree: _ResultsTree, prepared: _PreparedNavigation) -> _ModuleNavigation:
    """Build the Textual tree from prepared data on the UI thread."""
    tree.reset("", data=None)
    tree.show_root = False
    navigation = _ModuleNavigation(
        first_selection=prepared.first_selection,
        finding_paths=set(prepared.finding_paths),
        index=prepared.index,
    )
    mounted: list[_TreeNode[_ResultsNodeData]] = []
    for parent_index, prepared_node in _flatten_prepared_nodes(prepared.top_level):
        parent = tree.root if parent_index < 0 else mounted[parent_index]
        mounted.append(_mount_prepared_node(parent, prepared_node, navigation))
    _finalize_results_tree(tree)
    return navigation


def _populate_module_navigation(  # pyright: ignore[reportUnusedFunction]
    tree: _ResultsTree,
    record: RunRecord,
    *,
    acknowledged: frozenset[str] = frozenset(),
    warnings: Sequence[str] = (),
) -> _ModuleNavigation:
    prepared = _prepare_module_navigation(record, acknowledged=acknowledged, warnings=warnings)
    return _mount_prepared_navigation(tree, prepared)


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
    index: _ModuleIndex | None = None,
) -> _ReportModel:
    target = selection.target
    path = _module_path_key(selection.path)
    entries: list[Text | _RenderedFinding] = []
    acknowledgement_keys: list[str] = []
    detail_index = 0
    show_empty = show_empty_analyzers
    # With an index the findings are looked up per analyzer instead of walking
    # every finding in the target. Without one the scan below stays as the
    # fallback for direct callers and older navigation state. The target key
    # keeps the lookup to the selected target's own findings.
    indexed_by_analyzer: dict[str, tuple[AnalysisFinding, ...]] | None = None
    if index is not None:
        node_key = _module_node_key(identifier_key(target.target_name), selection.path)
        indexed_by_analyzer = {entry.analyzer_key: entry.findings for entry in index.get(node_key, ())}
    for analyzer in target.analyzers:
        matching: tuple[AnalysisFinding, ...]
        if indexed_by_analyzer is None:
            matching = tuple(
                finding
                for finding in analyzer.findings
                if _module_path_key(
                    _normalized_finding_path(target, selection.path[0], finding, analyzer, selection.aliases)
                )
                == path
            )
        else:
            matching = indexed_by_analyzer.get(analyzer.key, ())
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
    index: _ModuleIndex | None = None,
) -> Text:
    model = _build_report_model(
        selection,
        show_empty_analyzers=show_empty_analyzers,
        acknowledged=acknowledged,
        index=index,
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
        self._index: _ModuleIndex | None = None
        self._identity: _ReportIdentity | None = None
        self._acknowledgement_revision = 0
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
        index: _ModuleIndex | None = None,
        prepared_model: _ReportModel | None = None,
    ) -> None:
        self._selection = selection
        self._show_empty = show_empty_analyzers
        self._run_id = run_id
        self._index = index
        self._update_acknowledged(acknowledged)
        identity = self._current_identity(selection)
        if identity == self._identity:
            return
        self._identity = identity
        # A new model renumbers the detail toggles, so their old indices are
        # stale. The skip above keeps them when nothing about the render changed.
        self._expanded_details = set()
        if prepared_model is None:
            self._rebuild()
            return
        # The worker built this model off the UI thread; applying it only paints.
        self._model = prepared_model
        self._build_count += 1
        self._refresh_report()

    def set_acknowledged(self, acknowledged: frozenset[str], *, run_id: str) -> None:
        self._run_id = run_id
        if not self._update_acknowledged(acknowledged):
            return
        selection = self._selection
        if selection is None:
            return
        self._identity = self._current_identity(selection)
        self._rebuild()

    def _update_acknowledged(self, acknowledged: frozenset[str]) -> bool:
        """Record the acknowledged set, bumping the revision only on a change.

        The same object is the common case on a re-render, so the identity
        check keeps an unchanged render from comparing the whole set.
        """
        if acknowledged is self._acknowledged:
            return False
        if acknowledged == self._acknowledged:
            self._acknowledged = acknowledged
            return False
        self._acknowledged = acknowledged
        self._acknowledgement_revision += 1
        return True

    def _current_identity(self, selection: _ModuleSelection) -> _ReportIdentity:
        return _ReportIdentity(
            run_id=self._run_id,
            target_key=identifier_key(selection.target.target_name),
            path=selection.path,
            show_empty=self._show_empty,
            acknowledgement_revision=self._acknowledgement_revision,
        )

    def _rebuild(self) -> None:
        if self._selection is None:
            return
        self._model = _build_report_model(
            self._selection,
            show_empty_analyzers=self._show_empty,
            acknowledged=self._acknowledged,
            index=self._index,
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
    _results_load_state: _ResultsLoadState

    def call_after_refresh(self, callback: Callable[..., object], *args: object) -> bool: ...
    def call_later(self, callback: Callable[..., object], *args: object, delay: float = 0) -> object: ...
    def call_from_thread[ReturnT](
        self, callback: Callable[..., ReturnT], *args: object, **kwargs: object
    ) -> ReturnT: ...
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


_RESULTS_LOAD_ERROR = "That run could not be loaded."


@dataclass(frozen=True, slots=True)
class _CachedResultsRun:
    """The one prepared run kept in memory, so a re-selection never re-parses."""

    record: RunRecord
    prepared: _PreparedNavigation


@dataclass(slots=True)
class _ResultsLoadState:
    """The load generation, the in-flight selection, and the one-entry cache."""

    generation: int = 0
    project_key: str = ""
    pending_run_id: str | None = None
    #: A delete-next run whose failed load must clear the selection instead of
    #: keeping the unreadable run selected. A concurrent refresh for the same
    #: run must honor this too.
    suppress_unreadable_run_id: str | None = None
    cache: _CachedResultsRun | None = None
    builder: _ResultsTreeBuilder | None = None


@dataclass(frozen=True, slots=True)
class _ResultsLoadRequest:
    generation: int
    run_id: str
    project_key: str
    warnings: tuple[str, ...]
    show_empty: bool
    #: A delete-next load clears the selection on failure instead of keeping
    #: the unreadable run selected for deletion.
    keep_unreadable_on_failure: bool = True


@dataclass(frozen=True, slots=True)
class _ResultsLoadResult:
    request: _ResultsLoadRequest
    record: RunRecord | None
    prepared: _PreparedNavigation | None
    error: str | None


def _results_load_state(self: _ResultsHost) -> _ResultsLoadState:
    """The load state, created on first use for the shell and test doubles."""
    existing = cast(object, getattr(self, "_results_load_state", None))
    if isinstance(existing, _ResultsLoadState):
        return existing
    state = _ResultsLoadState()
    self._results_load_state = state
    return state


def _results_project_key(self: _ResultsHost) -> str:
    return _project_path_key(self._current_project_path())


def _sync_results_project_generation(self: _ResultsHost) -> _ResultsLoadState:
    """Bump the generation when the open project changes.

    An in-flight load then fails the generation check on apply and its result
    is dropped instead of replacing the new project's view.
    """
    state = _results_load_state(self)
    key = _results_project_key(self)
    if state.project_key and key != state.project_key:
        state.generation += 1
        state.pending_run_id = None
        state.suppress_unreadable_run_id = None
        state.cache = None
        _cancel_results_tree_builder(self)
    state.project_key = key
    return state


def _cancel_results_tree_builder(self: _ResultsHost) -> None:
    """Stop a batched mount so stale nodes cannot reach the new run's tree."""
    state = _results_load_state(self)
    builder = state.builder
    state.builder = None
    if builder is not None:
        builder.cancel()


def _cancel_results_on_unmount(self: _ResultsHost) -> None:
    """Discard any in-flight load or batched mount when the shell tears down."""
    state = _results_load_state(self)
    state.generation += 1
    state.pending_run_id = None
    _cancel_results_tree_builder(self)


def _show_results_loading(self: _ResultsHost, text: str = _RESULTS_LOADING) -> None:
    _set_results_pane_empty_states(
        self,
        runs_text="",
        tree_text=text,
        findings_text=text,
        hide_panes=True,
    )


def _restore_results_panes(self: _ResultsHost) -> None:
    tree = self._results_tree_widget
    if tree is not None:
        tree.display = True
    findings_report = self._results_findings_widget
    if findings_report is not None:
        findings_report.display = True
    _set_results_empty_text(self, "#results-tree-host", "")
    _set_results_empty_text(self, "#results-findings-host", "")


def _restore_results_after_failed_load(self: _ResultsHost) -> None:
    """Keep the previous tree when a load fails, or show the select-a-run text."""
    if self._selected_run_record is None:
        _set_results_pane_empty_states(
            self,
            runs_text="",
            tree_text=_RESULTS_SELECT_RUN,
            findings_text=_RESULTS_SELECT_MODULE,
            hide_panes=True,
        )
        return
    _restore_results_panes(self)


def _load_results_run(request: _ResultsLoadRequest) -> _ResultsLoadResult:
    """Read, acknowledge, and prepare one run, off the UI thread."""
    try:
        record = load_run(request.run_id)
        if record is None:
            return _ResultsLoadResult(request, None, None, _RESULTS_LOAD_ERROR)
        acknowledged = load_run_acknowledgements(record.run_id)
        prepared = _prepare_module_navigation(
            record,
            acknowledged=acknowledged,
            warnings=request.warnings,
            show_empty=request.show_empty,
        )
    except Exception:  # a load failure must not kill the worker silently
        _LOGGER.exception("Could not prepare the selected run %s", request.run_id)
        return _ResultsLoadResult(request, None, None, _RESULTS_LOAD_ERROR)
    return _ResultsLoadResult(request, record, prepared, None)


def _call_results_on_ui[ReturnT](
    self: _ResultsHost,
    callback: Callable[..., ReturnT],
    *args: object,
    **kwargs: object,
) -> None:
    """Marshal a worker callback onto the UI thread, or drop it after the exit."""
    if bool(getattr(self, "_quitting", False)):
        return
    try:
        self.call_from_thread(callback, *args, **kwargs)
    except (_FutureCancelledError, RuntimeError, AttributeError):
        # The loop stopped between the check above and the marshal. The worker
        # must not block teardown, so the failure is only logged.
        _LOGGER.debug("Dropped a Results UI callback from a worker thread", exc_info=True)


def _results_load_worker(self: _ResultsHost, request: _ResultsLoadRequest) -> None:
    result = _load_results_run(request)
    _call_results_on_ui(self, _apply_results_load_result, self, result)


def _start_results_load_thread(self: _ResultsHost, request: _ResultsLoadRequest) -> None:
    """Start one daemon thread for this request; a newer request supersedes it."""
    thread = threading.Thread(
        target=_results_load_worker,
        args=(self, request),
        name=f"sattlint-results-load-{request.run_id}",
        daemon=True,
    )
    thread.start()


def _apply_results_load_result(self: _ResultsHost, result: _ResultsLoadResult) -> None:
    """Apply a worker result only when it still matches the pending selection."""
    state = _results_load_state(self)
    request = result.request
    if request.generation != state.generation:
        return
    if request.run_id != state.pending_run_id:
        return
    if request.project_key != _results_project_key(self):
        return
    state.pending_run_id = None
    if result.record is None or result.prepared is None:
        summary = next(
            (item for item in self._results_run_summaries if item.run_id == request.run_id),
            None,
        )
        suppressed = state.suppress_unreadable_run_id == request.run_id
        if request.keep_unreadable_on_failure and summary is not None and not suppressed:
            # Keep the listed run selected so it can still be deleted, and make
            # clear that its tree is not renderable.
            self._results_selected_run_id = request.run_id
            self._results_unreadable_run_id = request.run_id
            self._selected_run_record = _summary_shell_record(summary)
            _set_results_pane_empty_states(
                self,
                runs_text="",
                tree_text=_RESULTS_SELECT_RUN,
                findings_text=_RESULTS_SELECT_MODULE,
                hide_panes=True,
            )
        elif summary is None and self._selected_run_record is not None:
            # The failed request did not name a listed run, so the previous
            # tree still describes the selected run. Keep it in place, and
            # point Delete back at that displayed run.
            self._results_selected_run_id = self._selected_run_record.run_id
            self._results_unreadable_run_id = None
            _restore_results_after_failed_load(self)
        else:
            self._results_selected_run_id = None
            self._results_unreadable_run_id = None
            self._selected_run_record = None
            _restore_results_after_failed_load(self)
        self._report_error("Could not load run", result.error or _RESULTS_LOAD_ERROR)
        self._refresh_results_runs_list(summaries=self._results_run_summaries)
        return
    state.suppress_unreadable_run_id = None
    state.cache = _CachedResultsRun(result.record, result.prepared)
    _render_prepared_results(self, result.record, result.prepared)
    self._refresh_results_runs_list(summaries=self._results_run_summaries)


def _start_results_run_selection(
    self: _ResultsHost,
    run_id: str,
    *,
    bump_generation: bool = True,
    keep_unreadable_on_failure: bool = True,
) -> None:
    """Start loading one run now, reusing the cache when it already holds it."""
    state = _sync_results_project_generation(self)
    if bump_generation:
        state.generation += 1
    _cancel_results_tree_builder(self)
    state.pending_run_id = run_id
    self._results_selected_run_id = run_id
    cached = state.cache
    if cached is not None and cached.record.run_id == run_id:
        # The cache fast path keeps a small run from flashing a loading state.
        state.pending_run_id = None
        _render_prepared_results(self, cached.record, cached.prepared)
        return
    _show_results_loading(self)
    request = _ResultsLoadRequest(
        generation=state.generation,
        run_id=run_id,
        project_key=state.project_key,
        warnings=self._results_warning_lines(),
        show_empty=self._results_show_empty_analyzers(),
        keep_unreadable_on_failure=keep_unreadable_on_failure,
    )
    _start_results_load_thread(self, request)


class _ResultsTreeBuilder:
    """Mount prepared nodes in bounded batches on the UI thread."""

    def __init__(self, host: _ResultsHost, tree: _ResultsTree, prepared: _PreparedNavigation) -> None:
        self._host = host
        self._tree = tree
        self._prepared = prepared
        self._items = _flatten_prepared_nodes(prepared.top_level)
        self._mounted: list[_TreeNode[_ResultsNodeData]] = []
        self._next_index = 0
        self._navigation = _ModuleNavigation(
            first_selection=prepared.first_selection,
            finding_paths=set(prepared.finding_paths),
            index=prepared.index,
        )
        self._cancelled = False
        self._finished = False

    @property
    def navigation(self) -> _ModuleNavigation:
        return self._navigation

    @property
    def finished(self) -> bool:
        return self._finished

    def cancel(self) -> None:
        self._cancelled = True

    def start(self) -> None:
        self._tree.reset("", data=None)
        self._tree.show_root = False
        if len(self._items) <= _RESULTS_MOUNT_BATCH_NODES:
            # Small runs render in one turn, without a visible loading cycle.
            self.run_batch()
            return
        self._update_progress()
        self._host.call_later(self.run_batch)

    def run_batch(self) -> None:
        if self._cancelled or self._finished:
            return
        started = time.monotonic()
        end = min(self._next_index + _RESULTS_MOUNT_BATCH_NODES, len(self._items))
        while self._next_index < end:
            parent_index, prepared_node = self._items[self._next_index]
            parent = self._tree.root if parent_index < 0 else self._mounted[parent_index]
            self._mounted.append(_mount_prepared_node(parent, prepared_node, self._navigation))
            self._next_index += 1
            if time.monotonic() - started >= _RESULTS_MOUNT_BATCH_SECONDS:
                break
        if self._next_index >= len(self._items):
            self._finish()
            return
        self._update_progress()
        self._host.call_later(self.run_batch)

    def _update_progress(self) -> None:
        _set_results_empty_text(
            self._host,
            "#results-tree-host",
            f"{_RESULTS_LOADING_MODULES} ({self._next_index}/{len(self._items)})",
        )

    def _finish(self) -> None:
        self._finished = True
        _set_results_empty_text(self._host, "#results-tree-host", "")
        _finalize_results_tree(self._tree)
        _finish_prepared_mount(self._host, self._navigation, self._prepared)


def on_tree_node_selected(self: _ResultsHost, event: _TreeBase.NodeSelected[_ResultsNodeData]) -> None:
    data = event.node.data
    if isinstance(data, _ModuleSelection):
        _select_results_module(self, data)


def on_tree_node_highlighted(self: _ResultsHost, event: _TreeBase.NodeHighlighted[_ResultsNodeData]) -> None:
    data = event.node.data
    if isinstance(data, _ModuleSelection):
        _select_results_module(self, data)


def _select_results_module(
    self: _ResultsHost,
    selection: _ModuleSelection,
    *,
    prepared_model: _ReportModel | None = None,
) -> None:
    current = self._selected_results_module
    if current is not None and current.target is selection.target and current.path == selection.path:
        return
    self._selected_results_module = selection
    findings_report = self._results_findings_widget
    if findings_report is not None:
        navigation = self._results_navigation
        findings_report.set_selection(
            selection,
            show_empty_analyzers=self._results_show_empty_analyzers(),
            run_id=self._results_tree_run_id or "",
            acknowledged=self._results_acknowledged,
            index=None if navigation is None else navigation.index,
            prepared_model=prepared_model,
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
    # The prepared record cache is keyed by run id, so a saved or deleted run
    # must not be served from it after the history changes.
    _results_load_state(self).cache = None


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
    state = _results_load_state(self)
    state.generation += 1
    state.pending_run_id = None
    state.cache = None
    _cancel_results_tree_builder(self)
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
        # A rebuild from an earlier refresh may still have a queued index
        # callback. Schedule this index too so the newest selection wins.
        list_view.call_after_refresh(_apply_results_list_index, list_view, highlight_index)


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


def _results_render_key(record: RunRecord, warnings: Sequence[str]) -> str:
    return f"{record.run_id}:{hash(tuple(warnings))}"


def _ensure_results_panes(self: _ResultsHost) -> tuple[_ResultsTree, _FindingsReport]:
    """Create and mount the Results tree and findings pane once."""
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
    return tree, findings_report


def _finish_prepared_mount(
    self: _ResultsHost,
    navigation: _ModuleNavigation,
    prepared: _PreparedNavigation,
) -> None:
    """Apply the finished mount: navigation state, selection, findings model."""
    state = _results_load_state(self)
    state.builder = None
    self._results_navigation = navigation
    findings_report = self._results_findings_widget
    if prepared.first_selection is not None:
        # The worker built the first model for the show-empty value at request
        # time; reuse it only while that value still matches the view.
        prepared_model = prepared.first_model if prepared.show_empty == self._results_show_empty_analyzers() else None
        _select_results_module(self, prepared.first_selection, prepared_model=prepared_model)
    elif findings_report is not None:
        findings_report.update(_NO_FINDINGS_IN_RUN)
    self._refresh_shell_state()


def _start_results_tree_mount(self: _ResultsHost, tree: _ResultsTree, prepared: _PreparedNavigation) -> None:
    """Mount a prepared tree, synchronously for small runs or in batches."""
    _cancel_results_tree_builder(self)
    self._results_navigation = None
    builder = _ResultsTreeBuilder(self, tree, prepared)
    _results_load_state(self).builder = builder
    builder.start()


def _apply_current_results_selection(self: _ResultsHost) -> None:
    """Repaint the current selection from the existing navigation index."""
    selection = self._selected_results_module
    findings_report = self._results_findings_widget
    if selection is not None and findings_report is not None:
        navigation = self._results_navigation
        findings_report.set_selection(
            selection,
            show_empty_analyzers=self._results_show_empty_analyzers(),
            run_id=self._results_tree_run_id or "",
            acknowledged=self._results_acknowledged,
            index=None if navigation is None else navigation.index,
        )
    self._refresh_shell_state()


def _render_prepared_results(
    self: _ResultsHost,
    record: RunRecord,
    prepared: _PreparedNavigation,
) -> None:
    """Show panes for a loaded run and mount its prepared navigation data."""
    self._selected_run_record = record
    self._results_selected_run_id = record.run_id
    self._results_unreadable_run_id = None
    tree, findings_report = _ensure_results_panes(self)
    # A selected run replaces the placeholder text in both detail panes.
    _set_results_empty_text(self, "#results-tree-host", "")
    _set_results_empty_text(self, "#results-findings-host", "")
    tree.display = True
    findings_report.display = True
    # The render key is the per-run cache: a refresh that keeps the same run
    # and warnings reuses the mounted nodes instead of rebuilding the tree.
    render_key = _results_render_key(record, prepared.warnings)
    if self._results_tree_render_key != render_key:
        self._results_tree_render_key = render_key
        self._results_tree_run_id = record.run_id
        self._results_acknowledged = prepared.acknowledged
        self._selected_results_module = None
        _start_results_tree_mount(self, tree, prepared)
        return
    _apply_current_results_selection(self)


def _render_results_tree(self: _ResultsHost, record: RunRecord) -> None:
    """Render a run already in memory, reusing the mounted tree when unchanged."""
    self._selected_run_record = record
    self._results_selected_run_id = record.run_id
    self._results_unreadable_run_id = None
    warnings = self._results_warning_lines()
    if self._results_tree_render_key == _results_render_key(record, warnings):
        tree, findings_report = _ensure_results_panes(self)
        _set_results_empty_text(self, "#results-tree-host", "")
        _set_results_empty_text(self, "#results-findings-host", "")
        tree.display = True
        findings_report.display = True
        _apply_current_results_selection(self)
        return
    prepared = _prepare_module_navigation(
        record,
        acknowledged=load_run_acknowledgements(record.run_id),
        warnings=warnings,
        show_empty=self._results_show_empty_analyzers(),
    )
    _results_load_state(self).cache = _CachedResultsRun(record, prepared)
    _render_prepared_results(self, record, prepared)


def _request_results_run_selection(self: _ResultsHost, run_id: str) -> None:
    """Load the run the user highlighted in the runs list, deferred.

    A highlight used to read the run from disk and rebuild the tree inline, so
    holding an arrow key down through a long list paid for every run on the way
    past. The request is deferred and coalesced instead: only the run the user
    settles on is read and rendered. Each accepted request bumps the generation,
    so a load already in flight for an earlier run is dropped when it returns.
    """
    if not run_id:
        return
    state = _results_load_state(self)
    # An explicit selection is not the delete-next flow, so a corrupt record
    # can again stay selected for deletion.
    state.suppress_unreadable_run_id = None
    if run_id == getattr(self, "_results_tree_run_id", None):
        # The latest request names the rendered run, so a deferred callback
        # must not load a run the user highlighted in between.
        self._results_pending_run_id = None
        state = _results_load_state(self)
        if state.pending_run_id is not None or state.builder is not None:
            # An asynchronous load or mount for another run is still active.
            # Re-render the run that is actually displayed so the late result
            # cannot replace it, and so Delete keeps targeting the shown run.
            _start_results_run_selection(self, run_id)
        return
    if run_id == self._results_pending_run_id:
        return
    state = _results_load_state(self)
    if run_id == state.pending_run_id:
        return
    _cancel_results_tree_builder(self)
    state.generation += 1
    self._results_pending_run_id = run_id
    self.call_after_refresh(self._apply_pending_results_run_selection)


def _apply_pending_results_run_selection(self: _ResultsHost) -> None:
    run_id = self._results_pending_run_id
    self._results_pending_run_id = None
    if run_id is None or run_id == getattr(self, "_results_tree_run_id", None):
        return
    _start_results_run_selection(self, run_id, bump_generation=False)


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
    state = _sync_results_project_generation(self)
    self._refresh_results_runs_list()
    summaries = self._results_run_summaries
    if not summaries:
        state.generation += 1
        state.pending_run_id = None
        state.cache = None
        _cancel_results_tree_builder(self)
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
        if state.pending_run_id == summary.run_id:
            return
        _start_results_run_selection(self, summary.run_id)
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
    state = _results_load_state(self)
    state.generation += 1
    state.pending_run_id = None
    _cancel_results_tree_builder(self)
    self._selected_results_module = None
    self._results_tree_run_id = None
    self._results_tree_render_key = None
    self._results_acknowledged = frozenset()
    self._results_navigation = None
    self._results_unreadable_run_id = None
    if not remaining:
        self._selected_run_record = None
        self._results_selected_run_id = None
        state.suppress_unreadable_run_id = None
        self._refresh_results_runs_list(summaries=remaining)
        _show_results_no_runs(self)
        self._refresh_shell_state()
        return
    next_summary = remaining[min(deleted_index, len(remaining) - 1)]
    self._selected_run_record = None
    # The run list highlights the in-flight selection once the next record loads.
    state.pending_run_id = next_summary.run_id
    state.suppress_unreadable_run_id = next_summary.run_id
    self._refresh_shell_state()
    _start_results_run_selection(self, next_summary.run_id, keep_unreadable_on_failure=False)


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
    on_unmount = _cancel_results_on_unmount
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

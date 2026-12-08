"""Self-contained, escaped HTML presentation of a Change Review."""

from __future__ import annotations

from base64 import b64encode
from dataclasses import dataclass, field, replace
from difflib import unified_diff
from hashlib import sha256
from html import escape

from ...utils.casefolding import identifier_key
from ..review import ChangeReview
from ..semantic_diff import ChangeChange, ChangeKind, SourceLocation

_STYLE = """
html{color-scheme:dark}
body{margin:0 auto;max-width:1100px;padding:2rem 1rem;background:#0d1117;color:#e6edf3;font:14px/1.5 system-ui,sans-serif}
h1,h2{border-bottom:1px solid #30363d;padding-bottom:.4rem}
fieldset{border:1px solid #30363d;border-radius:6px;margin:0 0 .65rem}
.change-types{display:flex;flex-wrap:wrap;gap:.35rem 1.25rem}
#review-controls button{margin-left:.75rem}
details{border:1px solid #30363d;border-radius:6px;margin:.65rem 0;background:#161b22}
summary{cursor:pointer;padding:.65rem .85rem;overflow-wrap:anywhere;font-weight:600}
.body{padding:.1rem .85rem .75rem;border-top:1px solid #30363d}
pre{overflow-x:auto;background:#0d1117;padding:.5rem 0;line-height:1.5;tab-size:4}
pre span{display:block;white-space:pre;padding:0 .75rem}
.add{background:#12261e;color:#aff5b4}.remove{background:#3d1a21;color:#ffdcd7}
.hunk{background:#1c2633;color:#79c0ff}.muted{color:#8b949e}
ul{padding-left:1.5rem}li{margin:.25rem 0;overflow-wrap:anywhere}
"""

_SCRIPT = """
(() => {
    const controls = document.querySelector("#review-controls");
    const sortOrder = document.querySelector("#change-order");
    const countLabel = document.querySelector("#change-count");
    const noMatches = document.querySelector("#no-matches");
    const filters = [...controls.querySelectorAll('input[type="checkbox"]')];
    const entries = [...document.querySelectorAll("[data-change]")];
    const groups = [...document.querySelectorAll("[data-group]")].map(group => {
        const summary = group.firstElementChild;
        const label = summary.textContent.slice(0, summary.textContent.lastIndexOf(" ("));
        return {group, summary, label};
    });
    const siblings = new Map();
    for (const entry of entries) {
        const parent = entry.parentElement;
        if (!siblings.has(parent)) siblings.set(parent, []);
        siblings.get(parent).push(entry);
    }
    const lists = [...siblings].map(([parent, items]) => ({
        parent, items, anchor: items.at(-1).nextElementSibling
    }));
    const kindOrder = new Map(filters.map((option, index) => [option.value, index]));
    const collator = new Intl.Collator("en", {sensitivity: "base", numeric: true});

    function filterChanges() {
        const kinds = new Set(filters.filter(option => option.checked).map(option => option.value));
        let visible = 0;
        for (const entry of entries) {
            entry.hidden = !kinds.has(entry.dataset.kind);
            if (!entry.hidden) visible++;
        }
        for (const {group, summary, label} of groups) {
            const count = group.querySelectorAll("[data-change]:not([hidden])").length;
            group.hidden = count === 0;
            summary.textContent = `${label} (${count})`;
        }
        countLabel.textContent = `${visible} of ${entries.length} changes shown`;
        noMatches.hidden = visible !== 0;
    }

    function sortChanges() {
        const byName = (a, b) => collator.compare(a.dataset.symbol, b.dataset.symbol);
        const byKind = (a, b) => kindOrder.get(a.dataset.kind) - kindOrder.get(b.dataset.kind) || byName(a, b);
        for (const {parent, items, anchor} of lists) {
            const ordered = sortOrder.value === "original" ? items
                : [...items].sort(sortOrder.value === "name" ? byName : byKind);
            for (const entry of ordered) parent.insertBefore(entry, anchor);
        }
    }

    controls.addEventListener("change", event => {
        if (event.target === sortOrder) sortChanges();
        else filterChanges();
    });
    document.querySelector("#reset-view").addEventListener("click", () => {
        controls.reset();
        filterChanges();
        sortChanges();
    });
    filterChanges();
    sortChanges();
    controls.hidden = false;
})();
"""
_SCRIPT_HASH = b64encode(sha256(_SCRIPT.encode("utf-8")).digest()).decode("ascii")

_SUMMARY_ONLY_KINDS = {ChangeKind.CALL_CHANGED, ChangeKind.DEPENDENCY_CHANGED}


def _text(value: str) -> str:
    return escape(value, quote=True)


def _kind_label(kind: ChangeKind) -> str:
    if kind is ChangeKind.S88_CHANGED:
        return "Sequence structure changed"
    return kind.value.replace("_", " ").capitalize()


def _entry_attributes(change: ChangeChange) -> str:
    return f" data-change data-kind='{change.kind.value}' data-symbol='{_text(change.symbol)}'"


def _location(location: SourceLocation | None) -> str:
    if location is None or location.file is None:
        return ""
    suffix = f":{location.line}" if location.line is not None else ""
    return f" <small class='muted'>{_text(location.file + suffix)}</small>"


@dataclass
class _RenderedSource:
    byte_count: int = 0

    def escape(self, value: str) -> str:
        escaped = _text(value)
        self.byte_count += len(escaped.encode("utf-8"))
        return escaped


def _diff(official: str | None, draft: str | None, source: _RenderedSource) -> str:
    before = official.splitlines() if official is not None else []
    after = draft.splitlines() if draft is not None else []
    if before == after:
        return ""
    lines = list(unified_diff(before, after, n=3, lineterm=""))[2:]
    rows: list[str] = []
    for line in lines:
        style = (
            "hunk"
            if line.startswith("@@")
            else "add"
            if line.startswith("+")
            else "remove"
            if line.startswith("-")
            else ""
        )
        rendered = _text(line) if style == "hunk" else line[0] + source.escape(line[1:])
        rows.append(f'<span class="{style}">{rendered}</span>')
    return '<pre class="diff">' + "".join(rows) + "</pre>"


def _change(change: ChangeChange, number: int, source: _RenderedSource) -> str:
    label = _kind_label(change.kind)
    expanded = " open" if change.official is not None and change.draft is not None else ""
    content = f"<p>{_text(change.detail)}</p>"
    if change.statement_context:
        content += f"<p><strong>Context:</strong> {_text(change.statement_context)}</p>"
    content += _diff(
        str(change.official) if change.official is not None else None,
        str(change.draft) if change.draft is not None else None,
        source,
    )
    return (
        f"<details{expanded}{_entry_attributes(change)}><summary>Change {number} · {label} · {_text(change.symbol)}"
        f"{_location(change.draft_location or change.location)}</summary><div class='body'>{content}</div></details>"
    )


type _NumberedChange = tuple[int, ChangeChange]


def _render_entries(entries: list[_NumberedChange], source: _RenderedSource) -> list[str]:
    symbol_changes = [
        (number, change)
        for number, change in entries
        if change.kind in {ChangeKind.ADDED, ChangeKind.REMOVED} and change.detail.startswith("Symbol ")
    ]
    if len(symbol_changes) < 20:
        return [_change(change, number, source) for number, change in entries]
    symbol_numbers = {number for number, _change_record in symbol_changes}
    parts = [_change(change, number, source) for number, change in entries if number not in symbol_numbers]
    parts.append(
        f"<details data-group><summary>Added and removed symbols ({len(symbol_changes)})</summary><div class='body'><ul>"
    )
    for number, change in symbol_changes:
        value = change.draft if change.kind is ChangeKind.ADDED else change.official
        sign = "+" if change.kind is ChangeKind.ADDED else "-"
        location = (change.draft_location or change.location) if change.kind is ChangeKind.ADDED else change.location
        parts.append(
            f"<li class='{'add' if sign == '+' else 'remove'}'{_entry_attributes(change)}>{sign} Change {number} · "
            f"{_text(change.symbol)} · {_text(change.detail)}"
            f"{' · ' + source.escape(str(value)) if value is not None else ''}{_location(location)}</li>"
        )
    parts.append("</ul></div></details>")
    return parts


@dataclass
class _Group:
    label: str
    subgroups: dict[str, _Group] = field(init=False)
    entries: list[_NumberedChange] = field(init=False)
    total: int = 0

    def __post_init__(self) -> None:
        self.subgroups = {}
        self.entries = []


def _render_group(group: _Group, parts: list[str], source: _RenderedSource, *, expanded: bool) -> None:
    open_attribute = " open" if expanded else ""
    parts.append(
        f"<details{open_attribute} data-group><summary>{_text(group.label)} ({group.total})</summary><div class='body'>"
    )
    parts.extend(_render_entries(group.entries, source))
    for child in group.subgroups.values():
        _render_group(child, parts, source, expanded=expanded and group.total <= 20)
    parts.append("</div></details>")


def _render_changes(
    review: ChangeReview, entries: list[_NumberedChange], parts: list[str], source: _RenderedSource
) -> None:
    if not entries:
        parts.append("<p>No direct changes.</p>")
        return
    if not review.change_groups:
        parts.extend(_render_entries(entries, source))
        return
    root = _Group("")
    for number, change in entries:
        group = root
        for label in review.change_groups[number - 1].path:
            key = identifier_key(label)
            if key not in group.subgroups:
                group.subgroups[key] = _Group(label)
            group = group.subgroups[key]
            group.total += 1
        group.entries.append((number, change))
    parts.extend(_render_entries(root.entries, source))
    section_order = {label: index for index, label in enumerate(("Records", "Module types", "Base picture"))}
    for group in sorted(root.subgroups.values(), key=lambda item: section_order.get(item.label, len(section_order))):
        _render_group(group, parts, source, expanded=True)


def _direct_changes(review: ChangeReview) -> list[_NumberedChange]:
    entries: list[_NumberedChange] = []
    seen_sources: set[tuple[tuple[str, ...], ChangeKind, SourceLocation | None, SourceLocation | None]] = set()
    seen_membership: set[tuple[tuple[str, ...], str]] = set()
    for number, change in enumerate(review.changes, start=1):
        if change.kind in _SUMMARY_ONLY_KINDS:
            continue
        if review.change_groups:
            group = review.change_groups[number - 1]
            if group.projected_only:
                continue
            path = tuple(identifier_key(label) for label in group.path)
            if any(
                location is not None and location.start is not None
                for location in (change.location, change.draft_location)
            ):
                source_key = (path, change.kind, change.location, change.draft_location)
                if source_key in seen_sources:
                    continue
                seen_sources.add(source_key)
            elif change.kind is ChangeKind.S88_CHANGED or change.detail in {"Module added", "Module removed"}:
                membership_key = (path, identifier_key(change.detail))
                if membership_key in seen_membership:
                    continue
                seen_membership.add(membership_key)
            if group.symbol is not None:
                change = replace(change, symbol=group.symbol)
        entries.append((number, change))
    return entries


def _controls(entries: list[_NumberedChange]) -> str:
    kinds = sorted({change.kind for _, change in entries}, key=_kind_label)
    options = "".join(
        f"<label><input type='checkbox' value='{kind.value}' checked> {_kind_label(kind)}</label>" for kind in kinds
    )
    return (
        "<form id='review-controls' hidden>"
        "<fieldset><legend>Change types to show</legend><div class='change-types'>"
        f"{options}</div></fieldset>"
        "<label>Sort changes within each group <select id='change-order'>"
        "<option value='original'>Report order</option><option value='name'>Name (A-Z)</option>"
        "<option value='type'>Change type</option></select></label>"
        "<button id='reset-view' type='button'>Reset filters and sort</button>"
        "<p id='change-count' role='status'></p></form>"
        "<p id='no-matches' hidden>No changes match the selected types.</p>"
    )


@dataclass(frozen=True)
class RenderedReview:
    html: str
    metadata_size: int


def render_review(review: ChangeReview) -> RenderedReview:
    """Render direct changes as a standalone report with unified line diffs."""
    entries = _direct_changes(review)
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        "<meta http-equiv='Content-Security-Policy' "
        f"content=\"default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{_SCRIPT_HASH}'; "
        "base-uri 'none'; form-action 'none'\">",
        f"<title>Change Review — {_text(review.metadata.project)}</title><style>{_STYLE}</style></head><body>",
        "<h1>Change Review</h1>",
        f"<p><strong>Project:</strong> {_text(review.metadata.project)} · "
        f"<strong>Official:</strong> {_text(review.metadata.official_revision)} → "
        f"<strong>Draft:</strong> {_text(review.metadata.draft_revision)}</p>",
        f"<main><h2>Changes ({len(entries)})</h2>",
    ]
    if entries:
        parts.append(_controls(entries))
    source = _RenderedSource()
    _render_changes(review, entries, parts, source)
    if entries:
        parts.append(f'<script type="text/javascript">{_SCRIPT}</script>')
    parts.append("</main></body></html>\n")
    html = "".join(parts)
    return RenderedReview(html, len(html.encode("utf-8")) - source.byte_count)


def review_to_html(review: ChangeReview) -> str:
    return render_review(review).html

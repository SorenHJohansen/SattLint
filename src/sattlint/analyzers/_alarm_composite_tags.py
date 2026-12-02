"""Composite message and event tag rules for the alarm integrity analyzer.

A composite tag is one tag assembled from several module parameters. The
analyzer collects the parameter readings, and this module owns the rule table,
the fingerprint and display composition, and the duplicate grouping. Fingerprints
stay separate from the user-facing display so an unresolved reading can still be
compared and described.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from ..utils.casefolding import casefold_key, identifier_key
from .framework import Issue

type CompositeTagKind = Literal["message", "event"]
type CompositeTagIssueKind = Literal["alarm.duplicate_message_tag", "alarm.duplicate_event_tag"]
type CompositeTagLabel = Literal["Message", "Event"]
type CompositeReferenceKind = Literal["global", "local"]


@dataclass(frozen=True)
class CompositeTagRule:
    kind: CompositeTagKind
    issue_kind: CompositeTagIssueKind
    label: CompositeTagLabel
    separator: str
    groups: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class CompositeTagPart:
    status: str
    value: object | None
    display: str | None
    signature: str | None
    reference_kind: CompositeReferenceKind | None = None


@dataclass(frozen=True)
class CompositeTagCandidate:
    module_path: tuple[str, ...]
    instance_name: str
    scope_key: tuple[str, ...]
    rule: CompositeTagRule
    fingerprint: tuple[tuple[str, str], ...]
    display: str
    all_literal: bool


_MESSAGE_TAG_GROUPS: tuple[tuple[str, ...], ...] = (
    ("tagprefix", "tagsuffixack"),
    ("tagprefix", "tagsuffixinfo"),
)
_EVENT_TAG_GROUPS: tuple[tuple[str, ...], ...] = (("prefix", "delimiter", "name"),)

_COMPOSITE_TAG_RULES: dict[str, CompositeTagRule] = {
    "opmessage": CompositeTagRule(
        kind="message",
        issue_kind="alarm.duplicate_message_tag",
        label="Message",
        separator="_",
        groups=_MESSAGE_TAG_GROUPS,
    ),
    "opmessage_2l": CompositeTagRule(
        kind="message",
        issue_kind="alarm.duplicate_message_tag",
        label="Message",
        separator="_",
        groups=_MESSAGE_TAG_GROUPS,
    ),
    "opmessage_3l": CompositeTagRule(
        kind="message",
        issue_kind="alarm.duplicate_message_tag",
        label="Message",
        separator="_",
        groups=_MESSAGE_TAG_GROUPS,
    ),
    "acs_opmessage": CompositeTagRule(
        kind="message",
        issue_kind="alarm.duplicate_message_tag",
        label="Message",
        separator="_",
        groups=_MESSAGE_TAG_GROUPS,
    ),
    "eventp2": CompositeTagRule(
        kind="event",
        issue_kind="alarm.duplicate_event_tag",
        label="Event",
        separator="",
        groups=_EVENT_TAG_GROUPS,
    ),
    "eventp3": CompositeTagRule(
        kind="event",
        issue_kind="alarm.duplicate_event_tag",
        label="Event",
        separator="",
        groups=_EVENT_TAG_GROUPS,
    ),
    "regularsystemalarm": CompositeTagRule(
        kind="event",
        issue_kind="alarm.duplicate_event_tag",
        label="Event",
        separator="",
        groups=(("prefix", "name"),),
    ),
}

_COMPOSITE_TAG_RULES_BY_KEY = {identifier_key(name): rule for name, rule in _COMPOSITE_TAG_RULES.items()}

type _CandidateKey = tuple[str, tuple[tuple[str, str], ...], tuple[str, ...], str]


def composite_tag_rule(moduletype_name: str) -> CompositeTagRule | None:
    """The composite tag rule for a module type name, or None when unmapped."""
    return _COMPOSITE_TAG_RULES_BY_KEY.get(identifier_key(moduletype_name))


def composite_tag_issue_labels() -> dict[str, str]:
    """Summary labels derived from the rule table, keyed by finding kind."""
    labels: dict[str, str] = {}
    for rule in _COMPOSITE_TAG_RULES.values():
        labels[rule.issue_kind] = f"Duplicate {rule.kind} tags"
    return labels


def literal_signature(value: object | None) -> str:
    if isinstance(value, str):
        return f"literal:{casefold_key(value.strip())}"
    return f"literal:{value!r}"


def composite_tag_fingerprint(
    parts: Sequence[CompositeTagPart],
) -> tuple[tuple[str, str], ...] | None:
    """A comparable fingerprint, or None when any part cannot be resolved."""
    fingerprint: list[tuple[str, str]] = []
    for part in parts:
        if part.status == "resolved":
            fingerprint.append(("literal", literal_signature(part.value)))
            continue
        if not part.signature:
            return None
        if part.reference_kind == "global":
            fingerprint.append(("global", part.signature))
        elif part.reference_kind == "local":
            fingerprint.append(("local", part.signature))
        else:
            fingerprint.append(("reference", part.signature))
    return tuple(fingerprint)


def composite_tag_display(
    parts: Sequence[CompositeTagPart],
    rule: CompositeTagRule,
    *,
    all_literal: bool,
) -> str:
    """Compose the readable tag, joining literal values or describing parts."""
    if all_literal:
        return rule.separator.join(str(part.value).strip() for part in parts)
    return " + ".join(part.display or "<unresolved>" for part in parts)


def emit_composite_tag_issues(
    candidates: Sequence[CompositeTagCandidate],
    *,
    basepicture_name: str,
) -> list[Issue]:
    """Report every candidate in a group that shares a composite tag.

    Scope groups compare references within one declaring scope. Picture groups
    compare fully literal tags across scopes, so the same literal reused in two
    module types is still reported. Groups are built before any issue is emitted,
    so a candidate that appears in both kinds of group gets the union of their
    locations and is still reported once.
    """
    by_scope: dict[
        tuple[str, tuple[str, ...], tuple[tuple[str, str], ...]],
        list[CompositeTagCandidate],
    ] = defaultdict(list)
    by_picture: dict[tuple[str, str, tuple[tuple[str, str], ...]], list[CompositeTagCandidate]] = defaultdict(list)
    for candidate in candidates:
        by_scope[(candidate.rule.kind, candidate.scope_key, candidate.fingerprint)].append(candidate)
        if candidate.all_literal:
            by_picture[(candidate.rule.kind, basepicture_name, candidate.fingerprint)].append(candidate)

    groups = [group for group in (*by_scope.values(), *by_picture.values()) if len(group) > 1]

    locations_by_candidate: dict[_CandidateKey, set[str]] = defaultdict(set)
    for group in groups:
        group_locations = {".".join(candidate.module_path) for candidate in group}
        for candidate in group:
            locations_by_candidate[_candidate_key(candidate)].update(group_locations)

    issues: list[Issue] = []
    emitted: set[_CandidateKey] = set()
    for group in groups:
        for candidate in group:
            key = _candidate_key(candidate)
            if key in emitted:
                continue
            emitted.add(key)
            locations = sorted(locations_by_candidate[key])
            issues.append(
                Issue(
                    kind=candidate.rule.issue_kind,
                    message=(
                        f"{candidate.rule.label} tag {candidate.display!r} is used by more than one "
                        f"{candidate.rule.kind} source: {', '.join(locations)}."
                    ),
                    module_path=list(candidate.module_path),
                    data={
                        "tag": candidate.display,
                        "locations": locations,
                        "site": ".".join(candidate.module_path),
                        "context": candidate.display,
                    },
                )
            )
    return issues


def _candidate_key(candidate: CompositeTagCandidate) -> _CandidateKey:
    return (
        candidate.rule.kind,
        candidate.fingerprint,
        candidate.module_path,
        candidate.instance_name,
    )


__all__ = [
    "CompositeTagCandidate",
    "CompositeTagPart",
    "CompositeTagRule",
    "composite_tag_display",
    "composite_tag_fingerprint",
    "composite_tag_issue_labels",
    "composite_tag_rule",
    "emit_composite_tag_issues",
    "literal_signature",
]

"""Behavior of the finding identities used for collapsing and acknowledgement."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from sattlint.application.findings import AnalysisFinding
from sattlint.runs.finding_identity import finding_context, finding_identity_key, finding_site
from sattlint.runs.finding_keys import finding_acknowledgement_key
from sattlint.types import JsonValue


def _finding(
    *,
    kind: str = "unused",
    message: str = "declared but never read",
    module_path: tuple[str, ...] = ("Demo", "A"),
    rule_id: str | None = "R1",
    data: Mapping[str, JsonValue] | None = None,
) -> AnalysisFinding:
    return AnalysisFinding(
        kind=kind,
        message=message,
        module_path=module_path,
        rule_id=rule_id,
        data={} if data is None else data,
    )


@pytest.mark.parametrize(
    ("data", "site", "context"),
    [
        ({}, None, None),
        ({"site": "Step1", "relation": "write-before-read"}, "Step1", "write-before-read"),
        ({"site": "   "}, None, None),
        ({"context": "declaration"}, None, "declaration"),
        ({"relation": None, "context": "ignored"}, None, None),
    ],
)
def test_site_and_context_normalize_to_stripped_text(
    data: dict[str, JsonValue],
    site: str | None,
    context: str | None,
) -> None:
    finding = _finding(data=data)

    assert finding_site(finding) == site
    assert finding_context(finding) == context


def test_identity_separates_targets_analyzers_and_payloads() -> None:
    finding = _finding(data={"site": "Step1"})
    base = finding_identity_key(target="Demo", analyzer_key="variables", finding=finding)

    assert base == finding_identity_key(
        target="Demo", analyzer_key="variables", finding=_finding(data={"site": "Step1"})
    )
    assert base != finding_identity_key(target="Other", analyzer_key="variables", finding=finding)
    assert base != finding_identity_key(target="Demo", analyzer_key="dataflow", finding=finding)
    assert base != finding_identity_key(
        target="Demo", analyzer_key="variables", finding=_finding(data={"site": "Step2"})
    )
    assert base != finding_identity_key(
        target="Demo",
        analyzer_key="variables",
        finding=_finding(data={"site": "Step1", "previous": "A"}),
    )
    assert base[5] == "Step1"
    assert base[6] is None


def test_acknowledgement_key_is_stable_for_the_same_finding_group() -> None:
    finding = _finding(data={"site": "Step1"})

    first = finding_acknowledgement_key(target_name="Demo", analyzer_key="variables", finding=finding)
    second = finding_acknowledgement_key(
        target_name="Demo", analyzer_key="variables", finding=_finding(data={"site": "Step1"})
    )

    assert first == second
    assert len(first) == 64
    assert first == first.lower()
    assert first != finding_acknowledgement_key(target_name="Other", analyzer_key="variables", finding=finding)
    assert first != finding_acknowledgement_key(
        target_name="Demo",
        analyzer_key="dataflow",
        finding=finding,
    )


def test_acknowledgement_key_separates_every_grouping_field() -> None:
    finding = _finding()

    base = finding_acknowledgement_key(target_name="Demo", analyzer_key="variables", finding=finding)
    variants = {
        "kind": _finding(kind="shadowed"),
        "message": _finding(message="written but never read"),
        "module_path": _finding(module_path=("Demo", "B")),
        "data": _finding(data={"site": "Step1"}),
    }

    for name, variant in variants.items():
        changed = finding_acknowledgement_key(target_name="Demo", analyzer_key="variables", finding=variant)
        assert changed != base, name


def test_a_declaration_role_is_part_of_the_acknowledgement_key() -> None:
    finding = _finding()

    plain = finding_acknowledgement_key(target_name="Demo", analyzer_key="variables", finding=finding)
    explicit_none = finding_acknowledgement_key(
        target_name="Demo",
        analyzer_key="variables",
        finding=finding,
        declaration_role=None,
    )
    local = finding_acknowledgement_key(
        target_name="Demo",
        analyzer_key="variables",
        finding=finding,
        declaration_role="local-variable",
    )

    assert plain == explicit_none
    assert local != plain

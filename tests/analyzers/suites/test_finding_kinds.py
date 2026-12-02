"""The per-kind metadata is the one severity and label source the registry uses."""

from __future__ import annotations

from sattlint.analyzers.framework import FINDING_KINDS
from sattlint.analyzers.registry import get_default_analyzer_catalog
from sattlint.application.findings import finding_severity, kind_human_label
from sattlint.models.severity import SEVERITIES

_BUILTIN_ANALYZER_KEYS = frozenset(
    {
        "variables",
        "datatype-fields",
        "moduletype-usage",
        "module-layout",
        "picture-display-paths",
        "string-capacity",
        "string-style",
        "icf",
        "sfc",
        "comment-code",
        "alarm-integrity",
        "library-contracts",
        "cyclomatic-complexity",
        "same-cycle",
        "dataflow",
    }
)


def test_every_registered_analyzer_kind_resolves_to_metadata() -> None:
    """Enumerate the registry, not a hand-written list of analyzers."""
    catalog = get_default_analyzer_catalog()

    for metadata in catalog.analyzers:
        spec = metadata.spec
        if spec.key in _BUILTIN_ANALYZER_KEYS:
            assert spec.kinds, f"{spec.key} declares no finding kinds"
        for kind in spec.kinds:
            assert kind in FINDING_KINDS, f"{spec.key} emits an unlisted kind {kind!r}"
            assert finding_severity(kind) in SEVERITIES
            assert kind_human_label(kind).strip()


def test_every_listed_default_severity_is_one_the_analyzer_reports() -> None:
    """A default is a severity of a kind the analyzer emits, or the fallback."""
    catalog = get_default_analyzer_catalog()

    for metadata in catalog.analyzers:
        spec = metadata.spec
        reported = {FINDING_KINDS[kind].severity for kind in spec.kinds if kind in FINDING_KINDS}
        assert metadata.delivery.severity == spec.default_severity
        assert metadata.to_dict()["severity"] == spec.default_severity
        if reported:
            # ``warning`` is the documented fallback for a kind with no entry,
            # so an analyzer whose listed severity is not one it reports must
            # be on that fallback rather than an unrelated value.
            assert spec.default_severity in reported or spec.default_severity == "warning"


def test_kind_metadata_labels_are_unique_and_human_readable() -> None:
    labels: dict[str, str] = {}
    for kind, metadata in FINDING_KINDS.items():
        assert metadata.severity in SEVERITIES
        if metadata.label is None:
            continue
        assert metadata.label.strip()
        folded = metadata.label.casefold()
        assert folded not in labels, f"{kind!r} repeats the label of {labels[folded]!r}"
        labels[folded] = kind


def test_unknown_kind_keeps_the_analyzer_fallback() -> None:
    assert finding_severity("custom.unknown_kind") is None
    assert kind_human_label("custom.unknown_kind") == "Unknown Kind"

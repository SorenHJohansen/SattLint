"""Schema and presence checks for every corpus manifest.

The analyzer family runs in ``tests/test_corpus_analyzers.py``, the workspace
family runs in ``tests/corpus/test_workspace_corpus.py``, and the project
family runs in ``tests/corpus/test_project_corpus.py``. This module keeps the
manifest format honest for every family: every manifest parses, declares the
fields its family requires, names an existing fixture, resolves every analyzer
key and rule label it declares, and is claimed by exactly one runner. These
checks do not run analyzers or assert findings.

A ``mode`` is one of ``workspace``, ``project``, or ``analyzer-<registered
key>``. Workspace manifests name a ``target_file`` and describe one run in
``expectation.artifact_fragments.summary.json``. Project manifests name a
``project_file`` and describe each analyzed target in ``expectation.targets``.
Analyzer manifests name a ``target_file`` and pin one analyzer.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast

import pytest

from sattlint.analyzers.framework import FINDING_KINDS
from sattlint.analyzers.registry import get_registry_analyzer_spec
from tests.corpus.corpus_rules import CORPUS_RULE_IDS

CORPUS_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "corpus"
MANIFEST_DIR = CORPUS_DIR / "manifests"
FIXTURES_DIR = CORPUS_DIR.parent

MANIFEST_PATHS = sorted(MANIFEST_DIR.glob("*.json"))

_MANIFEST_IDS = [path.stem for path in MANIFEST_PATHS]

_MODE_WORKSPACE = "workspace"
_MODE_PROJECT = "project"
_MODE_ANALYZER_PREFIX = "analyzer-"


def test_manifest_directory_contains_manifests() -> None:
    """A missing or empty manifest directory fails as a test, not at collection."""
    assert MANIFEST_PATHS, f"no corpus manifests found under {MANIFEST_DIR}"


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _load(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_reject_duplicate_keys)
    except ValueError as exc:
        pytest.fail(f"{path.name}: invalid manifest JSON: {exc}")
    assert isinstance(payload, dict), f"{path.name}: manifest root is not an object"
    return cast("dict[str, object]", payload)


def _expect_object(value: object, *, path: Path, field: str) -> dict[str, object]:
    assert isinstance(value, dict), f"{path.name}: {field} is not an object"
    return cast("dict[str, object]", value)


def _expect_string(value: object, *, path: Path, field: str) -> str:
    assert isinstance(value, str) and value, f"{path.name}: {field} is not a non-empty string"
    return value


def _expect_string_list(value: object, *, path: Path, field: str) -> list[str]:
    assert isinstance(value, list), f"{path.name}: {field} is not a list"
    items: list[str] = []
    for item in cast("list[object]", value):
        assert isinstance(item, str), f"{path.name}: {field} contains a non-string entry"
        items.append(item)
    return items


def _expect_non_negative_int(value: object, *, path: Path, field: str) -> int:
    assert isinstance(value, int) and not isinstance(value, bool), f"{path.name}: {field} is not an integer"
    assert value >= 0, f"{path.name}: {field} is negative ({value})"
    return value


def _expect_bool(value: object, *, path: Path, field: str) -> bool:
    assert isinstance(value, bool), f"{path.name}: {field} is not a boolean"
    return value


def _expect_registered_analyzer(key: str, *, path: Path, field: str) -> str:
    try:
        spec = get_registry_analyzer_spec(key)
    except KeyError:
        pytest.fail(f"{path.name}: {field} names unregistered analyzer key {key!r}")
    assert spec.key, f"{path.name}: {field} analyzer key {key!r} resolved to an empty spec"
    return spec.key


def _mode(payload: dict[str, object], path: Path) -> str:
    mode = _expect_string(payload.get("mode"), path=path, field="mode")
    if mode in {_MODE_WORKSPACE, _MODE_PROJECT}:
        return mode
    if mode.startswith(_MODE_ANALYZER_PREFIX):
        key = mode.removeprefix(_MODE_ANALYZER_PREFIX)
        assert key, f"{path.name}: analyzer mode has no analyzer key"
        _expect_registered_analyzer(key, path=path, field="mode")
        return mode
    pytest.fail(f"{path.name}: mode {mode!r} is not workspace, project, or analyzer-<registered key>")


def _expectation(payload: dict[str, object], path: Path) -> dict[str, object]:
    return _expect_object(payload.get("expectation"), path=path, field="expectation")


def _artifact_fragments(payload: dict[str, object], path: Path) -> dict[str, object]:
    return _expect_object(
        _expectation(payload, path).get("artifact_fragments", {}),
        path=path,
        field="expectation.artifact_fragments",
    )


def _assert_known_rule_label(label: str, *, path: Path, field: str) -> None:
    assert label in CORPUS_RULE_IDS or label in FINDING_KINDS, (
        f"{path.name}: {field} label {label!r} is neither a corpus rule label nor a registered finding id"
    )


def _validate_rule_counts(
    counts: dict[str, object],
    *,
    path: Path,
    field: str,
) -> int:
    total = 0
    for label, value in counts.items():
        _assert_known_rule_label(label, path=path, field=field)
        total += _expect_non_negative_int(value, path=path, field=f"{field}.{label}")
    return total


def _project_targets(expectation: dict[str, object], path: Path) -> list[tuple[dict[str, object], str]]:
    targets = expectation.get("targets")
    assert isinstance(targets, list), f"{path.name}: expectation.targets is not a list"
    result: list[tuple[dict[str, object], str]] = []
    names: set[str] = set()
    for index, raw_target in enumerate(cast("list[object]", targets)):
        field = f"expectation.targets[{index}]"
        target = _expect_object(raw_target, path=path, field=field)
        name = _expect_string(target.get("name"), path=path, field=f"{field}.name")
        assert name not in names, f"{path.name}: duplicate project target name {name!r}"
        names.add(name)
        _expect_bool(target.get("is_library"), path=path, field=f"{field}.is_library")
        _expect_string_list(target.get("loaded_units"), path=path, field=f"{field}.loaded_units")
        missing = target.get("missing_dependencies")
        if isinstance(missing, list):
            _expect_string_list(cast("list[object]", missing), path=path, field=f"{field}.missing_dependencies")
        elif isinstance(missing, int) and not isinstance(missing, bool):
            _expect_non_negative_int(missing, path=path, field=f"{field}.missing_dependencies")
        else:
            pytest.fail(f"{path.name}: {field}.missing_dependencies is neither a list nor an integer")
        result.append((target, field))
    return result


@pytest.mark.parametrize("manifest_path", MANIFEST_PATHS, ids=_MANIFEST_IDS)
def test_manifest_declares_required_fields(manifest_path: Path) -> None:
    """Every manifest parses and declares the corpus format's required fields."""
    payload = _load(manifest_path)

    case_id = _expect_string(payload.get("case_id"), path=manifest_path, field="case_id")
    assert case_id == manifest_path.stem, f"{manifest_path.name}: case_id {case_id!r} does not match the file name"

    mode = _mode(payload, manifest_path)
    if mode != _MODE_PROJECT:
        _expect_string(payload.get("target_file"), path=manifest_path, field="target_file")
        _expect_string_list(payload.get("required_artifacts"), path=manifest_path, field="required_artifacts")

    expectation = _expectation(payload, manifest_path)
    expected = _expect_string_list(
        expectation.get("expected_finding_ids", []),
        path=manifest_path,
        field="expectation.expected_finding_ids",
    )
    forbidden = _expect_string_list(
        expectation.get("forbidden_finding_ids", []),
        path=manifest_path,
        field="expectation.forbidden_finding_ids",
    )
    unpinned = _expect_string_list(
        expectation.get("unpinned_finding_ids", []),
        path=manifest_path,
        field="expectation.unpinned_finding_ids",
    )
    assert not (set(expected) & set(forbidden)), f"{manifest_path.name}: a finding id is both expected and forbidden"
    assert len(expected) == len(set(expected)), f"{manifest_path.name}: duplicate expected finding id"
    assert len(forbidden) == len(set(forbidden)), f"{manifest_path.name}: duplicate forbidden finding id"
    assert len(unpinned) == len(set(unpinned)), f"{manifest_path.name}: duplicate unpinned finding id"
    for label in unpinned:
        _assert_known_rule_label(label, path=manifest_path, field="expectation.unpinned_finding_ids")

    fragments = _artifact_fragments(payload, manifest_path)
    for fragment_name, fragment in fragments.items():
        assert fragment_name.endswith(".json"), f"{manifest_path.name}: artifact fragment {fragment_name!r} is not JSON"
        _expect_object(fragment, path=manifest_path, field=f"expectation.artifact_fragments.{fragment_name}")

    if mode == _MODE_WORKSPACE and isinstance(fragments.get("status.json"), dict):
        status = cast("dict[str, object]", fragments["status.json"])
        assert "execution_status" not in status, (
            f"{manifest_path.name}: the workspace runner observes a completed load, not a CLI exit status; "
            "do not claim execution_status"
        )
        _expect_non_negative_int(
            status.get("missing_dependency_count"),
            path=manifest_path,
            field="expectation.artifact_fragments.status.json.missing_dependency_count",
        )


@pytest.mark.parametrize("manifest_path", MANIFEST_PATHS, ids=_MANIFEST_IDS)
def test_manifest_target_fixture_exists(manifest_path: Path) -> None:
    """Every manifest names a real fixture inside the fixture tree."""
    payload = _load(manifest_path)
    mode = _mode(payload, manifest_path)

    if mode == _MODE_PROJECT:
        assert "target_file" not in payload, f"{manifest_path.name}: project manifest must not declare target_file"
        project_file = _expect_string(payload.get("project_file"), path=manifest_path, field="project_file")
        fixture_path = (MANIFEST_DIR / project_file).resolve()
        assert fixture_path.suffix == ".slproj", (
            f"{manifest_path.name}: project_file is not a .slproj: {fixture_path.name}"
        )
    else:
        assert "project_file" not in payload, (
            f"{manifest_path.name}: non-project manifest must not declare project_file"
        )
        target_file = _expect_string(payload.get("target_file"), path=manifest_path, field="target_file")
        fixture_path = (MANIFEST_DIR / target_file).resolve()
        assert fixture_path.suffix == ".s", (
            f"{manifest_path.name}: target_file is not a .s fixture: {fixture_path.name}"
        )

    assert fixture_path.is_file(), f"{manifest_path.name}: fixture missing: {fixture_path}"
    assert FIXTURES_DIR in fixture_path.parents, (
        f"{manifest_path.name}: fixture escapes the fixture tree: {fixture_path}"
    )


@pytest.mark.parametrize("manifest_path", MANIFEST_PATHS, ids=_MANIFEST_IDS)
def test_declared_analyzer_keys_resolve(manifest_path: Path) -> None:
    """Every analyzer key a manifest declares maps to a registered analyzer."""
    payload = _load(manifest_path)
    mode = _mode(payload, manifest_path)

    keys: list[str] = []
    top_level = payload.get("analyzer_key")
    if top_level is not None:
        keys.append(_expect_string(top_level, path=manifest_path, field="analyzer_key"))

    fragments = _artifact_fragments(payload, manifest_path)
    for fragment_name in ("status.json", "summary.json"):
        fragment = fragments.get(fragment_name)
        if fragment is None:
            continue
        analyzer_key = _expect_object(
            fragment,
            path=manifest_path,
            field=f"expectation.artifact_fragments.{fragment_name}",
        ).get("analyzer_key")
        if analyzer_key is not None:
            keys.append(
                _expect_string(
                    analyzer_key,
                    path=manifest_path,
                    field=f"expectation.artifact_fragments.{fragment_name}.analyzer_key",
                )
            )

    if mode.startswith(_MODE_ANALYZER_PREFIX):
        keys.append(mode.removeprefix(_MODE_ANALYZER_PREFIX))

    if mode == _MODE_PROJECT:
        expectation = _expectation(payload, manifest_path)
        raw_selected = payload.get("selected_analyzers", expectation.get("selected_analyzers"))
        selected = _expect_string_list(
            raw_selected,
            path=manifest_path,
            field="selected_analyzers",
        )
        assert selected, f"{manifest_path.name}: selected_analyzers is empty"
        keys.extend(selected)

    for analyzer_key in keys:
        _expect_registered_analyzer(analyzer_key, path=manifest_path, field="analyzer key")


def _validate_summary_rule_counts(
    payload: dict[str, object],
    *,
    path: Path,
    mode: str,
    unpinned: list[str],
) -> None:
    summary = _artifact_fragments(payload, path).get("summary.json")
    if summary is None:
        return

    summary_object = _expect_object(summary, path=path, field="expectation.artifact_fragments.summary.json")
    rule_counts = summary_object.get("rule_counts")
    finding_count = summary_object.get("finding_count")
    if mode in {_MODE_WORKSPACE, _MODE_PROJECT} and (rule_counts is None or finding_count is None):
        assert unpinned, (
            f"{path.name}: rule_counts and finding_count must be declared together "
            "unless unpinned_finding_ids is present"
        )

    expected_total: int | None = None
    if finding_count is not None:
        expected_total = _expect_non_negative_int(
            finding_count,
            path=path,
            field="expectation.artifact_fragments.summary.json.finding_count",
        )
    if rule_counts is None:
        return

    counts = _expect_object(
        rule_counts,
        path=path,
        field="expectation.artifact_fragments.summary.json.rule_counts",
    )
    total = _validate_rule_counts(
        counts,
        path=path,
        field="expectation.artifact_fragments.summary.json.rule_counts",
    )
    if expected_total is not None and not unpinned:
        assert expected_total == total, f"{path.name}: finding_count {expected_total} != sum(rule_counts) {total}"


def _validate_project_rule_counts(expectation: dict[str, object], *, path: Path) -> None:
    target_totals: list[int] = []
    for target, field in _project_targets(expectation, path):
        counts = _expect_object(target.get("rule_counts"), path=path, field=f"{field}.rule_counts")
        total = _validate_rule_counts(counts, path=path, field=f"{field}.rule_counts")
        finding_count = _expect_non_negative_int(
            target.get("finding_count"),
            path=path,
            field=f"{field}.finding_count",
        )
        assert finding_count == total, f"{path.name}: {field}.finding_count {finding_count} != sum(rule_counts) {total}"
        target_totals.append(finding_count)

    total_finding_count = _expect_non_negative_int(
        expectation.get("total_finding_count"),
        path=path,
        field="expectation.total_finding_count",
    )
    assert total_finding_count == sum(target_totals), (
        f"{path.name}: total_finding_count {total_finding_count} != sum of target finding counts {sum(target_totals)}"
    )

    exit_status = expectation.get("exit_status")
    if exit_status is not None:
        _expect_non_negative_int(exit_status, path=path, field="expectation.exit_status")


@pytest.mark.parametrize("manifest_path", MANIFEST_PATHS, ids=_MANIFEST_IDS)
def test_manifest_rule_counts_are_consistent(manifest_path: Path) -> None:
    """Rule counts resolve, are non-negative, and agree with their finding total."""
    payload = _load(manifest_path)
    mode = _mode(payload, manifest_path)
    expectation = _expectation(payload, manifest_path)
    unpinned = _expect_string_list(
        expectation.get("unpinned_finding_ids", []),
        path=manifest_path,
        field="expectation.unpinned_finding_ids",
    )

    _validate_summary_rule_counts(payload, path=manifest_path, mode=mode, unpinned=unpinned)
    if mode == _MODE_PROJECT:
        _validate_project_rule_counts(expectation, path=manifest_path)


@pytest.mark.parametrize("manifest_path", MANIFEST_PATHS, ids=_MANIFEST_IDS)
def test_manifest_has_exactly_one_runner(manifest_path: Path) -> None:
    """Every manifest is claimed by exactly one runner family, and its mode is known."""
    payload = _load(manifest_path)
    mode = _mode(payload, manifest_path)

    claims: list[str] = []
    if mode.startswith(_MODE_ANALYZER_PREFIX):
        claims.append("analyzer")
    if mode == _MODE_WORKSPACE:
        claims.append("workspace")
    if mode == _MODE_PROJECT:
        claims.append("project")

    assert len(claims) == 1, f"{manifest_path.name}: mode {mode!r} is claimed by {claims}"

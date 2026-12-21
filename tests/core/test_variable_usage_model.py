"""Variable usage bookkeeping copies caller-owned paths."""

from __future__ import annotations

from typing import cast

from sattlint.models.usage import AccessKind, VariableUsage


def test_recorded_field_location_is_independent_of_the_caller_list() -> None:
    usage = VariableUsage()
    location = ["Root", "Unit"]

    usage.mark_field_read("Value", location)
    location.append("Changed")

    assert usage.field_reads["Value"] == [["Root", "Unit"]]


def test_recorded_field_write_is_independent_of_the_caller_list() -> None:
    usage = VariableUsage()
    location = ["Root", "Unit"]

    usage.mark_field_written("Value", location)
    location.append("Changed")

    assert usage.field_writes["Value"] == [["Root", "Unit"]]


def test_whole_variable_locations_carry_a_typed_access_kind() -> None:
    usage = VariableUsage()

    usage.mark_read(["Root"])
    usage.mark_written(["Root"])

    assert [kind for _path, kind in usage.usage_locations] == [AccessKind.READ, AccessKind.WRITE]


def test_display_only_separates_ui_reads_from_logic_reads() -> None:
    ui_only = VariableUsage()
    ui_only.mark_ui_read(["Root", "Display"])

    mixed = VariableUsage()
    mixed.mark_ui_read(["Root", "Display"])
    mixed.mark_read(["Root", "Logic"])

    assert ui_only.is_display_only is True
    assert mixed.is_display_only is False


def test_ui_field_read_without_location_recording_skips_the_ui_list() -> None:
    usage = VariableUsage(record_locations=False)

    usage.mark_field_read("Value", ["Root", "Display"], ui=True)

    assert usage.ui_read is True
    assert usage.non_ui_read is False
    assert usage.ui_usage_locations == []
    assert usage.field_reads == {"Value": [["Root", "Display"]]}


def test_whole_ui_read_without_location_recording_skips_both_location_lists() -> None:
    usage = VariableUsage(record_locations=False)

    usage.mark_read(["Root", "Display"], ui=True)

    assert usage.read is True
    assert usage.whole_read is True
    assert usage.ui_read is True
    assert usage.non_ui_read is False
    assert usage.ui_usage_locations == []
    assert usage.usage_locations == []


def test_distinct_counts_collapse_repeated_locations_across_access_kinds() -> None:
    usage = VariableUsage()
    usage.mark_read(["Root", "Alarm"])
    usage.mark_read(["Root", "Alarm"])
    usage.mark_field_read("Status", ["Root", "Panel"])
    usage.mark_field_read("Mode", ["Root", "Panel"])

    assert usage.distinct_reader_count == 2
    assert usage.distinct_writer_count == 0

    usage.mark_written(["Root", "Writer"])
    usage.mark_field_written("Value", ["Root", "Writer"])

    assert usage.distinct_writer_count == 1


def test_merge_alias_usage_copies_field_and_whole_locations_with_prefix() -> None:
    child = VariableUsage()
    child.mark_field_read("Value", ["Root", "Panel"], ui=True)
    child.mark_field_read("Value", ["Root", "Logic"])
    child.field_reads["Empty"] = []
    child.mark_field_written("Status", ["Root", "Writer"])
    child.field_writes["Empty"] = []
    child.mark_ui_read(["Root", "Display"])
    child.mark_read(["Root", "Logic"])
    child.mark_written(["Root", "Writer"])

    parent = VariableUsage()
    parent.mark_field_read("Value", ["Root", "Existing"])
    parent.mark_field_written("Status", ["Root", "Existing"])

    parent.merge_alias_usage(child, "Alias")

    assert parent.read is True
    assert parent.written is True
    assert parent.ui_read is True
    assert parent.non_ui_read is True
    assert parent.field_reads == {
        "Value": [["Root", "Existing"]],
        "Alias.Value": [
            ["Root", "Panel"],
            ["Root", "Logic"],
        ],
        "Alias": [["Root", "Display"], ["Root", "Logic"]],
    }
    assert parent.field_writes == {
        "Status": [["Root", "Existing"]],
        "Alias.Status": [["Root", "Writer"]],
        "Alias": [["Root", "Writer"]],
    }
    assert parent.ui_usage_locations == [["Root", "Panel"], ["Root", "Display"]]
    assert parent.usage_locations == []


def test_merge_alias_usage_direct_prefix_keeps_whole_locations_and_merges_empty_fields() -> None:
    child = VariableUsage()
    child.mark_field_read("Value", ["Root", "Panel"])
    child.field_reads["Empty"] = []
    child.mark_field_written("Status", ["Root", "Writer"])
    child.field_writes["Empty"] = []
    child.mark_read(["Root", "Logic"])
    child.mark_ui_read(["Root", "Display"])
    child.mark_written(["Root", "Writer"])

    parent = VariableUsage()
    parent.merge_alias_usage(child, "Alias")
    parent.merge_alias_usage(child, "Alias")

    assert parent.field_reads["Alias"] == [
        ["Root", "Logic"],
        ["Root", "Display"],
        ["Root", "Logic"],
        ["Root", "Display"],
    ]
    assert parent.field_reads["Alias.Value"] == [["Root", "Panel"], ["Root", "Panel"]]
    assert parent.field_writes["Alias"] == [["Root", "Writer"], ["Root", "Writer"]]
    assert parent.field_writes["Alias.Status"] == [["Root", "Writer"], ["Root", "Writer"]]
    assert parent.usage_locations == []
    assert parent.ui_usage_locations == [["Root", "Display"], ["Root", "Display"]]


def test_merge_alias_usage_without_prefix_marks_whole_reads_and_writes() -> None:
    child = VariableUsage()
    child.mark_field_read("Value", [])
    child.field_reads["Empty"] = []
    child.field_writes["Empty"] = []
    child.mark_ui_read(["Root", "Display"])
    child.mark_read(["Root", "Logic"])
    child.mark_written(["Root", "Writer"])

    parent = VariableUsage()
    parent.merge_alias_usage(child, "")

    assert parent.whole_read is True
    assert parent.whole_write is True
    assert parent.ui_read is True
    assert parent.non_ui_read is True
    assert parent.usage_locations == [
        (["Root", "Display"], AccessKind.READ),
        (["Root", "Logic"], AccessKind.READ),
        (["Root", "Writer"], AccessKind.WRITE),
    ]
    assert parent.ui_usage_locations == [["Root", "Display"]]


def test_merge_alias_usage_without_location_recording_skips_ui_locations() -> None:
    child = VariableUsage()
    child.mark_field_read("Value", ["Root", "Panel"], ui=True)
    child.mark_field_written("Value", ["Root", "Writer"])
    child.mark_ui_read(["Root", "Display"])
    child.mark_written(["Root", "Writer"])

    parent = VariableUsage(record_locations=False)
    parent.merge_alias_usage(child, "Alias")

    assert parent.ui_read is True
    assert parent.field_reads["Alias.Value"] == [["Root", "Panel"]]
    assert parent.field_writes["Alias.Value"] == [["Root", "Writer"]]
    assert parent.usage_locations == []
    assert parent.ui_usage_locations == []

    direct_parent = VariableUsage(record_locations=False)
    direct_parent.merge_alias_usage(child, "")

    assert direct_parent.ui_usage_locations == []
    assert direct_parent.read is True
    assert direct_parent.whole_read is True
    assert direct_parent.whole_write is True
    assert direct_parent.usage_locations == []


def test_merge_alias_usage_keeps_empty_field_paths_and_ignores_unknown_access_kinds() -> None:
    child = VariableUsage()
    child.field_reads[""] = [["Root", "Read"]]
    child.field_writes[""] = [["Root", "Write"]]
    child.usage_locations = [(["Root", "Ignored"], cast(AccessKind, "unknown"))]

    parent = VariableUsage()
    parent.merge_alias_usage(child, "Alias")

    assert parent.field_reads == {"Alias": [["Root", "Read"]]}
    assert parent.field_writes == {"Alias": [["Root", "Write"]]}
    assert parent.read is True
    assert parent.written is True
    assert parent.usage_locations == []

    direct = VariableUsage()
    direct.merge_alias_usage(child, "")
    assert direct.field_reads == {"": [["Root", "Read"]]}
    assert direct.field_writes == {"": [["Root", "Write"]]}


def test_merge_alias_usage_handles_field_only_and_whole_access_halves() -> None:
    field_only = VariableUsage()
    field_only.mark_field_read("Value", ["Root", "Panel"])
    field_only.mark_field_written("Status", ["Root", "Writer"])

    parent = VariableUsage()
    parent.merge_alias_usage(field_only, "")
    assert parent.field_reads == {"Value": [["Root", "Panel"]]}
    assert parent.field_writes == {"Status": [["Root", "Writer"]]}
    assert parent.usage_locations == []
    assert parent.read is True
    assert parent.written is True

    reads_only = VariableUsage()
    reads_only.mark_read(["Root", "Logic"])
    with_prefix = VariableUsage()
    with_prefix.merge_alias_usage(reads_only, "Alias")
    assert with_prefix.field_reads == {"Alias": [["Root", "Logic"]]}
    assert with_prefix.field_writes == {}

    writes_only = VariableUsage()
    writes_only.mark_written(["Root", "Writer"])
    writes_parent = VariableUsage()
    writes_parent.merge_alias_usage(writes_only, "Alias")
    assert writes_parent.field_reads == {}
    assert writes_parent.field_writes == {"Alias": [["Root", "Writer"]]}

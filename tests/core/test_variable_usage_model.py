"""Variable usage bookkeeping copies caller-owned paths."""

from __future__ import annotations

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

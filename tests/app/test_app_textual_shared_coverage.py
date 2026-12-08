# pyright: reportPrivateUsage=false
"""Shared shell helpers: interaction bridge, text narrowing, and target discovery."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest

from sattlint.ui import _app_textual_shared as shared
from tests.helpers.app_textual_support import typed_cfg


def test_bridge_request_propagates_a_submit_failure() -> None:
    requests: list[shared.InteractionRequest] = []

    def _submit(request: shared.InteractionRequest) -> None:
        requests.append(request)
        raise RuntimeError("dialog host is gone")

    bridge = shared.TextualInteractionBridge(submit_request_fn=_submit)

    with pytest.raises(RuntimeError, match="dialog host is gone"):
        bridge.choose_menu_option("Menu", ())

    failure = requests[0].result_future.exception()
    assert isinstance(failure, RuntimeError)
    assert str(failure) == "dialog host is gone"


def test_bridge_request_keeps_a_response_delivered_before_a_submit_failure() -> None:
    requests: list[shared.InteractionRequest] = []

    def _submit(request: shared.InteractionRequest) -> None:
        requests.append(request)
        request.result_future.set_result("2")
        raise RuntimeError("late failure")

    bridge = shared.TextualInteractionBridge(submit_request_fn=_submit)

    with pytest.raises(RuntimeError, match="late failure"):
        bridge.choose_menu_option("Menu", ())

    assert requests[0].result_future.result() == "2"


def test_bridge_async_request_propagates_a_submit_failure() -> None:
    requests: list[shared.InteractionRequest] = []

    def _submit(request: shared.InteractionRequest) -> None:
        requests.append(request)
        raise RuntimeError("dialog host is gone")

    bridge = shared.TextualInteractionBridge(submit_request_fn=_submit)

    async def _run() -> None:
        with pytest.raises(RuntimeError, match="dialog host is gone"):
            await bridge.choose_menu_option_async("Menu", ())

    asyncio.run(_run())

    failure = requests[0].result_future.exception()
    assert isinstance(failure, RuntimeError)
    assert str(failure) == "dialog host is gone"


def test_bridge_async_request_keeps_a_response_delivered_before_a_submit_failure() -> None:
    requests: list[shared.InteractionRequest] = []

    def _submit(request: shared.InteractionRequest) -> None:
        requests.append(request)
        request.result_future.set_result("2")
        raise RuntimeError("late failure")

    bridge = shared.TextualInteractionBridge(submit_request_fn=_submit)

    async def _run() -> None:
        with pytest.raises(RuntimeError, match="late failure"):
            await bridge.prompt_async("Name")

    asyncio.run(_run())

    assert requests[0].result_future.result() == "2"


@pytest.mark.parametrize(
    ("default", "expected"),
    [
        (None, ""),
        ("Enter a path", "Enter a path"),
    ],
)
def test_prompt_returns_the_default_when_the_dialog_is_dismissed(default: str | None, expected: str) -> None:
    def _submit(request: shared.InteractionRequest) -> None:
        request.result_future.set_result(None)

    bridge = shared.TextualInteractionBridge(submit_request_fn=_submit)

    assert bridge.prompt("Name", default) == expected


@pytest.mark.parametrize(
    ("default", "expected"),
    [
        (None, ""),
        ("Enter a path", "Enter a path"),
    ],
)
def test_prompt_async_returns_the_default_when_the_dialog_is_dismissed(default: str | None, expected: str) -> None:
    def _submit(request: shared.InteractionRequest) -> None:
        request.result_future.set_result(None)

    bridge = shared.TextualInteractionBridge(submit_request_fn=_submit)

    async def _run() -> None:
        assert await bridge.prompt_async("Name", default) == expected

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", []),
        ("progress line", ["progress line"]),
        ("two\nlines", ["two\nlines"]),
    ],
)
def test_output_stream_forwards_only_non_empty_writes(text: str, expected: list[str]) -> None:
    emitted: list[str] = []
    stream = shared._TextualOutput(emit_text_fn=emitted.append)

    assert stream.write(text) == len(text)
    assert emitted == expected


@pytest.mark.parametrize(
    ("current_buffer", "typed_key", "option_keys", "expected"),
    [
        # The typed digit could still grow into a longer key, so wait for Enter.
        ("", "2", ("2", "23", "24", "b"), ("2", None)),
        # The buffered digits complete a unique key, so the choice resolves.
        ("2", "3", ("2", "23", "24", "b"), ("", "23")),
        # The buffer misses, but the fresh key is itself an ambiguous prefix.
        ("z", "2", ("2", "23"), ("2", None)),
        # The buffer misses, but the fresh key is an exact key with a longer sibling.
        ("z", "b", ("b", "back"), ("b", None)),
        # The buffer misses and the fresh key resolves on its own.
        ("z", "q", ("q",), ("", "q")),
        # Neither the candidate nor the fresh key matches, so the buffer is kept.
        ("z", "q", ("a", "b"), ("z", None)),
    ],
)
def test_choice_buffer_keeps_typed_keys_until_a_choice_resolves(
    current_buffer: str,
    typed_key: str,
    option_keys: tuple[str, ...],
    expected: tuple[str, str | None],
) -> None:
    assert shared.advance_menu_choice_buffer(current_buffer, typed_key, option_keys) == expected


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (None, ()),
        ("TargetA", ()),
        ([], ()),
        (["", "   ", "TargetA", " TargetB "], ("TargetA", "TargetB")),
    ],
)
def test_list_values_keep_only_non_empty_entries(values: object, expected: tuple[str, ...]) -> None:
    assert shared._stringify_list_values(values) == expected


def test_session_output_log_ignores_empty_text() -> None:
    log_type = shared._SessionOutputLog
    log = log_type(id="session-log")

    log.append_plain_text("")
    log.append_plain_text("first line")

    assert log.text == "first line"


def test_session_output_log_guards_an_unmounted_text_widget() -> None:
    log = shared._SessionOutputLog(id="session-log")

    assert log.selected_text == ""
    log._append_renderable(object())
    assert log._content.plain == ""
    log._flush()
    log._follow = False
    log._scroll_to_end_if_following()


def test_setup_preview_ignores_missing_and_non_directory_roots(tmp_path: Path) -> None:
    library = tmp_path / "library"
    library.mkdir()
    (library / "TargetA.s").write_text("draft")
    file_root = tmp_path / "notes.txt"
    file_root.write_text("not a directory")

    candidates = shared.discover_setup_target_candidates(
        typed_cfg(
            {
                "program_dir": str(tmp_path / "missing-root"),
                "other_lib_dirs": [str(file_root)],
                "ABB_lib_dir": str(library),
                "mode": "draft",
            }
        )
    )

    assert [candidate.name for candidate in candidates] == ["TargetA"]
    assert [path.name for path in candidates[0].files] == ["TargetA.s"]


def test_setup_preview_skips_unreadable_directories_and_unrelated_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    readable = tmp_path / "readable"
    unreadable = tmp_path / "unreadable"
    readable.mkdir()
    unreadable.mkdir()
    (readable / "TargetA.s").write_text("draft")
    (readable / "nested").mkdir()
    (readable / "README.txt").write_text("notes")

    original_iterdir = Path.iterdir

    def _iterdir(self: Path) -> Iterator[Path]:
        if self == unreadable:
            raise PermissionError("permission denied")
        return original_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _iterdir)

    candidates = shared.discover_setup_target_candidates(
        typed_cfg(
            {
                "program_dir": str(readable),
                "other_lib_dirs": [str(unreadable)],
                "ABB_lib_dir": "",
                "mode": "draft",
            }
        )
    )

    assert [candidate.name for candidate in candidates] == ["TargetA"]
    assert [path.name for path in candidates[0].files] == ["TargetA.s"]

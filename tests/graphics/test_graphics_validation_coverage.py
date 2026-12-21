"""Graphics validation outcomes for literal PictureDisplay asset paths.

The cases cover blank names, missing ``scr:`` file names, an existing asset,
and the workspace fallback when a path cannot be resolved on disk.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sattlint.graphics.validation import (
    is_unimplemented_picture_display_asset_path,
    picture_display_asset_candidate_paths,
    validate_graphics_model,
    validate_graphics_text,
)
from sattlint.parser_api import (
    GraphicsModel,
    GraphicsPathRow,
    GraphicsPictureDisplayRecord,
    SourceSpan,
)


def _graphics_text(path_text: str) -> str:
    return (
        '" Syntax version 2.23 "\n'
        " 5\n"
        " None  True  0.00000E+00 0.00000E+00\n"
        "  1.00000E+00 1.00000E+00\n"
        " 0\n"
        " 2\n"
        " None 0  None 0     1\n"
        f"1 0 {path_text}\n"
        " 0\n"
        " None  True\n"
        "t\n"
        "           0\n"
    )


def test_blank_asset_name_has_no_candidates(tmp_path: Path) -> None:
    assert picture_display_asset_candidate_paths(tmp_path / "Root.g", "   ") == ()


def test_blank_path_is_not_an_unimplemented_asset() -> None:
    assert is_unimplemented_picture_display_asset_path("   ") is False


def test_empty_literal_path_is_an_error(tmp_path: Path) -> None:
    record = GraphicsPictureDisplayRecord(
        record_index=1,
        start_line=3,
        end_line=4,
        path_rows=(
            GraphicsPathRow(
                record_index=1,
                index_token="0",
                index_value=0,
                kind="literal",
                raw_text="   ",
                span=SourceSpan(start=0, end=3, line=3, column=2),
            ),
        ),
    )

    result = validate_graphics_model(
        GraphicsModel(picture_display_records=(record,)),
        tmp_path / "Root.g",
    )

    assert [(message.severity, message.message) for message in result.messages] == [
        ("error", "PictureDisplay contains an empty literal path")
    ]


def test_scr_path_without_a_file_name_is_an_error(tmp_path: Path) -> None:
    result = validate_graphics_text(_graphics_text("scr:"), tmp_path / "Root.g")

    (message,) = result.messages
    assert message.severity == "error"
    assert message.message == "PictureDisplay asset path must include a file name after 'scr:'"
    assert message.length == len("scr:")


def test_existing_scr_asset_produces_no_message(tmp_path: Path) -> None:
    program_dir = tmp_path / "Program"
    (program_dir / "scr").mkdir(parents=True)
    (program_dir / "scr" / "logo.png").write_bytes(b"asset")

    result = validate_graphics_text(_graphics_text("scr:logo.png"), program_dir / "Root.g")

    assert result.messages == ()
    (record,) = result.picture_display_records
    assert [row.raw_text for row in record.path_rows] == ["scr:logo.png"]


def test_variable_path_rows_are_not_asset_checked(tmp_path: Path) -> None:
    record = GraphicsPictureDisplayRecord(
        record_index=1,
        start_line=3,
        end_line=4,
        path_rows=(
            GraphicsPathRow(
                record_index=1,
                index_token="0",
                index_value=0,
                kind="variable",
                raw_text="PathVar",
                span=SourceSpan(start=0, end=7, line=3, column=2),
            ),
        ),
    )

    result = validate_graphics_model(GraphicsModel(picture_display_records=(record,)), tmp_path / "Root.g")

    assert result.messages == ()


def test_candidates_survive_a_path_resolution_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail_resolve(_self: Path) -> Path:
        raise OSError("symbolic link loop")

    monkeypatch.setattr(Path, "resolve", _fail_resolve)
    program_dir = tmp_path / "Program"

    candidates = picture_display_asset_candidate_paths(program_dir / "Root.g", "icons/logo.bmp")

    assert set(candidates) == {
        program_dir / "icons/logo.bmp",
        program_dir / "logo.bmp",
        program_dir / "scr/icons/logo.bmp",
        program_dir / "scr/logo.bmp",
    }

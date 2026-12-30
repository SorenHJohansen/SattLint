"""Helper for tests that interact with stdin.

pytest captures stdin by default, replacing ``sys.stdin`` with an object
whose ``fileno()`` raises ``OSError``. Tests that exercise code calling
``sys.stdin.fileno()`` must patch it.

Usage::

    from tests.helpers.stdin_mock import mock_stdin_fileno

    def test_something() -> None:
        with mock_stdin_fileno(0):
            ...  # code that calls sys.stdin.fileno()
"""

from __future__ import annotations

import sys
from contextlib import AbstractContextManager
from unittest.mock import patch


def mock_stdin_fileno(fd: int = 0) -> AbstractContextManager[object]:
    """Patch ``sys.stdin.fileno()`` to return *fd* instead of raising OSError.

    pytest replaces stdin with a capture object whose ``fileno()`` raises
    ``OSError``. Code under test that calls ``sys.stdin.fileno()`` will
    fail unless this is patched.
    """
    return patch.object(sys.stdin, "fileno", return_value=fd)

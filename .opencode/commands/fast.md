---
description: Fast iteration checks for SattLint
---

Run the fast loop for `$ARGUMENTS`.

1. Run only the focused tests for the changed area with
   `python -m pytest <focused paths> -q -x --no-cov`.
2. If UI layout changed, run
   `python -m pytest tests/app/test_app_textual_snapshots.py -q`.
3. Run `ruff check` and `ruff format --check` on changed files only.
4. Run `pyright` on changed files only.
5. Do not run the full suite, full coverage, or `typing_budget.py` unless asked.

Stop at the first failure and report the exact command and output.

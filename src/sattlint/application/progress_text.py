"""Wording for the analysis start line.

The runner partitions the selected analyzers into analyzers that run once per
target and analyzers that run once for the whole configuration. The shell logs
one sentence before the live progress begins. Deriving that sentence from the
same counts the runner reports into the start event keeps the log and the
progress bar from disagreeing.
"""

from __future__ import annotations

__all__ = ["analysis_start_message"]


def _count(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


def analysis_start_message(target_total: int, analyzer_total: int, project_wide_total: int) -> str:
    """Describe the selected analyzers and the scopes they run in.

    ``analyzer_total`` counts the analyzers that run once per target, so the
    number of selected analyzers is ``analyzer_total + project_wide_total``.
    """
    target_total = max(0, target_total)
    analyzer_total = max(0, analyzer_total)
    project_wide_total = max(0, project_wide_total)
    selected_total = analyzer_total + project_wide_total

    sentence = f"Running {_count(selected_total, 'selected analyzer', 'selected analyzers')}"
    if target_total > 0:
        sentence += f" across {_count(target_total, 'target', 'targets')}"

    scopes: list[str] = []
    if analyzer_total > 0:
        scopes.append(f"{analyzer_total} per target")
    if project_wide_total > 0:
        scopes.append(f"{project_wide_total} configuration-wide")
    if scopes:
        sentence += ": " + ", ".join(scopes)
    return f"{sentence}."

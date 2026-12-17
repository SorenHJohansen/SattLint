# pyright: reportPrivateUsage=false

"""Measure the Results view preparation, mount, and findings model.

This is a non-gating developer script. It builds a synthetic run with
configurable size and prints wall-clock timings for the tree preparation, the
UI-thread mount, and the findings model with and without the module index.

Run it with the repository virtual environment:

    .venv/bin/python scripts/benchmark_ui_results.py
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Sequence

from sattlint.application.findings import AnalysisFinding
from sattlint.runs import RunAnalyzerRecord, RunModuleRecord, RunRecord, RunTargetRecord
from sattlint.ui import _app_textual_results as results_module


def _synthetic_record(*, findings: int, modules: int, analyzers: int) -> RunRecord:
    children = tuple(
        RunModuleRecord(
            name=f"Module{index}",
            moduletype_name=f"ModuleType{index}",
            children=tuple(RunModuleRecord(name=f"Child{index}_{child}", kind="FrameModule") for child in range(3)),
        )
        for index in range(modules)
    )
    per_analyzer = max(1, findings // analyzers)
    records: list[RunAnalyzerRecord] = []
    for analyzer_index in range(analyzers):
        start = analyzer_index * per_analyzer
        end = findings if analyzer_index == analyzers - 1 else start + per_analyzer
        found = tuple(
            AnalysisFinding(
                kind=f"kind{number % 5}",
                message=f"message {number}",
                module_path=(
                    "Root",
                    f"Module{number % modules}",
                    f"Child{number % modules}_{number % 3}",
                ),
            )
            for number in range(start, end)
        )
        records.append(
            RunAnalyzerRecord(
                key=f"analyzer{analyzer_index}",
                name=f"Analyzer {analyzer_index}",
                status="completed",
                findings=found,
            )
        )
    return RunRecord(
        run_id="benchmark",
        started_at="s",
        finished_at="f",
        project_tag="Root",
        targets=(
            RunTargetRecord(
                target_name="Root",
                module=RunModuleRecord(name="Lib:Root", kind="SingleModule", children=children),
                analyzers=tuple(records),
            ),
        ),
    )


def _timed(label: str, action: Callable[[], object]) -> object:
    started = time.perf_counter()
    result = action()
    elapsed = time.perf_counter() - started
    print(f"{label}: {elapsed * 1000:.1f} ms")
    return result


def _indexed_selection(
    record: RunRecord,
    prepared: results_module._PreparedNavigation,
) -> results_module._ModuleSelection:
    """A module path that has findings in the prepared index."""
    target = record.targets[0]
    aliases = results_module._module_path_aliases(target, "Root")
    for (_target_key, path), entries in prepared.index.items():
        if any(entry.findings for entry in entries):
            return results_module._ModuleSelection(target, path, aliases)
    raise RuntimeError("the synthetic record has no indexed findings")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--findings", type=int, default=8000)
    parser.add_argument("--modules", type=int, default=400)
    parser.add_argument("--analyzers", type=int, default=12)
    args = parser.parse_args(argv)

    record = _synthetic_record(findings=args.findings, modules=args.modules, analyzers=args.analyzers)
    print(f"synthetic run: {args.findings} findings, {args.modules} modules, {args.analyzers} analyzers")

    prepared = _timed(
        "prepare navigation",
        lambda: results_module._prepare_module_navigation(record, acknowledged=frozenset(), warnings=()),
    )
    if not isinstance(prepared, results_module._PreparedNavigation):
        raise RuntimeError("navigation preparation returned an unexpected type")

    tree = results_module._ResultsTree("")
    _timed("mount prepared navigation", lambda: results_module._mount_prepared_navigation(tree, prepared))

    selection = _indexed_selection(record, prepared)
    indexed = _timed(
        "findings model with index",
        lambda: results_module._build_report_model(
            selection,
            show_empty_analyzers=False,
            index=prepared.index,
        ),
    )
    scanned = _timed(
        "findings model without index",
        lambda: results_module._build_report_model(selection, show_empty_analyzers=False),
    )
    if (
        isinstance(indexed, results_module._ReportModel)
        and isinstance(scanned, results_module._ReportModel)
        and indexed.render() != scanned.render()
    ):
        raise RuntimeError("the indexed and scanned models rendered different text")
    print("indexed and scanned models match")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

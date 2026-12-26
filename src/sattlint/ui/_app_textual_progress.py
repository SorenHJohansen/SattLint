# pyright: reportPrivateUsage=false
# The UI modules share private helpers by design, and the conditional mixin is
# imported by the app module rather than used inside this file.

"""Live analysis progress for the Textual status bar.

The shell receives one typed event per observable analysis step from the
child process. This module turns those events into the status-bar segment:
percentage complete, an estimated time left, the current phase, and elapsed
time. The estimate prefers the durations of the newest stored run that overlaps
the current analyzer selection, converges on the steps observed in this run, and
falls back to the targets that already finished or the current target's
analyzer progress when no history exists.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from textual.css.query import NoMatches, WrongType

from ..application.progress_text import analysis_start_message
from ..core.progress import AnalysisProgressEvent, ProgressPhase
from ..runs import RunSummary, list_runs
from ..utils.terminal_text import sanitize_terminal_label
from ._app_textual_shared import _CompatStatic

if TYPE_CHECKING:
    from textual.visual import VisualType

_STATUS_PROGRESS_SEPARATOR = "  ·  "
_STATUS_PROGRESS_INNER_SEPARATOR = " · "
_STATUS_ESTIMATING_TEXT = "estimating…"
_EMA_ALPHA = 0.5


@dataclass(frozen=True, slots=True)
class _StepDuration:
    """One completed analyzer step, keyed for reuse during the run."""

    analyzer_key: str
    project_wide: bool
    seconds: float


@dataclass(frozen=True, slots=True)
class _AnalysisProgressState:
    """What the status bar knows about the run that is in progress."""

    phase: ProgressPhase
    target_total: int = 0
    analyzer_total: int = 0
    project_wide_total: int = 0
    target_index: int = 0
    target_name: str = ""
    analyzer_index: int = 0
    analyzer_name: str = ""
    project_wide: bool = False
    target_started_at: float = 0.0
    #: When the first configuration-wide step started; zero means unknown.
    project_wide_started_at: float = 0.0
    completed_target_seconds: tuple[float, ...] = ()
    #: The start of the step in flight, and what that step belongs to.
    step_started_at: float = 0.0
    step_analyzer_key: str = ""
    step_project_wide: bool = False
    #: Every completed step in this run, in completion order.
    step_durations: tuple[_StepDuration, ...] = ()
    #: The steps that finished in the current target, for its own estimate.
    target_step_seconds: tuple[float, ...] = ()


@dataclass(frozen=True, slots=True)
class _DurationModel:
    """Prior durations for the open project, keyed for reuse.

    Load and analysis totals are combined per target, because a later run pays
    both. Analyzer values are seconds per key, and the median target total is
    the fallback when a target name is new.
    """

    analyzer_seconds: tuple[tuple[str, float], ...] = ()
    project_analyzer_seconds: tuple[tuple[str, float], ...] = ()
    target_seconds: tuple[tuple[str, float], ...] = ()
    median_target_seconds: float | None = None

    def analyzer_seconds_for(self, key: str) -> float | None:
        for analyzer_key, seconds in self.analyzer_seconds:
            if analyzer_key == key:
                return seconds
        return None

    def target_seconds_for(self, target_name: str) -> float | None:
        for name, seconds in self.target_seconds:
            if name == target_name:
                return seconds
        return None

    def average_analyzer_seconds(self) -> float | None:
        if not self.analyzer_seconds:
            return None
        return sum(seconds for _key, seconds in self.analyzer_seconds) / len(self.analyzer_seconds)

    def average_project_analyzer_seconds(self) -> float | None:
        if not self.project_analyzer_seconds:
            return self.average_analyzer_seconds()
        return sum(seconds for _key, seconds in self.project_analyzer_seconds) / len(self.project_analyzer_seconds)


class _UpdatableWidget(Protocol):
    def update(self, content: VisualType, *, layout: bool = True) -> None: ...


class _ProgressHost(Protocol):
    """The app state and seams the progress helpers read."""

    _busy: bool
    _cancel_requested: bool
    _status_compact: bool
    _status_medium: bool
    _analysis_progress: _AnalysisProgressState | None
    _active_job_started_at: float | None
    _status_progress_rendered: str | None
    _project_path: Path | None
    _analysis_duration_model: _DurationModel | None

    def _active_job_text(self) -> str: ...
    def _active_job_elapsed_text(self) -> str | None: ...
    def _analysis_progress_text(self) -> str: ...
    def _apply_analysis_progress(self, event: AnalysisProgressEvent) -> None: ...
    def _refresh_summary(self) -> None: ...
    def _write_output(self, text: str) -> None: ...
    def _selected_analyzer_keys(self) -> tuple[str, ...]: ...
    def _call_on_ui(
        self,
        callback: Callable[[AnalysisProgressEvent], None],
        event: AnalysisProgressEvent,
    ) -> None: ...
    def query_one(self, selector: str, expect_type: type[_UpdatableWidget]) -> _UpdatableWidget: ...


def _analysis_progress_steps(state: _AnalysisProgressState) -> tuple[int, int]:
    """Completed and total analyzer steps, counting finished targets as whole."""
    total = state.target_total * state.analyzer_total + state.project_wide_total
    completed = len(state.completed_target_seconds) * state.analyzer_total
    if state.phase is ProgressPhase.ANALYZING:
        completed += max(0, state.analyzer_index - 1)
    return max(0, completed), max(0, total)


def _analysis_progress_percent(state: _AnalysisProgressState) -> int | None:
    """Whole-percent completion, held at 99 until the run actually ends."""
    completed, total = _analysis_progress_steps(state)
    if total <= 0:
        return None
    return min(99, (100 * completed) // total)


def _legacy_eta_seconds(
    state: _AnalysisProgressState,
    *,
    now: float,
) -> float | None:
    """The original target estimate, used with no history or observation."""
    completed_targets = len(state.completed_target_seconds)
    remaining_targets = max(0, state.target_total - completed_targets)
    in_target = state.phase in (ProgressPhase.LOADING, ProgressPhase.ANALYZING)
    elapsed_current = max(0.0, now - state.target_started_at) if in_target and state.target_started_at > 0 else 0.0

    if remaining_targets > 0 and state.completed_target_seconds:
        average = sum(state.completed_target_seconds) / len(state.completed_target_seconds)
        return max(0.0, average * remaining_targets - elapsed_current)
    if state.phase is ProgressPhase.TARGET_COMPLETE and remaining_targets <= 0 and state.project_wide_total == 0:
        return 0.0
    if state.phase is ProgressPhase.ANALYZING and state.analyzer_index >= 2:
        if state.analyzer_total <= 0 or elapsed_current <= 0:
            return None
        estimated_scope = elapsed_current * state.analyzer_total / (state.analyzer_index - 1)
        remaining = max(0.0, estimated_scope - elapsed_current)
        remaining += max(0, remaining_targets - 1) * estimated_scope
        return remaining
    return None


def _ema(seed: float, values: Sequence[float]) -> float:
    """An exponential moving average that converges on the current run."""
    result = seed
    for value in values:
        result = _EMA_ALPHA * value + (1.0 - _EMA_ALPHA) * result
    return result


def _project_wide_observed_seconds(state: _AnalysisProgressState) -> tuple[float, ...]:
    return tuple(duration.seconds for duration in state.step_durations if duration.project_wide)


def _configuration_wide_eta_seconds(
    state: _AnalysisProgressState,
    *,
    now: float,
    run_started_at: float,
    duration_model: _DurationModel | None,
) -> float | None:
    """Estimate the configuration-wide phase from that phase alone."""
    completed_steps = max(0, state.analyzer_index - 1)
    remaining_steps = max(0, state.project_wide_total - completed_steps)
    if remaining_steps <= 0:
        return 0.0
    phase_started_at = state.project_wide_started_at or run_started_at
    phase_elapsed = max(0.0, now - phase_started_at)
    prior_step = duration_model.average_project_analyzer_seconds() if duration_model is not None else None
    observed = _project_wide_observed_seconds(state)
    if observed:
        per_step = _ema(prior_step if prior_step is not None else observed[0], observed)
        return max(0.0, per_step * remaining_steps)
    if completed_steps <= 0:
        if prior_step is None:
            return None
        return max(0.0, prior_step * remaining_steps - phase_elapsed)
    if phase_elapsed <= 0:
        return None
    estimated_scope = phase_elapsed * state.project_wide_total / completed_steps
    return max(0.0, estimated_scope - phase_elapsed)


def _current_target_eta(
    state: _AnalysisProgressState,
    *,
    now: float,
    prior_total: float | None,
    per_step: float | None,
    median_target: float | None,
    completed_average: float | None,
) -> tuple[float, float] | None:
    """The current target's remaining and total estimate, or ``None``."""
    if state.phase not in (ProgressPhase.LOADING, ProgressPhase.ANALYZING):
        return None
    elapsed_current = max(0.0, now - state.target_started_at) if state.target_started_at > 0 else 0.0
    if state.phase is ProgressPhase.LOADING:
        prior_loading_total = prior_total
        if prior_loading_total is None:
            prior_loading_total = median_target
        if prior_loading_total is None:
            prior_loading_total = completed_average
        if prior_loading_total is None:
            return None
        return max(0.0, prior_loading_total - elapsed_current), prior_loading_total
    remaining_steps = max(0, state.analyzer_total - max(0, state.analyzer_index - 1))
    if per_step is not None:
        current_total = per_step * state.analyzer_total
        if state.target_step_seconds:
            return max(0.0, per_step * remaining_steps), current_total
        return max(0.0, current_total - elapsed_current), current_total
    if prior_total is not None:
        return max(0.0, prior_total - elapsed_current), prior_total
    if remaining_steps <= 0:
        return 0.0, elapsed_current
    return None


def _target_eta_seconds(
    state: _AnalysisProgressState,
    *,
    now: float,
    duration_model: _DurationModel | None,
) -> float | None:
    """Estimate targets from prior durations and the steps already observed."""
    completed_average = (
        sum(state.completed_target_seconds) / len(state.completed_target_seconds)
        if state.completed_target_seconds
        else None
    )
    remaining_targets = max(0, state.target_total - len(state.completed_target_seconds))
    in_target = state.phase in (ProgressPhase.LOADING, ProgressPhase.ANALYZING)
    future_targets = max(0, remaining_targets - (1 if in_target else 0))

    prior_total = duration_model.target_seconds_for(state.target_name) if duration_model is not None else None
    prior_step: float | None = None
    if prior_total is not None and state.analyzer_total > 0:
        prior_step = prior_total / state.analyzer_total
    elif duration_model is not None:
        prior_step = duration_model.average_analyzer_seconds()
    per_step = prior_step
    if state.target_step_seconds:
        seed = per_step if per_step is not None else state.target_step_seconds[0]
        per_step = _ema(seed, state.target_step_seconds)

    default_target = duration_model.median_target_seconds if duration_model is not None else None
    current = _current_target_eta(
        state,
        now=now,
        prior_total=prior_total,
        per_step=per_step,
        median_target=default_target,
        completed_average=completed_average,
    )
    if in_target and current is None:
        return None
    current_remaining, current_total = current if current is not None else (0.0, None)

    if default_target is None:
        default_target = completed_average
    if default_target is None:
        default_target = current_total
    if future_targets > 0:
        if default_target is None:
            return None
        current_remaining += default_target * future_targets

    if state.project_wide_total > 0:
        prior_wide_step = duration_model.average_project_analyzer_seconds() if duration_model is not None else None
        if prior_wide_step is not None:
            current_remaining += prior_wide_step * state.project_wide_total
    return max(0.0, current_remaining)


def _analysis_eta_seconds(
    state: _AnalysisProgressState,
    *,
    now: float,
    run_started_at: float,
    duration_model: _DurationModel | None = None,
) -> float | None:
    """Rough seconds left, or ``None`` while there is not enough history."""
    if state.project_wide:
        return _configuration_wide_eta_seconds(
            state,
            now=now,
            run_started_at=run_started_at,
            duration_model=duration_model,
        )
    if duration_model is None and not state.target_step_seconds:
        return _legacy_eta_seconds(state, now=now)
    return _target_eta_seconds(state, now=now, duration_model=duration_model)


def _estimate_is_reliable(state: _AnalysisProgressState, duration_model: _DurationModel | None) -> bool:
    """Whether the estimate rests on history or on observed steps."""
    return duration_model is not None or bool(state.target_step_seconds) or bool(state.completed_target_seconds)


def _estimating_text(state: _AnalysisProgressState) -> str:
    """The step position while no estimate can be formed yet."""
    if state.project_wide and state.project_wide_total > 0:
        return f"{_STATUS_ESTIMATING_TEXT} step {state.analyzer_index}/{state.project_wide_total}"
    if not state.project_wide and state.analyzer_total > 0:
        position = max(1, state.analyzer_index)
        return f"{_STATUS_ESTIMATING_TEXT} step {position}/{state.analyzer_total}"
    return _STATUS_ESTIMATING_TEXT


def _format_duration_seconds(seconds: float) -> str:
    total_seconds = max(0, int(seconds))
    minutes, seconds_part = divmod(total_seconds, 60)
    hours, minutes_part = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes_part:02d}:{seconds_part:02d}"
    return f"{minutes}:{seconds_part:02d}"


def _format_human_duration(seconds: float) -> str:
    """A short duration phrase for status text.

    Distinct from :func:`_format_duration_seconds`, which keeps the elapsed
    clock shape used by the progress segment and its tests.
    """
    total_seconds = max(0, int(seconds))
    if total_seconds < 60:
        return "under a minute"
    total_minutes, _ = divmod(total_seconds, 60)
    hours, minutes = divmod(total_minutes, 60)
    if hours:
        return f"{hours} h {minutes:02d} min"
    return f"{minutes} min"


def _eta_phrase(seconds: float) -> str:
    """The short estimate phrase, without a tilde on the sub-minute case."""
    if seconds < 60:
        return "under a minute"
    return f"~{_format_human_duration(seconds)}"


def _format_clock_time(timestamp: float) -> str:
    """The local wall-clock time an estimate lands on."""
    return time.strftime("%H:%M", time.localtime(timestamp))


def _duration_model_from_summaries(
    summaries: Sequence[RunSummary],
    selected_keys: Sequence[str],
) -> _DurationModel | None:
    """Prior durations from the newest stored run that overlaps the selection.

    An exact analyzer selection is preferred. A run that overlaps but does not
    match is still useful; the missing analyzer keys are filled from older
    overlapping runs so the whole current selection has a prior.
    """
    wanted = frozenset(key for key in selected_keys if key)
    if not wanted:
        return None
    overlapping = [summary for summary in summaries if wanted & set(summary.timings.selected_analyzers)]
    if not overlapping:
        return None
    chosen = next(
        (summary for summary in overlapping if set(summary.timings.selected_analyzers) == set(wanted)),
        overlapping[0],
    )
    analyzer_seconds: dict[str, float] = {}
    project_analyzer_seconds: dict[str, float] = {}
    ordered_sources = [chosen, *(summary for summary in overlapping if summary is not chosen)]
    for summary in ordered_sources:
        for key, duration_ms in summary.timings.analyzer_ms.items():
            if key in wanted and key not in analyzer_seconds:
                analyzer_seconds[key] = duration_ms / 1000.0
        for key, duration_ms in summary.timings.project_analyzer_ms.items():
            if key in wanted and key not in project_analyzer_seconds:
                project_analyzer_seconds[key] = duration_ms / 1000.0
    target_seconds: dict[str, float] = {}
    for target_name, analysis_ms in chosen.timings.target_total_ms.items():
        load_ms = chosen.timings.target_load_ms.get(target_name, 0.0)
        target_seconds[target_name] = (analysis_ms + load_ms) / 1000.0
    median_target = float(statistics.median(target_seconds.values())) if target_seconds else None
    return _DurationModel(
        analyzer_seconds=tuple(analyzer_seconds.items()),
        project_analyzer_seconds=tuple(project_analyzer_seconds.items()),
        target_seconds=tuple(target_seconds.items()),
        median_target_seconds=median_target,
    )


def _load_analysis_duration_model(
    project_path: str,
    selected_keys: Sequence[str],
) -> _DurationModel | None:
    """Load prior run durations without touching UI state.

    Runs on a background thread during project open; the UI applies the result
    only when its project generation token is still current.
    """
    if not project_path or not selected_keys:
        return None
    return _duration_model_from_summaries(
        list_runs(project_path=project_path),
        selected_keys,
    )


def _refresh_analysis_duration_model(self: _ProgressHost) -> None:
    """Rebuild the prior-duration model for the open project and selection."""
    project_path = "" if self._project_path is None else str(self._project_path)
    selected_keys = self._selected_analyzer_keys()
    self._analysis_duration_model = _load_analysis_duration_model(project_path, selected_keys)


def _analysis_phase_text(state: _AnalysisProgressState) -> str:
    target_name = sanitize_terminal_label(state.target_name)
    analyzer_name = sanitize_terminal_label(state.analyzer_name)
    if state.phase is ProgressPhase.LOADING:
        return f"Loading target {state.target_index}/{state.target_total} {target_name}".strip()
    if state.phase is ProgressPhase.ANALYZING:
        if state.project_wide:
            position = f"Configuration-wide {state.analyzer_index}/{state.project_wide_total}".strip()
            return f"{position} {analyzer_name}".strip()
        observation = f"Target {state.target_index}/{state.target_total} {target_name}".strip()
        analyzer = f"analyzer {state.analyzer_index}/{state.analyzer_total}".strip()
        if analyzer_name:
            analyzer = f"{analyzer} {analyzer_name}"
        return _STATUS_PROGRESS_INNER_SEPARATOR.join((observation, analyzer))
    if state.phase is ProgressPhase.TARGET_COMPLETE:
        return f"Completed target {state.target_index}/{state.target_total} {target_name}".strip()
    return "Starting analysis"


def _analysis_progress_text(self: _ProgressHost) -> str:  # noqa: PLR0915
    if not self._busy:
        return ""
    compact = bool(getattr(self, "_status_compact", False))
    medium = bool(getattr(self, "_status_medium", False))
    cancelling = bool(getattr(self, "_cancel_requested", False))
    if compact:
        separator = " "
    elif medium:
        separator = _STATUS_PROGRESS_INNER_SEPARATOR
    else:
        separator = _STATUS_PROGRESS_SEPARATOR
    state = getattr(self, "_analysis_progress", None)
    if state is None:
        label = self._active_job_text()
        parts = [f"Running: {label}"] if label else []
        elapsed = self._active_job_elapsed_text()
        if elapsed is not None:
            parts.append(elapsed if compact else f"{elapsed} elapsed")
        if cancelling:
            parts.insert(0, "Cancelling")
        return separator.join(parts)

    now = time.monotonic()
    run_started_at = getattr(self, "_active_job_started_at", None) or now
    duration_model = self._analysis_duration_model
    completed, total = _analysis_progress_steps(state)
    percent = _analysis_progress_percent(state)
    eta = _analysis_eta_seconds(state, now=now, run_started_at=run_started_at, duration_model=duration_model)
    if compact:
        compact_parts: list[str] = []
        if cancelling:
            compact_parts.append("Cancelling")
        if percent is not None:
            compact_parts.append(f"{percent}%")
        if total > 0:
            compact_parts.append(f"{completed}/{total}")
        compact_parts.append("estimating" if eta is None else _eta_phrase(eta))
        return separator.join(compact_parts)

    if medium:
        medium_parts: list[str] = []
        if cancelling:
            medium_parts.append("Cancelling")
        if percent is not None:
            medium_parts.append(f"{percent}%")
        medium_parts.append("estimating" if eta is None else f"{_eta_phrase(eta)} left")
        if state.project_wide:
            medium_parts.append(f"Configuration-wide {state.analyzer_index}/{state.project_wide_total}")
        else:
            medium_parts.append(f"Target {state.target_index}/{state.target_total}")
            medium_parts.append(f"analyzer {state.analyzer_index}/{state.analyzer_total}")
        medium_parts.append(f"{_format_duration_seconds(now - run_started_at)} elapsed")
        return separator.join(medium_parts)

    parts: list[str] = []
    if cancelling:
        parts.append("Cancelling")
    if percent is not None:
        parts.append(f"{percent}%")
    if eta is None:
        parts.append(_estimating_text(state))
    else:
        parts.append(f"{_eta_phrase(eta)} left")
    parts.append(_analysis_phase_text(state))
    parts.append(f"{_format_duration_seconds(now - run_started_at)} elapsed")
    if eta is not None and _estimate_is_reliable(state, duration_model):
        parts.append(f"done about {_format_clock_time(time.time() + eta)}")
    return _STATUS_PROGRESS_SEPARATOR.join(parts)


def _apply_analysis_progress(self: _ProgressHost, event: AnalysisProgressEvent) -> None:
    """Merge one worker-thread event into the UI state on the UI thread."""
    now = time.monotonic()
    current: _AnalysisProgressState | None = getattr(self, "_analysis_progress", None)
    starting = event.phase is ProgressPhase.START
    if current is None or starting:
        self._analysis_progress = _AnalysisProgressState(
            phase=event.phase,
            target_total=event.target_total,
            analyzer_total=event.analyzer_total,
            project_wide_total=event.project_wide_total,
            target_index=event.target_index,
            target_name=event.target_name,
            analyzer_index=event.analyzer_index,
            analyzer_name=event.analyzer_name,
            project_wide=event.project_wide,
        )
        if starting:
            self._write_output(
                analysis_start_message(event.target_total, event.analyzer_total, event.project_wide_total)
            )
    elif event.phase is ProgressPhase.LOADING:
        self._analysis_progress = replace(
            current,
            phase=event.phase,
            target_total=event.target_total or current.target_total,
            analyzer_total=event.analyzer_total or current.analyzer_total,
            project_wide_total=event.project_wide_total or current.project_wide_total,
            target_index=event.target_index,
            target_name=event.target_name,
            analyzer_index=0,
            analyzer_name="",
            project_wide=False,
            target_started_at=now,
            step_started_at=0.0,
            step_analyzer_key="",
            step_project_wide=False,
            target_step_seconds=(),
        )
    elif event.phase is ProgressPhase.ANALYZING:
        step_changed = (
            current.phase is not ProgressPhase.ANALYZING
            or current.analyzer_index != event.analyzer_index
            or current.project_wide != event.project_wide
            or current.step_analyzer_key != event.analyzer_key
        )
        step_durations = current.step_durations
        target_step_seconds = current.target_step_seconds
        if step_changed and current.phase is ProgressPhase.ANALYZING and current.step_started_at > 0:
            completed_step = _StepDuration(
                analyzer_key=current.step_analyzer_key,
                project_wide=current.step_project_wide,
                seconds=max(0.0, now - current.step_started_at),
            )
            step_durations = (*step_durations, completed_step)
            if not completed_step.project_wide:
                target_step_seconds = (*target_step_seconds, completed_step.seconds)
        project_wide_started_at = current.project_wide_started_at
        if event.project_wide and project_wide_started_at <= 0:
            project_wide_started_at = now
        self._analysis_progress = replace(
            current,
            phase=event.phase,
            target_total=event.target_total or current.target_total,
            analyzer_total=event.analyzer_total or current.analyzer_total,
            project_wide_total=event.project_wide_total or current.project_wide_total,
            analyzer_index=event.analyzer_index,
            analyzer_name=event.analyzer_name,
            project_wide=event.project_wide,
            target_started_at=current.target_started_at or (0.0 if event.project_wide else now),
            project_wide_started_at=project_wide_started_at,
            step_started_at=now if step_changed else current.step_started_at,
            step_analyzer_key=event.analyzer_key,
            step_project_wide=event.project_wide,
            step_durations=step_durations,
            target_step_seconds=target_step_seconds,
        )
    else:
        completed = current.completed_target_seconds
        if (
            current.target_started_at > 0
            and current.phase in (ProgressPhase.LOADING, ProgressPhase.ANALYZING)
            and not current.project_wide
        ):
            completed = (*completed, max(0.0, now - current.target_started_at))
        step_durations = current.step_durations
        target_step_seconds = current.target_step_seconds
        if current.phase is ProgressPhase.ANALYZING and current.step_started_at > 0:
            final_step = _StepDuration(
                analyzer_key=current.step_analyzer_key,
                project_wide=current.step_project_wide,
                seconds=max(0.0, now - current.step_started_at),
            )
            step_durations = (*step_durations, final_step)
            if not final_step.project_wide:
                target_step_seconds = (*target_step_seconds, final_step.seconds)
        self._analysis_progress = replace(
            current,
            phase=event.phase,
            target_total=event.target_total or current.target_total,
            target_index=event.target_index or current.target_index,
            target_name=event.target_name or current.target_name,
            analyzer_index=0,
            analyzer_name="",
            project_wide=False,
            completed_target_seconds=completed,
            step_started_at=0.0,
            step_analyzer_key="",
            step_project_wide=False,
            step_durations=step_durations,
            target_step_seconds=target_step_seconds,
        )
    self._refresh_summary()


def _reset_analysis_progress(self: _ProgressHost) -> None:
    self._analysis_progress = None


def _receive_analysis_progress(self: _ProgressHost, event: AnalysisProgressEvent) -> None:
    """Worker-thread entry point: marshal the event onto the UI thread."""
    self._call_on_ui(self._apply_analysis_progress, event)


def _refresh_status_progress(self: _ProgressHost) -> None:
    try:
        widget = self.query_one("#status-progress", _CompatStatic)
    except (NoMatches, WrongType):
        return
    text = self._analysis_progress_text()
    # The spinner ticks ten times a second; the text usually changes once per
    # second, so skip the widget refresh when nothing visible changed.
    if text == getattr(self, "_status_progress_rendered", None):
        return
    self._status_progress_rendered = text
    widget.update(text)


class _TextualProgressMixin:
    """Renders live analysis progress into the shell's status bar."""

    #: Prior durations for the open project; the app refreshes it on open and
    #: after a run. ``None`` keeps the estimate on the live run alone.
    _analysis_duration_model: _DurationModel | None = None

    _analysis_progress_text = _analysis_progress_text
    _apply_analysis_progress = _apply_analysis_progress
    _reset_analysis_progress = _reset_analysis_progress
    _receive_analysis_progress = _receive_analysis_progress
    _refresh_analysis_duration_model = _refresh_analysis_duration_model
    _refresh_status_progress = _refresh_status_progress


__all__ = ["_TextualProgressMixin"]

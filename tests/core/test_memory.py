# pyright: reportPrivateUsage=false
"""The sampled memory release that replaces a collection at every target."""

from __future__ import annotations

import gc
import io
import sys
from collections.abc import Callable, Iterator

import pytest

from sattlint.core import memory as memory_module
from sattlint.core.memory import (
    DEFAULT_GROWTH_THRESHOLD_BYTES,
    DEFAULT_SAMPLE_INTERVAL,
    MemoryReleaseSampler,
    current_rss_bytes,
    release_unused_memory,
)


def _reader(values: Iterator[int | None]) -> Callable[[], int | None]:
    def read() -> int | None:
        return next(values)

    return read


def test_release_collects_cycles_and_trims_the_allocator(monkeypatch: pytest.MonkeyPatch) -> None:
    collected: list[int] = []
    trimmed: list[int] = []

    def collect() -> int:
        collected.append(1)
        return 0

    def trim(pad: int) -> int:
        trimmed.append(pad)
        return 1

    monkeypatch.setattr(memory_module.gc, "collect", collect)
    monkeypatch.setattr(memory_module, "_malloc_trim_fn", lambda: trim)

    release_unused_memory()

    assert collected == [1]
    assert trimmed == [0]


def test_release_without_malloc_trim_still_collects(monkeypatch: pytest.MonkeyPatch) -> None:
    collected: list[int] = []
    monkeypatch.setattr(memory_module.gc, "collect", lambda: collected.append(1) or 0)
    monkeypatch.setattr(memory_module, "_malloc_trim_fn", lambda: None)

    release_unused_memory()

    assert collected == [1]


def test_release_actually_runs_a_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real primitive is the standard library call, not a stand-in."""
    calls: list[int] = []
    real_collect = gc.collect

    def counting_collect() -> int:
        calls.append(1)
        return real_collect()

    monkeypatch.setattr(memory_module.gc, "collect", counting_collect)
    monkeypatch.setattr(memory_module, "_malloc_trim_fn", lambda: None)

    release_unused_memory()

    assert calls == [1]


def test_malloc_trim_resolution_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory_module, "_trim_resolved", False)
    monkeypatch.setattr(memory_module, "_trim_function", None)
    first = memory_module._malloc_trim_fn()

    second = memory_module._malloc_trim_fn()

    assert second is first
    if sys.platform.startswith("linux"):
        assert first is not None
    else:
        assert first is None


def test_malloc_trim_resolution_failure_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(_name: str, **_kwargs: object) -> object:
        raise OSError("no libc here")

    monkeypatch.setattr(memory_module, "_trim_resolved", False)
    monkeypatch.setattr(memory_module, "_trim_function", None)
    monkeypatch.setattr(memory_module.ctypes, "CDLL", unavailable)

    assert (memory_module._malloc_trim_fn()) is None


def test_page_size_falls_back_without_sysconf(monkeypatch: pytest.MonkeyPatch) -> None:
    # ``os.sysconf`` is absent from the Windows typeshed and module, so the
    # attribute is created for the test where the platform does not have it.
    monkeypatch.setattr(memory_module.os, "sysconf", None, raising=False)

    assert memory_module._page_size() == 4096


def test_page_size_falls_back_when_sysconf_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing(_name: str) -> int:
        raise OSError("unsupported name")

    monkeypatch.setattr(memory_module.os, "sysconf", failing, raising=False)

    assert memory_module._page_size() == 4096


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux exposes /proc/self/statm")
def test_current_rss_is_unknown_when_statm_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable(*_args: object, **_kwargs: object) -> object:
        raise OSError("no proc")

    monkeypatch.setattr(memory_module, "open", unreadable, raising=False)

    assert current_rss_bytes() is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux exposes /proc/self/statm")
def test_current_rss_is_unknown_when_statm_is_malformed(monkeypatch: pytest.MonkeyPatch) -> None:
    def malformed(*_args: object, **_kwargs: object) -> io.StringIO:
        return io.StringIO("1\n")

    monkeypatch.setattr(memory_module, "open", malformed, raising=False)

    assert current_rss_bytes() is None


def test_sampler_counts_targets_before_it_looks(monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[int] = []

    def read() -> int:
        reads.append(1)
        return 0

    monkeypatch.setattr(memory_module, "current_rss_bytes", read)
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: pytest.fail("released too early"))
    sampler = MemoryReleaseSampler(sample_interval=3)

    assert [sampler.release_if_grown() for _ in range(2)] == [False, False]
    assert reads == []
    # The third boundary is the first sample, and a first sample only records
    # the footprint the run started from.
    assert sampler.release_if_grown() is False
    assert reads == [1]


def test_first_sample_records_the_footprint_without_releasing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory_module, "current_rss_bytes", _reader(iter([50_000_000])))
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: pytest.fail("first sample released"))

    sampler = MemoryReleaseSampler(sample_interval=1)

    assert sampler.release_if_grown() is False


def test_growth_past_the_threshold_releases_once(monkeypatch: pytest.MonkeyPatch) -> None:
    releases: list[int] = []
    # Baseline, then growth past the threshold, then the post-release read.
    monkeypatch.setattr(
        memory_module,
        "current_rss_bytes",
        _reader(iter([50_000_000, 50_000_000 + 8_000_000, 40_000_000, 40_000_000, 40_000_000])),
    )
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: releases.append(1))

    sampler = MemoryReleaseSampler(sample_interval=1, growth_threshold_bytes=4_000_000)

    assert sampler.release_if_grown() is False  # baseline
    assert sampler.release_if_grown() is True
    assert sampler.release_if_grown() is False
    assert releases == [1]


def test_growth_below_the_threshold_does_not_release(monkeypatch: pytest.MonkeyPatch) -> None:
    releases: list[int] = []
    monkeypatch.setattr(
        memory_module,
        "current_rss_bytes",
        _reader(iter([50_000_000, 50_000_001, 50_000_002])),
    )
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: releases.append(1))

    sampler = MemoryReleaseSampler(sample_interval=1, growth_threshold_bytes=4_000_000)

    assert [sampler.release_if_grown() for _ in range(3)] == [False, False, False]
    assert releases == []


def test_the_post_release_footprint_is_the_next_baseline(monkeypatch: pytest.MonkeyPatch) -> None:
    """A release that returns heap must not make the next sample look like growth."""
    releases: list[int] = []
    monkeypatch.setattr(
        memory_module,
        "current_rss_bytes",
        _reader(iter([50_000_000, 60_000_000, 30_000_000, 30_000_000, 30_000_000, 30_000_000, 30_000_000])),
    )
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: releases.append(1))

    sampler = MemoryReleaseSampler(sample_interval=1, growth_threshold_bytes=4_000_000)

    decisions = [sampler.release_if_grown() for _ in range(6)]

    assert decisions == [False, True, False, False, False, False]
    assert releases == [1]


def test_unknown_rss_never_releases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory_module, "current_rss_bytes", _reader(iter([None, None, None])))
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: pytest.fail("released without a measurement"))

    sampler = MemoryReleaseSampler(sample_interval=1)

    assert [sampler.release_if_grown() for _ in range(3)] == [False, False, False]


def test_a_release_whose_measurement_disappears_is_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    """The post-release read is allowed to fail; the next sample starts over."""
    releases: list[int] = []
    monkeypatch.setattr(
        memory_module,
        "current_rss_bytes",
        _reader(iter([50_000_000, 60_000_000, None, 10_000_000, 10_000_000, 10_000_000])),
    )
    monkeypatch.setattr(memory_module, "release_unused_memory", lambda: releases.append(1))

    sampler = MemoryReleaseSampler(sample_interval=1, growth_threshold_bytes=4_000_000)

    assert [sampler.release_if_grown() for _ in range(5)] == [False, True, False, False, False]
    assert releases == [1]


def test_sample_interval_must_be_positive() -> None:
    with pytest.raises(ValueError, match="sample_interval"):
        MemoryReleaseSampler(sample_interval=0)


def test_growth_threshold_must_be_positive() -> None:
    with pytest.raises(ValueError, match="growth_threshold_bytes"):
        MemoryReleaseSampler(growth_threshold_bytes=0)


def test_defaults_keep_the_release_infrequent() -> None:
    sampler = MemoryReleaseSampler()

    assert sampler.sample_interval == DEFAULT_SAMPLE_INTERVAL
    assert sampler.growth_threshold_bytes == DEFAULT_GROWTH_THRESHOLD_BYTES
    # The measurement behind this module: a per-target release cost about 1.6
    # times a cold run at 100 targets and returned no measurable RSS. A default
    # that samples at every few targets would reintroduce that cost.
    assert DEFAULT_SAMPLE_INTERVAL >= 8


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux exposes /proc/self/statm")
def test_current_rss_reports_a_positive_value_on_linux() -> None:
    rss = current_rss_bytes()

    assert rss is not None
    assert rss > 0


@pytest.mark.skipif(sys.platform.startswith("linux"), reason="Off-Linux platforms have no statm")
def test_current_rss_is_unknown_where_it_cannot_be_read() -> None:
    assert current_rss_bytes() is None

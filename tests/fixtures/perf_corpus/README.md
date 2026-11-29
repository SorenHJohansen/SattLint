# Performance Corpus

Synthetic SattLine project for wall-clock and resident-memory measurements. It
is checked in so a measurement starts from identical source and needs no
generation step. The pytest suite does not parametrize over this tree; focused
regression tests load the latching units directly.

## Shape

Five library roots plus the program root. There are nine analyzer targets: the
six line programs and three branch-heavy latching units. The programs pull the
libraries through `.l` dependency sidecars, so the loader discovers, resolves,
parses, and indexes the whole closure. The latching units are direct targets, so
the `variables` analyzer runs on the same branch shapes real library analysis
does.

| Root | Kind | Units | Role |
| --- | --- | --- | --- |
| `programs/` | program | 6 | Analyzed targets, `Line01` through `Line06`. |
| `shared/` | library | 10 | Primitive module types and records. |
| `process/` | library | 24 | Field devices, depends on `shared`. |
| `controls/` | library | 20 | Control and sequence types, depends on `process` and `shared`. |
| `machines/` | library | 12 | Machine assemblies, depends on `controls`, `process`, and `shared`. |
| `latching/` | library | 3 | Sequential, SFC, and record-field latch shapes, analyzed directly. |

About 231 KB of source across 9078 lines. Every consuming unit has a sidecar
next to it that lists the units it instantiates, so the dependency graph is
explicit and removing a sidecar breaks the load.

The latching units pin the shapes that exposed unbounded boolean path growth:
`SequentialLatch` has 65 sequential IF/ELSE statements, `SequenceLatch` has SFC
alternatives and parallel branches around a branch-heavy step, and
`RecordLatch` writes boolean record fields through branches. All three keep a
real latch after the frontier cap. `tests/analyzers/state_integrity/test_reset_contamination_fixture.py`
loads them directly and asserts that the latch survives.

The project file enables the same analyzer set the benchmark harness uses, so a
run covers parsing, project loading, semantic indexing, and the analyzer
pipeline. The benchmark analyzes this project and gates its peak RSS, wall time,
and each analyzer's share of analyzer time. Names are generic and the content is
synthetic; no production or third-party source is included.

## Measure

Cold run with peak resident memory reported by `time`:

```bash
/usr/bin/time -v .venv/bin/python -m sattlint analyze \
  --project tests/fixtures/perf_corpus/perf_corpus.slproj \
  --no-save --no-cache --fail-on none --quiet > /dev/null
```

The `Maximum resident set size` line is the peak RSS in kilobytes. Drop
`--no-cache` for a warm run in the same tree. For comparable numbers, point
`HOME` and `XDG_CACHE_HOME` at fresh temporary directories so the user
configuration and cache stay out of the measurement.

`--no-save` keeps the run out of run history. Use `--format json` instead of
`--quiet` when you need the finding breakdown.

The six program targets report a small number of findings. The latching units
are also correctness targets: the focused fixture test asserts that a real latch
survives the frontier cap. Finding counts are not pinned elsewhere, because
analyzer behavior is allowed to change.

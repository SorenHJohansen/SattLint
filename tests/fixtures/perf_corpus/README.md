# Performance Corpus

Synthetic SattLine project for wall-clock and resident-memory measurements. It
is checked in so a measurement starts from identical source and needs no
generation step. The pytest suite does not parametrize over this tree; the
benchmark harness measures the checked-in projects directly, and the generated
parametric closure fixture lives under `bench/generate_project.py` with tests
under `tests/bench/`.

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

The branch-heavy units pin shapes that once exposed unbounded boolean path
growth: `SequentialLatch` has 65 sequential IF/ELSE statements, `SequenceLatch`
has SFC alternatives and parallel branches around a branch-heavy step, and
`RecordLatch` writes boolean record fields through branches. They remain in the
performance corpus because they exercise the reset-path frontier, even though
the latch finding rule was retired.

The project file enables the same analyzer set the benchmark harness uses, so a
run covers parsing, project loading, semantic indexing, and the analyzer
pipeline. The benchmark analyzes this project and gates its peak RSS, wall time,
and each analyzer's share of analyzer time. Names are generic and the content is
synthetic; no production or third-party source is included.

`library_targets.slproj` is a second project on the same tree. It configures
only the three branch-heavy library units, so a run measures a library target
without the programs. The benchmark runs it cold and warm and gates each run at
256 MB peak RSS and 30 seconds, because a library target can carry a much larger
branch frontier than a program and its complete cost was previously unmeasured.
The measured cold run peaks near 63 MB and finishes in about 2 seconds; the warm
run peaks near 45 MB and finishes in about half a second.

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

Bare `time` is not installed everywhere. The benchmark harness reads
`VmHWM` from `/proc/<pid>/status` and measures both project files in a fresh
`HOME` and XDG tree, once cold and once warm:

```bash
.venv/bin/python -m bench.run_benchmark --repeats 1 --json-out /tmp/benchmark.json
```

The `fixture` and `library_fixture` sections of that JSON record the peak and
wall time for each measured run.

`--no-save` keeps the run out of run history. Use `--format json` instead of
`--quiet` when you need the finding breakdown.

The six program targets report a small number of findings. The benchmark's
fixture correctness gate pins per-kind finding floors for both committed
projects, so an analyzer that stops reporting on the branch-heavy shapes fails
the benchmark before ratios are considered. Finding counts are not pinned
elsewhere, because analyzer behavior is allowed to change.

## Benchmark modes and generated shapes

`python -m bench.run_benchmark` also measures generated projects with explicit
cache states: `cold`, report-warm `warm`, parser-cache-warm `no_cache`,
parser-cache-warm `refresh_ast`, persisted `saved`, and one-unit `edit`. The default
scenarios include a parametric layered closure project with repeated module-type
instances, nested types, and repeated plus field-prefixed parameter mappings.
Result JSON records structural counts, per-mode peak RSS, and cache entries and
payload bytes. Use `--update-analyzer-budget` after intentionally retiming the
checked-in fixture or changing analyzer performance shares.

The default structural fixture is generated at runtime and runs as part of
every benchmark CI job:

```bash
python -m bench.run_benchmark --repeats 1 --json-out /tmp/benchmark-structural.json
```

Its default shape produces 600 module-type definitions, 600 record
definitions, 4,800 concrete contexts, 14,400 mapping links, 1,800 unique
mapping links, and 2 graphics companions. It gates structure floors, analyze
peak RSS and wall time, `inspect modules` and `inspect mappings` ceilings, and
a startup cache-readiness probe that must not eagerly load targets.

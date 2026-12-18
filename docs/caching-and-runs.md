# Caching and Runs

SattLint stores parsed projects, analyzer reports, run history, and profile
events under the platform cache directory. Every stored artifact is an
optimization or a convenience: analysis still works when the directory is
unavailable.

## Cache location

| Platform | Cache root |
| --- | --- |
| Linux | `$XDG_CACHE_HOME/sattlint`, or `~/.cache/sattlint` |
| Windows | `%APPDATA%\sattlint\cache` |

The directory is created on demand. Nothing is read from or migrated out of an
older cache location.

## Two caches

```mermaid
flowchart LR
    Config["Configuration"] --> ProjectKey["Project cache key"]
    ProjectKey --> AST["AST cache: parsed project graph"]
    ProjectKey --> ReportKey["Analyzer report key"]
    ReportKey --> Report["Analysis report cache: one report per analyzer"]
    Parser["Parser version"] --> ProjectKey
    Parser --> ReportKey
    Capacities["String capacities"] --> ProjectKey
    Settings["Analyzer settings"] --> ReportKey
```

### AST cache

The AST cache stores a validated loaded project graph for one target.

- The key is derived from the parser version, the analysis target, and every
  configuration key that affects loading: mode, roots, and string capacities.
  The configured target list is not part of it: a target's parsed graph does not
  depend on which other targets were selected, so filtering a run with
  `--target` reuses the same entries.
- The payload is a signed pickle containing the root picture and project graph.
- The manifest is a signed JSON snapshot of every file that contributed to the
  load: source files, graphics companions, distribution companions, dependency
  sidecars, and the ICF directory and files. It carries its own magic and
  HMAC-SHA256 signature, so a manifest rewritten without the key is a miss even
  when the payload beside it is genuine.
- A cached entry is reused only when its manifest still matches the files on
  disk.
- The cache refresh validates that snapshot before it reports an entry as
  current, so a changed source rebuilds instead of a stale entry being reported
  as OK.

A manifest that includes a directory records the directory itself, so adding a
new ICF file invalidates the entry even though the old file list has not
changed.

### Analysis report cache

The analysis report cache stores one analyzer report per target and analyzer.

- The key combines the project cache key, the analyzer key, the analyzer's
  version marker, the analysis-scope generation, and the effective analyzer
  settings.
- The whole `[analysis]` mapping is fingerprinted as analyzer settings. The
  byte limits and the ICF file limit (`source_byte_limit`, `icf_byte_limit`,
  `project_byte_limit`, `icf_project_byte_limit`, and `icf_file_limit`) are
  therefore part of the analysis-report key even though they are not part of
  the project cache key: they bound input size, not the parsed project graph.
- The analyzer version marker changes when that analyzer's behavior changes, so
  an upgrade does not replay an old report. A test pins a digest of each
  built-in analyzer's implementation, so editing one without bumping its marker
  fails the suite instead of shipping a stale cache. Plugin analyzers declare
  their own version marker through `register_analyzer`, which is part of their
  report cache key.
- The key also carries a resolution foundation version, because symbol tables,
  the type graph, scope lookup, and the module-type index decide what a finding
  means without changing the shape of a cached record. A test pins a digest of
  the resolution modules, so a resolution change fails the suite until the
  version is bumped.
- The payload includes the report and a file manifest; the manifest is
  validated before the report is used.
- The cache is stored under a directory named for the report schema,
  key-schema, cached-model, resolution-foundation, analyzer-scope, and parser
  versions. Entries from another generation are pruned instead of read. Once
  no process has written them recently, old reports are also pruned when their
  analyzer version changed or their analyzer is no longer enabled, while
  reserved target metadata entries stay active.

The semantic foundation is not persisted. It holds references to parser objects
from one specific parse, so restoring it from disk would create identity
mismatches. Reusing the parsed ASTs is the supported cold-start saving.

### Parser per-file cache

Below both of these sits the parser's own per-file cache. SattLint always
enables it, for parsing and for a graph rebuild alike, because a hit cannot be
stale: the parser filters on the file's modification time and size and then
confirms the entry with a SHA-256 digest of the exact bytes that were parsed.
The entry namespace also covers the parser version, the grammar fingerprint,
the parser stack versions, and every file the parser ships. A rebuild therefore
re-resolves and re-indexes the project without re-parsing unchanged files.

## Cache safety

- Payloads are written through a temporary file and an atomic replace.
- Payloads are owner-only.
- Pickle payloads carry a magic header and an HMAC-SHA256 signature.
- Cache entries are opened and read as binary on every platform. On Windows,
  `O_BINARY` stops the C runtime from translating newlines or treating a `0x1a`
  byte inside a pickle as end of file, which would truncate a payload and turn a
  genuine entry into a silent miss.
- A manifest verdict is memoized only where `st_ctime_ns` is a status-change
  instant (POSIX), because a write moves it and `utime` cannot put it back. On
  Windows that field is the creation instant, so nothing a write does is visible
  in the stats; the memo is disabled there and every read hashes the files
  again.
- A report write verifies the snapshot captured before the analyzer ran. On
  POSIX, one snapshot per target is reused across its analyzers while the
  recorded stats still match, so unchanged files are not hashed once per
  analyzer. A stat mismatch refuses the write, and platforms without an
  observable status-change instant always verify the file digests again.
- Presentation and completeness entries are rewritten only when the current
  entry does not already hold the same value.
- The signing key lives inside the cache tree in a per-user directory, so
  copying or clearing the entry directories does not copy the key along with
  the data.
- A missing key means a payload cannot be verified and is treated as a miss.
- Manifests are signed with the same key as payloads, so replacing the manifest
  alone cannot pair a signed old payload with a new file snapshot.
- Both the payload and the manifest record the cache key they were written for.
  An entry copied onto another key is a miss, so write access to the cache
  directory cannot make one target analyze another target's graph.
- The signing key is trusted only when it is a regular file of the expected size,
  owned by the current user, and inaccessible to group and other. A symlink, a
  foreign owner, or a wider mode makes the entry a miss rather than following the
  file.
- Pickle payloads are decoded by a restricted unpickler that resolves only the
  SattLint and parser model modules plus named standard library objects. A
  crafted payload therefore cannot reach introspection helpers, code builders, a
  process launch, or another arbitrary callable, even when it carries a valid
  signature.
- A failed write is logged and the run continues.
- An unusable cache directory degrades to an uncached run.

## Cache invalidation

An entry is invalid when any of these changes:

- the parser version;
- the cache schema or payload version;
- the cached project and AST model version;
- the resolution foundation version;
- the analysis target;
- the project roots, targets, or mode;
- the string capacity table;
- the analyzer settings;
- the behavior version of the analyzer that produced a report;
- any file in the manifest, including its size or modification time.

Deleting a file from the manifest is also a mismatch because the manifest
tracks the exact set of files.

## Pruning and clearing

The cache manager can:

- prune stale entries, including entries from another cache generation;
- clear all AST and report cache entries;
- remove orphaned payloads or manifests.

A startup prune removes entries that are structurally invalid or unreachable
by the current build. A graph-cache key carries a token for the current cache
generation, and a report key carries the analyzer family and version; entries
for an older generation, a changed analyzer version, or an analyzer family that
is no longer enabled are removed once no process has written them for an hour.
Reserved report metadata entries stay active. Legacy graph keys and report
generation directories are removed the same way. It does not delete a valid
entry just because it is old; freshness is decided by the manifest.

The AST cache also enforces a payload budget after every save. Once the payload
family exceeds 4 GiB, the least recently used entries are removed, and entries
written within the last seven days are never evicted.

The interactive shell exposes cache maintenance through its application flows.
The headless CLI exposes two separate switches on `analyze`, one per decision:

- `--no-cache` ignores stored analyzer reports and re-runs every analyzer. The
  parsed project graph is still reused.
- `--refresh-ast` rebuilds each target's parsed project graph. The parser's
  per-file cache is still reused, so only resolution and indexing are redone.

Neither switch changes which files are read: the parser verifies every cached
parse against the source bytes.

## Run history

Run history is stored beside the cache:

```text
<cache root>/runs/
```

Each run has:

- `<run-id>.json`: the run record, holding what the Results view renders plus
  the small fields `runs show` reports: run identity, status, targets,
  analyzers, findings and their details, failure detail, selected analyzer
  keys, per-analyzer counts and durations, and the run-log block count;
- `<run-id>.summary`: a small sidecar that lets the results view list runs
  without loading every finding;
- `<run-id>.acknowledged`: the finding keys acknowledged for that run, when any
  exist.

Run-log text, completed analyzer summaries, module trees, and stage timings stay
in the live run and are not persisted. The record keeps findings and failure
detail. `output_line_count` is a count of emitted report blocks, not physical
lines, and a current record does not store `output_lines`. A legacy record that
carries `output_lines` is still read. The Results view rebuilds the module tree
from each finding's module path.

`sattlint runs list` lists stored runs with their status and counts from the
summary sidecars, and `sattlint runs show` shows one run's analyzers and failure
detail. Both read the store without writing to it.

### Run IDs

A run ID is a sortable UTC timestamp with a short random suffix. It is a single
path segment: no separators, no leading dot, no traversal. An invalid or
colliding ID is replaced with a fresh one; an existing run is never overwritten.

### Record content

A run record contains:

- the run ID and timestamps;
- the project tag and project path;
- the run status and any recorded failure;
- selected analyzers;
- target records and their analyzer records, including findings;
- project-level analyzer records, including findings;
- per-analyzer issue counts and durations, and a failed analyzer's summary;
- the number of emitted run-log report blocks, not their text;
- cancellation state;
- a write-order `sequence`, independent of the wall clock, so two records saved
  with the same or a coarser timestamp still list in the order they were
  written. A record from before the field existed carries zero and falls back
  to its run-id timestamp;
- `reported_occurrences`, the issue count before the record bound dropped
  findings. It is `null` when the stored findings are complete.

It does not store completed analyzer summaries or the run-log text.

The record has its own schema version, independent of the analysis pipeline.
The current run schema version is 2. A schema 1 record is still read: the fields
added later (`project_analyzers`, the truncation bounds, and the failure status)
are additive with defaults, and the record is rewritten with the current schema
only when a later save writes it again. A record from any other schema version
is never misread: the store reports it as skipped instead of returning it as
missing or as an empty run. Reading one record directly returns nothing for a
version this build cannot read.

A skipped record carries the run ID, a reason (`unknown_schema` or
`unreadable`), and a detail message. For an unknown schema the detail names the
version the record declares and the version this build reads. `runs list`
reports every skipped record, and `runs prune` removes corrupt ones. A record
from another schema version stays in place unless `--force` is passed.

A summary sidecar is used only when it declares this build's schema version, or
when it predates the version field and carries the identity, project path, and
count fields. A sidecar with a different version, or a versionless one without a
project path, is ignored and the full record decides what happens, so a sidecar
from another build cannot hide a record that this build must report as skipped.

### Run status and failures

A run that stops before it can produce a usable result set is still stored, so a
failed analysis becomes the newest record instead of leaving the previous
success in place.

| Status | Meaning |
| --- | --- |
| `ok` | Every selected analyzer completed for every target. |
| `failed` | The run stopped before it could produce a usable result set: a target could not be loaded, the preflight failed, or an analyzer raised. |

A record written before these statuses existed reports `ok` unless one of its
analyzers recorded a failure, which is derived from what the record already
stores.

A record stored for a target-load or preflight failure carries no findings. An
analyzer failure can still carry the results already produced for other targets;
the failed status marks the set as incomplete. The record stores the message the
user saw and one entry per failed target or analyzer, with the target name, the
failure kind, and the file, line, and column when the parser reported them.

A partial run is reported when it happens with exit code `2` and its findings
are not stored as a completed run. A failed-attempt record is stored instead, so
`latest` resolves to the failure rather than to an older success.

`findings --run latest` resolves `latest` to the newest record for the project,
including a failed one. When that record is failed, the command exits 2 with a
message that names the run and points at `sattlint runs show`; it never falls
back to an older successful run. An explicit `--run ID` naming a failed run is
refused the same way.

### Record bounds

A stored record holds only display data, so findings are the one part that can
become large. The serialized record is capped at 8 MiB. When the full finding
set does not fit, findings are dropped progressively: target analyzers first
and project analyzers after, from the end of each analyzer's finding tuple,
until the record fits or no findings remain. The truncation note states how many
findings were stored versus reported.

A shortened record has `truncated: true` and a `truncation_note` that names what
was cut. Its `reported_occurrences` keeps the count every analyzer reported, so
the truncation note can state how many findings were stored versus reported.
A record that fits keeps `truncated: false`, `truncation_note: null`, and
`reported_occurrences: null`. Records written before these fields existed load
with those defaults, and the schema version is unchanged.

### Retention

`run_history.enabled` controls whether runs are saved, including failed
attempts. `run_history.limit` controls how many recent readable runs remain for
one project. Saving in one project never deletes another project's history.
Pruning removes the oldest readable runs in that project and their summary and
acknowledgement sidecars, and leaves records this build cannot load in place so
a downgrade cannot delete newer history. The configured limit must be a positive
integer.

`sattlint runs prune` is a separate maintenance command. Without options it
removes corrupt records that this build cannot load, together with their
sidecars. A record from another schema version is counted and protected instead
of removed. `--keep N` also deletes readable records older than the newest N in
one project, and only then: a plain prune never deletes a record it can read.
The `--keep` cut needs a project scope; pass `--project` or `--all-projects`.
`--force` is the only way to delete a record from another schema version.

### Acknowledgements

The Results view can mark a finding as acknowledged for the selected run.
Acknowledgement is stored by a stable finding key, not by row index, so it
survives re-rendering and record truncation. A missing or unreadable
acknowledgement sidecar means the run has no acknowledgements and never blocks
opening the run. Deleting or pruning the run removes its acknowledgements with
it.

An acknowledgement is a per-run review marker. For a durable, checked-in
decision that survives new runs, use the baseline.

### Accepted findings

Accepted findings live in the checked-in baseline next to the project file.
The baseline is the durable, reviewable record, and `baseline update` rewrites
it. See [Baseline](cli.md#sattlint-baseline) for the commands.

### Corruption handling

A run file with no usable summary sidecar is read to decide whether it is
readable. A corrupt or unreadable record is reported by `sattlint runs list`,
which counts the records it could not read and names their run IDs. A record
with a valid sidecar is listed from that sidecar and fails only when it is
opened, so a damaged record never makes listing parse every other record. Pass
`--verify` to parse every record and report a damaged one even when its sidecar
is still valid. When a newer record cannot be read, `findings --run latest`
fails with exit code `2` instead of silently resolving to an older record.
Listing runs never writes to the run store. A failed save leaves the previous
record intact because writes are atomic.

`sattlint runs prune` removes corrupt and unreadable records and their sidecars
and reports how many it removed. Records skipped because of an unknown schema
version are protected: they stay on disk until the user passes `--force`, so a
newer SattLint's history can be inspected with that build instead of being
deleted by an accident.

## Baseline

The baseline is a checked-in file, not cache state:

```text
<project root>/.sattlint-baseline.json
```

`sattlint baseline update` rewrites it from a stored run. `analyze --baseline`
compares a run with it, and `sattlint baseline diff` reports the comparison
without writing. The file is safe to commit because entries contain no absolute
paths and no source snippets.

Matching uses the stable finding identity first. An entry with the same identity
keeps its place unless the severity increased (changed) or the file or line
moved (moved). An identity that disappears is recognized as moved only when
exactly one unmatched current finding and exactly one unmatched baseline entry
share its analyzer, kind, and module path, and any rule identifier, symbol, or
context the baseline recorded. The message is not part of that secondary match,
so a reworded finding still matches. Otherwise the current findings are reported
as added and the baseline entries as stale instead of guessed.

Stale entries describe findings that no longer occur. They are advisory: they
never fail a run, and `baseline update` prunes them. A missing baseline is an
error for `analyze --baseline`, so CI cannot pass by accident when the file is
absent.

## Profiling output

When profiling is enabled, JSONL events are written to:

```text
<cache root>/profile/profile.jsonl
```

The log records load stages, analyzer durations, phase timings, and bottleneck
information. It is diagnostic output, not part of analysis results.

The profile directory is created with mode `0700` and the log with mode `0600`.
The log is capped at 8 MiB. Before an append would exceed the cap, the current
log is renamed to `profile.jsonl.1`, replacing any previous rotated file, and a
new log starts. A rotation or append failure is ignored so profiling never
interrupts the run.

The log is opened without following a symlink and is written only when the
opened descriptor is a regular file, so a replaced path cannot redirect the
diagnostic write elsewhere.

## Related pages

- [Project loading](project-loading.md)
- [Analysis pipeline](analysis-pipeline.md)
- [CLI reference](cli.md)
- [Troubleshooting](troubleshooting.md)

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

## Caches

```mermaid
flowchart LR
    Config["Configuration"] --> ProjectKey["Project cache key"]
    ProjectKey --> ReportKey["Analyzer report key"]
    ReportKey --> Report["Analysis report cache: one report per analyzer"]
    Parser["Parser version"] --> ProjectKey
    Parser --> ReportKey
    Parser --> FileCache["Parser-owned per-file AST cache"]
    Capacities["String capacities"] --> ProjectKey
    Settings["Analyzer settings"] --> ReportKey
```

### Parser AST cache

The parser owns per-file parsed ASTs under the project cache root through its
own `FileASTCache`. SattLint enables that cache with `parser_cache_dir`; no
SattLint layer stores a second parsed project graph.

- Each entry is keyed by the source path and load mode and covers the parser
  version, grammar fingerprint, runtime, and shipped parser files.
- The parser filters on the file's modification time and size, then confirms
  the entry with a SHA-256 digest of the exact bytes that were parsed, so a hit
  is never stale.
- A stale or missing entry is re-parsed; the project resolution and indexing
  still run for the target.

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
- The key also carries a resolution foundation version, because the analyzer
  semantic adapter, scope lookup, record expansion, and module-type selection
  decide what a finding means without changing the shape of a cached record. A
  test pins a digest of the resolution modules, so a resolution change fails
  the suite until the version is bumped.
- The payload includes the report and a compact digest of the file manifest;
  the manifest itself is stored beside it as minified signed JSON with sorted
  keys. The manifest is validated before the report is used.
- The cache is stored under a directory named for the report schema,
  key-schema, cached-model, resolution-foundation, analyzer-scope, and parser
  versions. Entries from another generation are pruned instead of read. Once
  no process has written them recently, old reports are also pruned when their
  analyzer version changed or their analyzer is no longer enabled, while
  reserved target metadata entries stay active.
- A report payload no longer repeats the full manifest. It records the cache
  key and the compact manifest digest, and the signed manifest is the one
  source of the file snapshot. Both sides are checked before a report is used.

The semantic foundation is not persisted. It holds references to parser objects
from one specific parse, so restoring it from disk would create identity
mismatches. Reusing the parsed ASTs is the supported cold-start saving.

The analysis report cache also tracks the parsed project key, whose manifest
covers every file that contributed to the load: source files, graphics
companions, distribution companions, dependency sidecars, and the ICF
directory and files. The manifest is a signed JSON snapshot with its own magic
and HMAC-SHA256 signature, so a manifest rewritten without the key is a miss
even when the payload beside it is genuine. A report entry is reused only when
its manifest still matches the files on disk. A manifest that includes a
directory records the directory itself, so adding a new ICF file invalidates
the entry even though the old file list has not changed.

Manifest validation first checks every file's recorded stats, so one moved
file skips hashing every unrelated file; the second pass confirms the current
digests. Where the parser already read a source artifact, its exact source
proof supplies the manifest entry instead of hashing the file again. A bounded
process-local digest memo is used only on POSIX, where the status-change
instant proves a write moved; Windows keeps full hashing on every check. The
loaded manifest and its validated snapshot travel with the analysis run, seed
the per-target report snapshot cache, and a save is refused when that proof
moved. Completeness, presentation, and analyzer reports for one target share
that one snapshot proof.

The loader attaches report-cache metadata only when discovery planning and
manifest capture both complete. If the parser discovery plan fails or a
manifest input cannot be statted or read, the graph loads without a cache key,
so completeness, presentation, and analyzer saves are skipped instead of
recapturing a proof after the input changes.

Reverse-consumer discovery and parsed dependency names use the parser load
session's metadata-validated sidecar cache. Discovery reuses its result across
lookups in one session until one of the sidecars it read, or the workspace
sidecar set, changes its recorded metadata. A sidecar whose stats no longer
match its declaration snapshot is rejected rather than cached.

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
- A bounded process-local file digest memo uses the same POSIX status-change
  proof and records the file identity, size, modification instant, and change
  instant alongside the digest. Windows hashes on every check.
- A report write verifies the snapshot captured before the analyzer ran. On
  POSIX, one snapshot per target is reused across its analyzers while the
  recorded stats still match, so unchanged files are not hashed once per
  analyzer. A stat mismatch refuses the write, and platforms without an
  observable status-change instant always verify the file digests again.
- One manifest validation is grouped by file snapshot identity, and manifest
  and payload availability is checked before any manifest validation, so entries
  sharing one snapshot validate once and a missing sibling costs no hashing.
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
- Payload validation accepts only an ASCII single-component cache key and a
  lowercase SHA-256 manifest digest, so a malformed or non-ASCII value is a
  miss before any cache path is resolved or compared.
- The signing key is trusted only when it is a regular file of the expected size,
  owned by the current user, and inaccessible to group and other. A symlink, a
  foreign owner, or a wider mode makes the entry a miss rather than following the
  file.
- Pickle payloads are decoded by a restricted unpickler that resolves only the
  SattLint and parser model modules plus named standard library objects. A
  crafted payload therefore cannot reach introspection helpers, code builders, a
  process launch, or another arbitrary callable, even when it carries a valid
  signature.
- A final directory and any missing ancestor created for the cache is made
  owner-only, so the process umask cannot leave a parent group-writable and
  make the parser disable its cache. A location that still cannot be proven
  private degrades to an uncached run.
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
- clear analysis report cache entries;
- remove orphaned payloads or manifests.

A startup prune removes entries that are structurally invalid or unreachable
by the current build. A report key carries the analyzer family and version;
entries for a changed analyzer version or an analyzer family that is no longer
enabled are removed once no process has written them for an hour. Reserved
report metadata entries stay active. Report generation directories from another
schema or parser generation are removed the same way. It does not delete a
valid entry just because it is old; freshness is decided by the manifest.

The parser owns pruning of its per-file AST cache under the same cache root.

The parser cache directory and any missing ancestors SattLint creates for it are
owner-only, so a permissive umask cannot silently disable the parser cache. A
cache location that still cannot be proven private degrades to an uncached
load instead of stopping the run.

Opening a project, including a restart of the interactive shell, does not wait
on the parser AST cache. The shell renders immediately and moves target
scanning, run-history loading, report probing, and stale-report prewarming off
the UI thread. When the report cache proves every selected target current, the
probe skips loading the parser project entirely. When reports are missing or
stale, a background prewarm runs in a short-lived child process with status and
Run log progress while the shell stays interactive. Prewarm persists analyzer
report-cache entries only: it writes no run history, formats no analyzer
reports, and skips per-run analyzers such as ICF.

Each project, configuration, or plugin change publishes a new project
generation token. A generation change or an explicit cancel invalidates and
cancels the active prewarm. A successful configuration save also schedules a
fresh probe after target add or removal, source-root or mode changes, analyzer
selection changes, and project or app analysis settings changes; a newly added
target starts prewarm as soon as the project has selected analyzers and an
available report cache. A failed save and plugin changes that require restart
do not start new prewarm work. Starting an analysis or a manual cache refresh
while prewarm is active cancels prewarm and waits for it to stop before the new
cache writer starts; report probing and cache writers are serialized inside one
UI process, so two cache writers never run concurrently there. A completed
manual parser AST cache refresh schedules a fresh report probe. The parser load
session and cache handles used by a prewarm or child analysis follow the
parser lifecycle contract: one short-lived session per operation, closed on
every exit path, and no parser session shared across threads. No persistent
analysis worker is kept: the child process returns its parsed graphs and
analyzer indexes to the OS, and environment or plugin changes naturally start
a fresh process while the parser AST cache remains the persisted reuse path.
**Refresh AST cache** in Configuration Settings remains the explicit parser
cache refresh action, and the headless `--refresh-ast` switch keeps its
behavior.

Startup cache diagnostics delegate to the parser's read-only cache status API
and report whether the parser cache is enabled, the disabled reason, identity
digest and match flag, cache version, and entry count, together with parser AST
hit, miss, and save counts, lookup activity, and manifest or report probe
counts. Reading them never creates a directory, writes an identity marker,
prunes or touches an entry, or opens a writable cache handle. With debug logging
on, opening a project writes one diagnostics line to the Run log without
loading the project. The headless CLI exposes two separate switches on
`analyze`, one per decision:

- `--no-cache` ignores stored analyzer reports and re-runs every analyzer.
- `--refresh-ast` loads each target through the parser instead of reporting a
  cached target without loading its project. The parser still validates its
  per-file AST cache against the source bytes.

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

The log records load stages, analyzer durations, phase timings, bottleneck
information, and typed counters for manifest hashing, directory scans, sidecar
reads, report-cache probes, parser AST cache hits, misses, and saves, parser
cache enablement and disabled reason, and AST decode/freeze durations. Inspect
and review events carry their own stage timings and counters. It is diagnostic
output, not part of analysis results.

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

# Change Review

Change Review compares an official version of a SattLine project with a draft
version and produces one compact review that a human or an external reviewer can
read without the full source tree. A target is reviewable only when it resolves
a draft `.s` source; Change Review never compares an official `.x` source with
a draft fallback `.x` source.

It is independent of static analysis. No analyzers run, no diagnostics are
collected, and the review never depends on analyzer results. It reuses the same
parser project index and code model as the rest of SattLint.

## Workflow

```mermaid
flowchart LR
    Config["Project configuration"] --> Official["Load official version"]
    Config --> Draft["Load draft version"]
    Official --> SnapshotA["Parser project index + code model"]
    Draft --> SnapshotB["Parser project index + code model"]
    SnapshotA --> Diff["Semantic diff"]
    SnapshotB --> Diff
    Diff --> Impact["Relevance and context selection"]
    Impact --> Review["Canonical ChangeReview"]
    Review --> HTML["HTML artifact"]
```

The interactive **Change Review** view and the headless `sattlint review`
command are the two callers. Both use the same application entry point. It
checks each selected target with parser planning in draft mode before creating
an output directory or loading either version. The target's own resolved draft
artifact must end in `.s`; a `.s` file that belongs to another target or
dependency does not qualify. If no target qualifies, Change Review reports the
per-target reasons and creates no output directory or artifact. Otherwise it
loops over the eligible targets, generates a review for each one, and reports
per-target success or failure alongside any targets rejected by the source
check. The interactive view shows the last output folder and the absolute path
of every generated artifact, plus any per-target failure; the headless command
writes the same HTML report and returns a documented exit code.

## Loading both versions

Each version is loaded with the configured project roots:

1. The official version is loaded with official mode.
2. The draft version is loaded with draft mode.
3. Each load produces a parser project index and a per-module code model.
4. The parsed tree and indexes that are no longer needed are released before
   the second version is loaded.

Each version is parsed exactly once per review. The semantic diff, relevance
analysis, and context extraction all reuse those indexes. Official mode reads
the `.x` baseline and draft mode must resolve the target's `.s` source; Change
Review never reuses an official projection for a draft fallback `.x` tree.

The review keeps a bounded process-local cache of version snapshots. A cache
entry is keyed by mode, validation policy, target, parser version, configured
root identities and presence, and source manifest digest. It is reused only
after its recorded file manifest stats still match the files on disk; on a
platform whose status-change instant cannot prove writes, the recorded source
digests are verified instead, so a same-size edit with a restored modification
time cannot reuse an old snapshot. Review validation uses `LoadValidation.NONE`
and is isolated from normal analysis validation, and the review cache never
contains analyzer reports, diagnostics, or run history. The review remains
read-only: it never builds analyzer snapshots, invokes analyzers, or writes
analyzer report or run caches.

The draft-source check also uses a bounded process-local preflight cache, keyed
by target, parser version, and configured root identities and presence. Each
entry records the planning outcome together with a manifest of the configured
planning roots, the resolved artifact, and its dependency sidecar, graphics
companion, and distribution companion. The cached acceptance or rejection is
reused only while that manifest still matches the files on disk, using the same
status-change and digest verification as version snapshots. Adding, removing,
or changing a tracked file or companion invalidates the entry and runs parser
planning again. Planning roots are captured before planning and checked after
planning, so a source change that races with planning prevents that plan result
from being cached. Entries are evicted least recently used when the cache
reaches its bound.

Projection and definition lookups are index-driven. Instance projection uses a
prefix declaration index and a precomputed descendant index instead of scanning
every declaration or module-tree node per instance, module-type resolution uses
a folded-name index, and definition source maps slice only the relevant keys
through a producer index. The semantic diff reuses one definition index and
one canonical module map across diff, impact, and review assembly. Impact
read and write site lookups preserve both the official and draft block models
by version, so a block with the same identity in both revisions keeps both
versions' read and write sites. Review loading no longer builds parser module
snapshots; a regression test fails if snapshot fingerprinting is reintroduced
instead of keeping a zero work counter. Profile events report separate load,
snapshot/query build, code model, diff, relevance, review assembly,
serialization, and artifact-write stage timings together with counted work;
cold and warm review benchmarks report wall time, per-run sampled peak RSS,
work counts, stage timings, and artifact parity. Work counts include
`declarations_skipped_by_matching_datecode`, the number of declaration and
matched module comparisons skipped because a trusted datecode matched. The
review benchmark budget checks the cold run against
`min_declarations_skipped_by_matching_datecode`, so losing the datecode fast
path fails the benchmark.

## Semantic diff

The diff is driven by the semantic model, not by text:

- symbol definitions;
- the per-module code model;
- call signatures;
- statement structure and expressions;
- module parameter connections;
- graph objects in existing modules, including geometry and property changes;
- dependencies;
- sequence structure and transitions.

Comparison uses span-normalized fingerprints. Formatting and source offsets
do not become changes, and code block coordinates are ignored. Graph-object
geometry is compared because it affects the picture. Raw text is used only
when a snippet is attached.

Change Review uses SattLine datecodes as a fast path for matched declarations.
When the parser's declaration revision facts show the same trusted datecode in
both versions, the first pass skips the semantic comparison for that
declaration and skips statement, graph-object, and module semantic comparison
for a matched module. Only trusted, unchanged declarations are skipped. Editing
a declaration, including its comments, header, formatting, or whitespace,
changes its datecode and is compared normally. Every declaration is matched
independently, so a parent declaration's datecode is never used for a nested
declaration. A datecode-only bump is not reported as a change.

Different datecodes, missing datecodes, conflicting or duplicate declarations,
and incomplete revision facts fall back to the existing semantic comparison.
Datecodes stay excluded from statement, connection, record field, graph object,
and module semantic keys, so a datecode change alone never becomes a finding.
The review cache keeps its source-manifest invalidation on cold and warm runs;
a datecode edit invalidates the cached version snapshot before the faster path
is used. The requirement that a target resolve a draft `.s` source and the
refusal to compare two `.x` versions apply on both cold and warm paths.

When an entire symbol hierarchy is added or removed, the review reports its
top-level symbol once, with a count of nested symbols. Independently changed
symbols remain separate entries. This keeps large record or module removals
readable without repeating every descendant.
Symbol-only changes do not acquire unrelated module call context. When there
are many symbol additions or removals, HTML lists them in a collapsible section with
their review numbers, values, and source locations instead of expanding a
separate section for each. JSON keeps the individual top-level change records
in an indented, multi-line format that can be inspected in an editor. The
semantic change count reflects the reported top-level entries; nested additions
and removals are counted within their parent's description.

A change records, where applicable:

- the affected symbol and module path;
- the kind of change;
- a detail description;
- the official and draft values;
- source locations;
- the containing block;
- statement context;
- read and produced keys;
- sequence name and previous and next state;
- the semantic context selected by impact analysis.

## Impact and context selection

Equation blocks and sequences are the units of behavioral context. For every
change, the impact pass selects, bounded to one expansion level:

1. the variables directly read or written by the changed statement or
   expression;
2. the complete containing equation block or sequence;
3. every other equation block or sequence that reads or writes a directly
   involved variable;
4. the definitions of all variables used by the selected blocks;
5. a deduplicated union across all changes.

Direct reads and writes come from the changed statement itself, resolved against
the module that declares the code. Variables used by selected blocks are broader
context and are never reported as direct reads or writes.

A block that used a variable before the draft edit remains in the context even
when the draft no longer uses it. The review explains that it belonged to the
official revision, so a removed use still has surrounding context.

## Review model

The canonical review contains:

- project metadata: project name, official revision, draft revision, generation
  timestamp;
- the semantic changes, each with its semantic context;
- context blocks with their role, reasons, reads, writes, source locations, and
  official or draft source;
- variable definitions involved in the changes;
- size statistics.

A context block is one complete equation block or sequence. Its role is either
the changed block or a related block, and it carries an explicit reason for
inclusion.

The model is presentation-independent. The HTML report shows direct edits;
the full model is available to Python callers.

## Artifacts

For each target, one HTML file is written into the selected review output
directory. For example:

- `Demo - Change Review - 2026-11-19 10-20-30.123456 UTC.html`

The timestamp is UTC and comes from the review metadata, so the file name and
the content agree. The artifact base name sanitizes characters that are not safe
in a file name.

The review directory is dedicated to these artifacts. The built-in default
directory is owned by the tool: it is created owner-only with mode `0700`, and
an existing broader mode is narrowed to `0700`. A directory chosen through
`review.output_dir` or `--output-dir` belongs to its owner: a missing one is
created `0700`, and an existing one keeps the mode it was given, so a publishing
workflow that shares the directory is not broken. The HTML is written
atomically with mode `0600`, so source excerpts are not readable by other local
users. Existing review files are not removed.

The standalone HTML artifact is a changes-only view with collapsible groups and
unified, color-coded `-`/`+` diffs. HTML shows shared source edits once, at their declaration,
without repeating record uses or module type instances. Instance-specific
edits remain separate. Change numbers follow the full review order, so omitted
summaries and repeated uses can leave gaps.
Changes are grouped by their SattLine structure: record-field edits under the
declaring record, and module edits under the base picture or declaring module
type. Within a module, its parameters, local variables, submodules,
`GraphObjects`, and `ModuleCode` have their own sections when changed.
`ModuleCode` groups changes by equation block or sequence where available.
Use **Change types to show** at the top to hide categories, such as **Graph
object changed**. Empty groups are hidden and counts update as you filter.
Sort changes within each group by name or change type, or reset to the original
report order. The controls run locally in the browser without network access;
when JavaScript is disabled, the full, unfiltered report is still readable.
Source and metadata are HTML-escaped before rendering. The report carries a
`default-src 'none'` Content Security Policy with `base-uri 'none'` and
`form-action 'none'`; the Markdown serializer neutralizes inline HTML in
metadata and symbol text.

## Headless command

`sattlint review` generates the same HTML reports without the interactive UI.

| Option | Effect |
| --- | --- |
| `--project PATH` | Project file or a directory containing one. |
| `--target NAME` | Review only this target; repeatable. Defaults to every configured target. |
| `--output-dir PATH` | Directory for the artifacts. Defaults to the configured review directory. A missing directory is created. |
| `--format {json,text}` | Report format; default `text`. |
| `--output PATH` | Write the report to a file instead of stdout. The artifacts still go to the review output directory. |
| `--quiet` | Suppress progress and diagnostics on stderr. |

The report contains the resolved output directory and the absolute path of every
generated artifact. A relative `--output-dir` resolves against the current
working directory. The headless report adds no source paths to the artifacts
themselves; their contents stay exactly what the review engine writes.

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Every selected target generated an HTML report. |
| `1` | At least one target generated artifacts and at least one failed (partial). |
| `2` | Missing project, no configured or selected target, unusable output directory, or a usage error. Nothing was generated. |

The command never returns `0` when it generated no artifact. A full failure uses
the normal CLI error envelope and names each failed target.

### JSON command summary

`--format json` changes the command summary, not the review file format.

```json
{
  "schema_version": 4,
  "command": "review",
  "project": "/workspace/app.slproj",
  "output_dir": "/workspace/change-review",
  "targets": [
    {
      "target": "Demo",
      "html": "/workspace/change-review/Demo - Change Review - 2026-11-19 10-20-30.123456 UTC.html"
    }
  ],
  "failures": [],
  "generated_targets": 1,
  "failed_targets": 0
}
```

A partial review keeps the same document shape and adds one entry to `failures`
for each target that could not be reviewed. The artifact paths point at the
review output directory, not at source files.

### CI example

```yaml
- name: Generate Change Review
  run: sattlint review --project app.slproj --output-dir change-review --format json --quiet

- name: Upload Change Review
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: change-review
    path: change-review/
```

The step fails on a partial review (`1`) and on a missing project or target
(`2`), so an incomplete review never reaches the upload step as a success. Use
`if: always()` on the upload so the artifacts from a partial review are still
available for inspection.

## Size statistics

The in-memory review exposes:

- the total source size of both versions;
- the selected source size;
- the HTML metadata size (file size excluding rendered diff text and values);
- the artifact size;
- the source reduction percentage;
- the number of semantic changes;
- the number of relevant blocks;
- the number of relevant variables;
- the number of contextual blocks.

These values describe how much of the project the review selected, not a quality
score.

## Output location

For headless runs, `review.output_dir` in the user configuration selects the
default output directory:

- empty: `<config dir>/change-review`;
- absolute: used as written;
- relative: resolved against the configuration directory.

The directory is created on demand. For a single headless run,
`--output-dir PATH` overrides the configured location without changing the
configuration. The interactive **Change Review** view asks for a destination
each time, starting at the configured default folder or the last folder used in
the session; canceling writes nothing.

After an interactive run, the view shows the last output folder and one absolute
HTML path per generated target, followed by any per-target failure. Before the
first run it shows the default output folder. The last result survives view
switches for the session and is cleared when a different project is loaded, so
artifacts from one configuration are never presented as another's.

## Failure handling

Each target is reviewed independently. If one target fails, the application
reports the failure and continues with the remaining targets. The operation
fails only when every target fails.

- The interactive view shows the output folder, the artifact paths, and the
  per-target failures in the view. When every target fails, it shows the
  failures and an error status instead of raising.
- `sattlint review` exits `1` when some targets succeeded and some failed, and
  `2` when no artifact was generated.

A review is not a substitute for analysis. It does not report defects; it
surfaces semantic changes and the behavior around them.

## Related pages

- [CLI reference](cli.md)
- [Interactive UI](interactive-ui.md)
- [Resolution and semantics](resolution-and-semantics.md)
- [Configuration](configuration.md)
- [Project loading](project-loading.md)

# Analyzers

An analyzer is a self-contained check that receives one analysis context and
returns one report. The analyzer registry is the single catalog used by the
CLI, the interactive Analyze view, output formatting, and run history.

## Selection model

- There is no default analyzer set.
- A run selects analyzers with `--analyzer` or with the project's `analyzers`
  list.
- Selection is exact: the analyzers that run are exactly the ones selected.
- Nothing is added, dropped, reordered, or folded into another analyzer.
- Slow metadata is advisory: it never filters, reorders, or changes selection.
- Each analyzer is self-contained. It never requires another analyzer to have
  run first.

Use `sattlint analyzers list` to see the current keys, names, categories,
default finding severities, and slow markers.

## Analyzer plugins

Installed analyzer plugins in the `sattlint.analyzers` entry point group join
the same catalogue as built-in analyzers. A plugin declares its analyzers with
`register_analyzer`, including a report cache version, category, scope, and
per-kind severity and label metadata. Plugin analyzers are selected and run
exactly like built-in analyzers, and they share the same per-target analysis
artifacts so neither built-in nor plugin code repeats derived work. See
[Development](development.md#analyzer-plugins) for the plugin contract and
packaging, and [Interactive UI](interactive-ui.md#plugins-view) for installing,
disabling, and removing plugins from the Textual shell. Plugin
installation changes the active Python environment, activation is stored in
user-level plugin state, selection stays in the `.slproj`, and settings live in
`[analysis.plugin_settings]`.

## Execution scope

| Scope | Meaning |
| --- | --- |
| Per target | Runs once for every loaded target, with that target's base picture and project graph. |
| Per run | Runs once for the whole run, independent of an individual target. |

Most analyzers are per target. ICF configuration is per run because it validates
every configured `.icf` file across the project.

## Slow analyzers

The slow marker is advisory metadata for an analyzer whose measured runtime is
noticeably longer than a plain check. It does not filter selection, change
execution order, or enter report cache keys.

`variables` is marked slow. The workspace-wide `datatype-fields` and
`moduletype-usage` checks are evaluated individually and are not marked slow;
their own measured analyzer times stay well below a variable-analysis run.
Plugin analyzers can opt into the marker with `slow=True` in
`register_analyzer`.

## Categories

| Category | Meaning |
| --- | --- |
| `correctness` | A likely defect or an unreachable or inconsistent behavior. |
| `heuristic` | A design signal that needs judgment. |
| `style` | A complexity or readability threshold. |

The category is metadata, not a severity. A finding is a finding.

## Severity

Severity answers one question for CI: is this finding certain enough to fail a
build? It is assigned per finding kind, not from the analyzer category, because
one analyzer can report both defects and advice.

| Severity | Meaning | Fails |
| --- | --- | --- |
| `error` | A defect the tool can prove from the parsed structure, such as a read of an overwritten value or a broken SFC contract. | `--fail-on error` and `--fail-on warning` |
| `warning` | A risky pattern or a heuristic whose classification needs judgment. | `--fail-on warning` and `--fail-on any` |
| `info` | Naming, comment, complexity, or design advice. | `--fail-on any` only |

A finding whose kind has no specific severity uses its analyzer's default. An
analyzer outside the catalog falls back to `warning`. Plugin analyzers can
supply curated severity and label metadata for their own kinds when they
register; those kinds resolve through the same table and filters as built-in
kinds.

| Analyzer | Default severity |
| --- | --- |
| `variables` | `warning` |
| `datatype-fields` | `warning` |
| `moduletype-usage` | `warning` |
| `module-layout` | `warning` |
| `picture-display-paths` | `warning` |
| `string-capacity` | `warning` |
| `string-style` | `info` |
| `icf` | `warning` |
| `sfc` | `warning` |
| `comment-code` | `info` |
| `alarm-integrity` | `warning` |
| `library-contracts` | `warning` |
| `cyclomatic-complexity` | `info` |
| `same-cycle` | `warning` |
| `dataflow` | `warning` |

A proven defect, such as a read of an overwritten value or a broken SFC
contract, is `error`. An unused declaration or an uncertain heuristic is
`warning`. A magic number, commented-out code, or a complexity finding is
`info`. The exact severity is visible in the finding output.

The default threshold is `--fail-on any`, so existing pipelines keep their
behavior. A pipeline that wants correctness defects to fail while style advice
stays visible should use `--fail-on warning`, which fails on `warning` and
`error` findings and reports `info` findings without failing.

## Analyzer catalog

| Key | Name | Category | Scope | Slow |
| --- | --- | --- | --- | --- |
| `variables` | Variable issues | correctness | per target | yes |
| `datatype-fields` | Datatype field usage | correctness | per target | no |
| `moduletype-usage` | Module-type usage | correctness | per target | no |
| `module-layout` | Module layout | heuristic | per target | no |
| `picture-display-paths` | PictureDisplay paths | correctness | per target | no |
| `icf` | ICF configuration | correctness | per run | no |
| `sfc` | SFC checks | correctness | per target | no |
| `comment-code` | Commented-out code | correctness | per target | no |
| `alarm-integrity` | Alarm integrity | correctness | per target | no |
| `library-contracts` | Library contracts | correctness | per target | no |
| `cyclomatic-complexity` | Cyclomatic complexity | style | per target | no |
| `same-cycle` | Same-cycle hazards | correctness | per target | no |
| `dataflow` | Dataflow | correctness | per target | no |
| `string-capacity` | String capacity | correctness | per target | no |
| `string-style` | String style | heuristic | per target | no |

## Variable issues

Key: `variables`

Checks every variable, datatype field, and input/output mapping in the project.
It reports, among other things:

- unused variables;
- read-only variables that are not declared constant;
- variables written but never read;
- writes whose value never reaches an output;
- reset contamination, including an OpSave value that a reset path clears;
- secure candidates: local numeric or boolean values written in a step and
  read by a transition guard, which a restart before that transition could lose;
- reads before a write or initialization in the same scope;
- shadowing between scopes;
- unsafe boolean defaults;
- globals that could be localized;
- hidden global coupling;
- high fan-in or fan-out of a root-level variable or a module-type parameter
  or local variable, at the configured threshold (default 3);
- duplicated datatypes;
- Min/Max mapping mismatches;
- contract mismatches;
- string mapping mismatches;
- magic numbers, excluding integer literals below the configured magnitude and
  any integer a project lists as a known constant;
- record component order dependence.

Reads in cyclic equation blocks are not reported as read-before-write because
the block runs every scan.

This analyzer builds the shared semantic foundation that other analyzers may
reuse within the same target run. It is marked slow.

## String capacity

Key: `string-capacity`

Checks string values against the capacity of the datatype that stores them.

- A literal initializer or assignment is reported when it is longer than the
  declared capacity.
- An assignment from a variable is reported when that variable's value is a
  literal written earlier in the same module.
- A string procedure is reported when it writes more characters than the target
  can hold. The modelled procedures are `PutBlanks`, `InsertString`,
  `Concatenate`, `ExtractString`, `CopyString`, `CopyVariable`, `CopyVarNoSort`,
  and `IntegerToString`; each needs its length-determining arguments to be
  literals or known locals.

The analysis is deliberately literal-only. A value is known when it is a literal,
or when a local's writes in the same module are literals; nothing is carried
across a module boundary, a parameter mapping, or a branch, and there is no
fixed point. That keeps one module's cost proportional to its own statements.

Both checks stay inside the analyzed unit. The merged project view carries the
module types of every dependency library, and the analyzed tree instantiates
many of them, but a finding there would describe code this project does not
own. A module type outside the analyzed origin is therefore never walked.

The trade is worth knowing: a length that only a whole-program analysis could
know is not reported. For example, a value written in one module and read in
another, or a length that depends on a procedure's cursor arithmetic, is left
alone rather than guessed.

Each finding carries the position of the statement that fails the check. A
finding that describes the unit as a whole rather than one site keeps an empty
line and column, because no single statement owns it.

## String style

Key: `string-style`

Suggests a more precise string datatype or procedure. The analyzer is a
suggestion set and is selected separately from the capacity checks.

- A local string variable is reported when every literal it receives in its own
  module fits a smaller string datatype. A variable that receives a value the
  analysis cannot read is not suggested, because that value might not fit.
  Module parameters, root-level globals, constants, and record fields are not
  reported, because the caller or another unit may rely on the wider contract.
- Only the analyzed unit is checked: module types from dependency libraries are
  instantiated by the tree but their code is not reported.
- `CopyVariable` and `CopyVarNoSort` are reported when both operands are
  strings, with the matching string-specific procedure in the message.
  `CopyVariable` sorts like `CopyString`, but its third argument is a status
  output. `CopyString` takes a Boolean that selects case sensitivity instead, so
  the call's last argument has to be replaced as well. `CopyVarNoSort` matches
  `CopyStringNoSort` and only names the operands more precisely.

## Datatype field usage

Key: `datatype-fields`

Finds datatypes and record fields that no loaded unit consumes.

- An unused datatype has no declaration or field access anywhere in the scanned
  workspace.
- An unused field has no read or write. A field used by any instance, including
  a whole-record copy, is not reported.
- A field is never reported only because one module that holds the datatype
  leaves it untouched.

The finding says "no consumer in the scanned workspace". It does not claim the
field is dead outside the analyzed set.

This analyzer loads the files that use the datatype, so measure it when a
workspace grows. It is not marked slow based on current measurements; select it
deliberately.

## Module-type usage

Key: `moduletype-usage`

Finds module types with no consumer.

For a library target, the analyzer builds the reverse consumer closure: every
unit that imports the declaring unit, plus its consumers, transitively, across
the program, library, and ABB roots. One consumer suppresses the finding.

A type is reported only when no loaded unit invokes it outside its declaring
unit and the declaring unit has no consumer. Definitions marked private are
never reported. The message names the declaring unit.

This is a workspace-wide check and is selected deliberately.

## Module layout

Key: `module-layout`

Checks each module's clipping rectangle, its placement, and the objects drawn
inside it.

- An empty clipping rectangle has no area and is reported.
- A module's local origin must sit at the center of its clipping rectangle
  (bounds symmetric around zero) or at its bottom-left corner (bounds starting
  at zero). Any other origin position is reported.
- Clipping widths and heights must be multiples of the module's own grid,
  written as the `Grid` clause or taken from the configured default.
- A module's position and placed size must be aligned to the grid of the module
  that contains it.
- A graphics or interactor object that lies entirely outside its module's
  clipping rectangle is reported. An object that touches or crosses an edge is
  not reported, because only a fully hidden object is a defect.

Module types declared beside the analyzed unit are checked the same way. A
module type referenced from another library is not descended into; its own unit
owns those findings.

Geometry whose value comes from a variable input or a computed expression is
skipped rather than judged from its literal fallback value. That covers
clipping corners, invocation coordinates, and object coordinates. An output
binding or a literal-only tail leaves the written coordinate in place, so it is
still checked.

## PictureDisplay paths

Key: `picture-display-paths`

Checks that paths used by PictureDisplay buttons point to a real screen or
module.

The analyzer reports an unresolved display path when a path names a screen or
module that cannot be found in the project. External `.wmf` and `.emf` assets
are skipped silently because their content cannot be inspected.

Path literals are sized with the project's string capacities, so the same
capacities used by string validation also drive path resolution.

## ICF configuration

Key: `icf`

Validates every `.icf` connection file under the configured `icf_dir`. Each
entry links an external value to a path inside a program.

The analyzer reports:

- a program mismatch, where an entry points to the wrong program;
- an unresolved path, where the path does not exist in the program;
- an invalid field path, where a field in the path does not exist;
- a reference case mismatch;
- a unit tag mismatch;
- a group tag mismatch;
- a missing required journal identity field;
- unit structure drift;
- a value prefix inconsistency across lines;
- an ICF file above the configured byte limit;
- a referenced program that could not be loaded.

A file name is configuration, not program identity. A channel configuration can
reference several programs and share its name with none of them. The program a
line belongs to comes from its value, never from the file name.

Only programs listed in `analyzed_programs_and_libraries` are in scope. A line
that references any other program is never loaded and never produces a path,
field, or structure finding. The checks that read only the ICF line still run
for it: unit tag, group tag, journal identity completeness, and value prefix
consistency. This keeps a configuration file that mentions programs outside the
current project from forcing those programs to be parsed.

An in-scope program is loaded once per analysis session and reused when
possible. Loading uses the parser's dependency closure, so a module type a
program instances from a library, and any library that library depends on, is
parsed with it. The ICF paths resolve across that whole chain, and a path fails
only when a hop is missing.

This analyzer runs once per run, not once per target.

## SFC checks

Key: `sfc`

Checks SFC sequences (step diagrams). It reports:

- a missing initial step at sequence start, in program sequences and library
  module-type sequences alike;
- an unreachable sequence node;
- an unreachable transition;
- a duplicate transition guard;
- a step or transition that forks back to itself or to the step it belongs to;
- a fork that targets an element in a different sequence.

The analyzer works from the parsed SFC structure, not from formatted text.

The initial-step rule applies to every sequence the analyzed target owns,
including a library module type. A module-type sequence that begins with a
transition is reported for the same reason as a program sequence: the
transition can fire before the sequence has an entry step.

A transition that forks back to the step it belongs to is reported even when
that fork is the canonical way to loop the step. The fork re-enters a step that
is already active, so its ENTER and EXIT code can run again in the same scan and
the sequence never advances past the step. A step whose fork targets itself is
reported for the same re-entry reason. The finding marks a loop that the step
diagram cannot distinguish from an accidental re-entry, so it stays a finding
for a deliberate loop as well.

The dataflow analyzer reads the same shape as a legitimate loop and treats the
step's ACTIVE code as continuous from one iteration to the next. That is a
value-flow question, not a statement about whether the fork is intended, so the
two checks do not contradict each other.

## Commented-out code

Key: `comment-code`

Reads source files and reports SattLine code hidden inside comments. It is a
correctness check for code that looks intentional but never executes.

Library definition files (`.l` and `.z`) carry no comments, so the analyzer does
not scan them.

## Alarm integrity

Key: `alarm-integrity`

Checks alarm blocks and alarm flag writes. It reports:

- duplicate alarm tags;
- duplicate message tags and duplicate event tags composed from their parts;
- duplicate alarm conditions;
- an alarm flag that is set but never cleared.

Tag, priority, and condition values come from the parser's resolved module
contracts and parameter bindings, including library-owned module types.

## Library contracts

Key: `library-contracts`

Checks the configured parameters of documented library module types. It reports:

- a PBIOLib hardware I/O module whose `Name` parameter does not match the
  instance name, because the rack lookup uses that name;
- a `DispHeader.Usage` value other than `Control`, `Master`, or empty.

Parameter values come from the parser's resolved module contracts and parameter
bindings. Values that come from variables are skipped; only written literals
are checked.

## Cyclomatic complexity

Key: `cyclomatic-complexity`

Counts how many different paths the logic can take. It reports:

- high module complexity, measured as the worst equation block or step rather
  than the sum of all nested scopes;
- high step complexity;
- high equation block complexity.

Thresholds come from the effective `[analysis]` settings.

## Same-cycle hazards

Key: `same-cycle`

Checks conflicting accesses to the same variable in explicit parallel sequence
branches. Shared access by ordinary modules alone is not reported.

It reports:

- a parallel read/write hazard, where one branch reads a variable another
  branch writes;
- a parallel write race, where two branches write the same variable.

## Dataflow

Key: `dataflow`

Follows variable values through the code step by step. It reports:

- a dead overwrite, where a write is replaced before the value is read;
- conflicting constant values on one path;
- a condition that is always true;
- a condition that is always false;
- an unreachable branch;
- a self-compare condition;
- a stale previous-scan read after a write in the current scan;
- an implicit current-value read that is missing its explicit current-value
  marker.

A fork that targets the step it belongs to is a legitimate loop for this
analyzer. It marks that step's ACTIVE code as continuous, so a value written in
one iteration and read in the next is treated as reaching the read rather than
going stale. The SFC analyzer reports the same fork separately because it
re-enters an already active step; the two checks answer different questions.

## Analyzer independence

Every analyzer receives the same `AnalysisContext` and returns its own report.
Execution order never changes correctness:

- there is no declared `requires` relationship between analyzers;
- no analyzer reads another analyzer's report;
- an analyzer that runs alone builds what it needs itself;
- the framework may memoize data it derived from the parsed project for one
  target, but that is an internal optimization, not a dependency another
  analyzer can rely on;
- shared state is read-only after construction.

## Reporting contract

An analyzer is a `run(context) -> Report` callable. `Report` exposes an `issues`
sequence and a `summary()` string. Every issue satisfies the typed `ReportIssue`
protocol: `issue_kind`, `message`, `severity`, `module_path`, and `data`. The
structure analyzers and the variable analyzers use different issue records, but
both meet that protocol, so the findings layer consumes either without probing
private attributes.

Reports are normalized into one finding model with:

- a kind and human-readable label;
- a message;
- a module path;
- an optional rule identifier;
- a severity;
- an optional explanation and suggestion;
- an optional source file, line, column, and end line;
- structured data used by the results tree and JSON output.

Severity and labels have one source: the per-kind metadata table in the
analyzer framework (`FINDING_KINDS`). An unlisted kind falls back to the
analyzer spec's `default_severity`; a kind without a curated label is humanized
from its key. Text and Markdown output use the human label. JSON and NDJSON keep
the machine fields needed by consumers.

## Adding a built-in analyzer

A built-in analyzer has three parts:

1. An analyzer module exposing a thin `analyze_*` entry point that returns a
   `Report`.
2. A declarative `AnalyzerSpec` in the analyzer catalog with key, name,
   description, category, scope, and the kind keys it can emit.
3. A curated severity and optional label for each kind it emits, plus a
   `default_severity` for any kind without an entry.

Follow the surrounding package conventions:

- keep the public entry point thin;
- put implementation on a class or focused helper modules;
- use underscore-prefixed helper modules when a class spans files;
- read shared helpers before adding a new traversal or identifier comparison;
- keep analyzer-to-analyzer coupling out of the design;
- add a focused owner test and a regression fixture;
- update this page and the project analyzer list examples when the public
  surface changes.

## Related pages

- [Analysis pipeline](analysis-pipeline.md) for selection, execution, and
  finding normalization.
- [Resolution and semantics](resolution-and-semantics.md) for the shared
  semantic layer.
- [Development](development.md) for validation commands and in-process
  analyzer registration.
- [Testing](testing.md) for analyzer test placement.

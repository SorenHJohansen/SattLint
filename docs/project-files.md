# Project Files

A `.slproj` file is the checked-in description of one SattLint
project. It captures everything needed to reproduce an analysis: targets,
source roots, load mode, string capacities, analyzer selection, and
analyzer-specific settings.

Prefer a `.slproj` file over editing the user configuration directly. The user
configuration is machine-local defaults; the project file travels with the
code.

## A complete example

```toml
slproj_version = 2

mode = "official"
analyzed_programs_and_libraries = ["LineController", "CommonLib"]
analyzers = ["variables", "sfc", "dataflow"]

program_dir = "/workspace/plant/src/programs"
ABB_lib_dir = "/workspace/plant/src/abb"
icf_dir = "/workspace/plant/src/icf"
other_lib_dirs = ["/workspace/plant/src/vendor", "/workspace/shared/libs"]

[string_capacities]
identstring = 15
tagstring = 30
string = 40
linestring = 80
maxstring = 140

[analysis]
cyclomatic_module_threshold = 20
cyclomatic_step_threshold = 10
cyclomatic_equation_block_threshold = 10
fan_in_out_threshold = 3
module_grid = 0.02
module_grid_tolerance = 0.00001
unsafe_default_tokens = ["bypass", "enable"]
magic_number_ignore_below = 21
magic_number_allowed_values = [100]
```

All keys except `[string_capacities]` have defaults, so a sparse project file is
valid. The string capacity table is required.

## Top-level keys

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `slproj_version` | integer | `2` | Project file schema version. |
| `mode` | string | `"official"` | `"official"` reads official files; `"draft"` reads draft files. |
| `analyzed_programs_and_libraries` | list of strings | `[]` | Bare unit names to analyze. |
| `analyzers` | list of strings | `[]` | Analyzer keys this project selects. An empty list selects none; there is no default set. |
| `program_dir` | string | `""` | Primary program source directory. |
| `ABB_lib_dir` | string | `""` | Primary ABB library directory. |
| `icf_dir` | string | `""` | Directory containing `.icf` configuration files. |
| `other_lib_dirs` | list of strings | `[]` | Additional library roots searched after the primary roots. |
| `string_capacities` | table | required | Capacity of every SattLine string datatype. |
| `analysis` | table | `{}` | Analyzer-specific settings; see [Configuration](configuration.md). |

Unit names never include a file extension. Write `LineController`, not
`LineController.s`.

### Target identity

`sattlint project targets` scans the configured roots and reports each target
with its inferred kind and resolved path. The text summary also names the active
mode; source files that mode does not read are reported as a warning with their
extension counts and the mode that would read them, and the JSON payload lists
them as `ignored_files`.

- A target under `program_dir` is a program; a target under `ABB_lib_dir` or an
  `other_lib_dirs` entry is a library. The project file does not declare the
  kind.
- A unit's `.s` and `.x` files are one target: they are the draft and official
  versions of the same unit.
- Two files for one unit with the same extension shadow each other and produce
  a warning.
- The same unit name in two different roots is a warning, not an error. The
  loader uses the first match, searching `program_dir`, then `other_lib_dirs` in
  order, then `ABB_lib_dir`. The warning names the winning root and path, and
  the other root that provides the same unit. Remove one file or correct the
  directories to silence it; the unit is still analyzed once from the winning
  root.
- A configured name that keeps its file suffix is an error that suggests the
  bare name.
- A configured target that repeats an earlier name, including a case-only
  repeat, is a warning. The first spelling is kept, and the warning names both
  entries; the project still loads and analyzes the unit once.
- A configured target that no root provides is an error that names the target
  and asks for the directory or name correction.

`sattlint project check` runs the same scan together with schema and filesystem
validation, and reports the same mode and ignored-file information.

## Path rules

Every path value is stored as an absolute path:

- empty `program_dir` means an empty path, not the current directory;
- absolute values are kept as written;
- `other_lib_dirs` entries are stored individually, and blank entries are
  dropped.

An older file may still contain a relative value. It is resolved against the
directory that contains the `.slproj` on load, and written as an absolute path
the next time the file is saved.

A root may point anywhere, including a sibling or shared tree outside the
directory that holds the `.slproj` file:

```toml
program_dir = "/workspace/shared/programs"
other_lib_dirs = ["/workspace/shared/libs"]
```

Portability is not a goal. A moved tree is not guaranteed to resolve the same
way on another machine or checkout, even when the path values are absolute.

## Discovery

- `--project PATH` accepts a project file or a directory.
- A directory must contain exactly one file ending in `.slproj`. If it contains
  several, pass the file explicitly.
- Without `--project`, SattLint walks upward from the current working directory.
  At each directory it uses the literal `.slproj` when it exists; otherwise it
  uses the only `*.slproj` file in that directory. The suffix match is
  case-insensitive and directories are ignored.
- The walk stops at the first directory that holds any project file, so
  candidates from different directories are never combined.
- If two or more project files are in that directory and none of them is the
  literal `.slproj`, discovery fails and lists every candidate. Pass `--project`
  with the file to use.
- An explicit `--project` skips discovery entirely.
- `project show`, `analyze`, `findings`, and `show` share this rule. The query
  commands cannot resolve `latest` without a project, so they require either a
  discoverable project or an explicit `--project`.
- The interactive shell does not auto-discover a project from the working
  directory. It opens the only saved configuration in the managed folder at
  startup; with none or several, open or create one from **Open Configuration**
  or **New Configuration** in the top bar.

## String capacities

Version 2 requires a top-level `[string_capacities]` table so every project
states the capacity of each SattLine string datatype instead of inheriting a
hidden default:

```toml
[string_capacities]
identstring = 15
tagstring = 30
string = 40
linestring = 80
maxstring = 140
```

All five keys are required, every value must be a positive integer, and no
other key is accepted for a version 2 file. A missing table, a missing key, an
unknown key, or a non-positive value is a load error that names the problem. A
version 1 file without the table is read with the standard values and a warning
that names the missing table and those values. `sattlint project migrate`
upgrades it to version 2, copies the original to `.v1.bak`, and is idempotent.

The values are behavioral, not cosmetic. They drive:

- **String inference**: literal, copy, and concatenation results are sized
  against the configured capacity.
- **String validation**: assignments and variable-to-parameter mappings are
  checked against the capacity of the destination type.
- **PictureDisplay path resolution**: display-path literals are sized from the
  same capacities as the destination.
- **Cache invalidation**: the table is part of the project cache key, so
  changing a capacity invalidates cached results.

## Analyzer selection

Every run names its analyzers. There is no default set, and an empty
`analyzers` list means no analyzers are selected.

```toml
analyzers = ["variables", "sfc", "dataflow"]
```

- `sattlint analyzers list` prints the selectable keys.
- `--analyzer KEY` on the command line overrides the project list for that run.
- A run with no selection, on the command line or in the project file, fails
  with an error that lists every selectable analyzer.
- The interactive Analyze view preselects the project list when a project is
  opened. A newly created project opens with nothing selected.
- Changing the selection in the Analyze view saves it to the project file
  immediately. **Select all** saves every key, and **Clear all** saves an
  empty list.

Choosing analyzers is exact. Nothing is added, removed, reordered, or folded
into another analyzer. See [Analyzers](analyzers.md).

## Merging with user configuration

Project settings merge over the machine-local user configuration:

1. Built-in defaults.
2. User configuration (`config.toml`).
3. The project file.

The project always wins for keys it defines. Application settings such as run
history retention, output retention, debug logging, and the Change Review output
directory live in the user configuration, so opening a project does not reset
them to built-in defaults.

The analyzer settings table is merged field by field, so a project can override
one threshold and inherit the rest. Saving the project writes only the analysis
keys the project already declares or that you edit in Configuration Settings;
inherited user values are not copied into the file.

## Validation and warnings

Loading a `.slproj`:

- rejects a version other than 1 or 2;
- reads a version 1 file with the standard capacities and a warning;
- rejects a missing or malformed `[string_capacities]` table in a version 2
  file;
- rejects a wrong type for a known key;
- rejects an invalid `mode`;
- ignores unknown keys with a warning instead of reading them by accident;
- accepts missing known keys by applying project defaults.

Configuration paths are not required to exist at load time. The analysis
self-check reports missing directories and missing targets when a run starts,
so a project can be opened while a share is temporarily unavailable.

## Version history

- Version 1 predates the required string capacity table. It is read with the
  standard capacities and a warning, and `sattlint project migrate` upgrades it
  in place.
- Version 2 requires `[string_capacities]` and is what SattLint writes. A version
  other than 1 or 2 is refused.

## Related pages

- [Configuration](configuration.md) for the user configuration and every
  analyzer setting.
- [Project loading](project-loading.md) for how the loader consumes these
  values.
- [CLI reference](cli.md) for `project show` output and project resolution
  errors.

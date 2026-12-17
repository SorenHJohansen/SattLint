# SattLint Feature Guide

This is the one-page command map for the headless command line. It is for
scripts, CI jobs, and AI agents that need to find the right command quickly.
Every flag, payload field, and selection rule is owned by the
[CLI reference](docs/cli.md); the full documentation set is indexed at
[docs/README.md](docs/README.md).

Run `sattlint` with no arguments to open the interactive shell when stdin and
stdout are terminals; otherwise it prints the usage and exits 2. Run
`sattlint <command>` to stay non-interactive. Headless commands never prompt,
write data to stdout, write diagnostics to stderr, and exit with a documented
code.

## Command map

| Goal | Command | Full reference |
| --- | --- | --- |
| Inspect the resolved project | `sattlint project show` | [Project show](docs/cli.md#sattlint-project-show) |
| List discoverable targets | `sattlint project targets` | [Project targets](docs/cli.md#sattlint-project-targets) |
| Validate project schema, roots, and targets | `sattlint project check` | [Project check](docs/cli.md#sattlint-project-check) |
| Create a project file | `sattlint project init` | [Project init](docs/cli.md#sattlint-project-init) |
| Upgrade a version 1 project | `sattlint project migrate` | [Project migrate](docs/cli.md#sattlint-project-migrate) |
| List selectable analyzers | `sattlint analyzers list` | [Analyzers list](docs/cli.md#sattlint-analyzers-list) |
| Run analyzers | `sattlint analyze` | [Analyze](docs/cli.md#sattlint-analyze) |
| Query target structure without analyzing | `sattlint inspect` | [Inspect](docs/cli.md#sattlint-inspect) |
| Query a stored run | `sattlint findings` | [Findings](docs/cli.md#sattlint-findings) |
| Open one finding | `sattlint show` | [Show](docs/cli.md#sattlint-show) |
| List or inspect runs | `sattlint runs list`, `sattlint runs show` | [Runs](docs/cli.md#sattlint-runs) |
| Prune run history | `sattlint runs prune` | [Runs prune](docs/cli.md#sattlint-runs-prune) |
| Accept known findings | `sattlint baseline update` | [Baseline](docs/cli.md#sattlint-baseline) |
| Compare a run with the baseline | `sattlint baseline diff` | [Baseline diff](docs/cli.md#sattlint-baseline-diff) |
| Generate Change Review artifacts | `sattlint review` | [Review](docs/cli.md#sattlint-review) |
| Print the version and any cached update advisory | `sattlint --version` | [CLI reference](docs/cli.md) |

## Typical pipelines

A first analysis in a new checkout:

```bash
sattlint project check
sattlint analyzers list
sattlint analyze --fail-on warning --format json --output build/findings.json
```

A gate that fails only on new or more severe findings:

```bash
sattlint baseline update --project app.slproj
sattlint analyze --project app.slproj --baseline .sattlint-baseline.json --fail-on warning
```

A SARIF upload for code scanning:

```bash
sattlint analyze --format sarif --output build/sattlint.sarif
```

See [Adopting SattLint in CI](docs/consumer-ci.md) for the full workflow.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success, or no finding at or above the `--fail-on` threshold. |
| `1` | A finding crossed the threshold, a validation command reported an error, or Change Review was partial. |
| `2` | Usage, configuration, project, target-loading, or stored-run error. |
| `3` | Internal error. |
| `130` | Interrupted. |
| `141` | Broken pipe. |

## Project discovery

Every analysis command needs a `.slproj` project file. `--project PATH` accepts
a file or a directory with exactly one `.slproj`. Without it, SattLint walks up
from the current directory. Project path values are stored as absolute paths; a
relative value in an older file is resolved from the project file on load and
rewritten on the next save. Project settings merge over the user configuration.

The full rules, including the `.slproj` schema and the user configuration, are
in [Project files](docs/project-files.md) and
[Configuration](docs/configuration.md).

## Related surfaces

- [Interactive UI](docs/interactive-ui.md) for the non-headless shell.
- [Analyzers](docs/analyzers.md) for what each key reports.
- [Caching and runs](docs/caching-and-runs.md) for cache and history behavior.
- [SUPPORT.md](SUPPORT.md) for the stable and preview surfaces.
- [sattline-parser](https://github.com/SorenHJohansen/sattline-parser) for
  language parsing and parser-owned syntax validation.

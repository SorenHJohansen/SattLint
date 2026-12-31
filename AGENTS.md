# AGENTS.md

> Single AI control-plane entry for SattLint.
> Supporting docs are references, not parallel authorities.

## Public Repository

- This repository is public. Describe behavior, not origin.
- SattLint is unofficial. Use "SattLine" only to name the file format; do not imply affiliation with ABB.

## Codebase Exploration

- Use Semble for discovery before reading broadly or grepping: where something lives, who calls it, which analyzers or modules implement a behavior, which tests cover a seam, or what similar code already exists. Run one focused query, then navigate to the returned path and line instead of searching the same content again.
- In Code Mode, call `tools.semble.search({ query, repo: "<active checkout or worktree path>", content: "all" })` through `execute`, then use `find_related` on the best hit only when callers, tests, or similar implementations are needed. Point `repo` at the checkout or worktree being edited so uncommitted code is indexed.
- Use `read`, `grep`, `rg`, and `glob` when the target is already known: a file named by the task or plan, a single symbol or literal, a config key, or when a Semble query misses. Do not force Semble for a one-line lookup, and do not repeat a search it already answered.
- When a change crosses modules, name the discovery query and its top hit in the change summary, so the route can be checked without redoing the search.

## Quick Reference

**Purpose:** SattLint is a parser, analyzer, and validation toolchain for SattLine, with a CLI and a Textual terminal UI.
**Default workflow:** one chat owns routing, editing, validation, and summary unless the user explicitly asks for something else.
**Global authority:** this file is the root AI guide; compatibility docs must not add competing workflow rules.
**Communication:** terse and concrete.

## Project system

`.slproj` captures targets, directories, mode, and analyzer settings for one local configuration. Values are absolute paths, not portable between machines. Settings are merged over `~/.config/sattlint/config.toml` defaults.

- Commands: `sattlint project show|init|targets|check`, `review`, `baseline`, `runs`, `show`, `analyze`, `findings`, and `analyzers list`.
- `sattlint analyze` runs analyzers headlessly and emits JSON/NDJSON/text. `findings` and `show` query stored runs without re-analyzing.
- `--project PATH` selects an explicit project file; otherwise discovery walks up from CWD.
- Implementation lives in `src/sattlint/project/`: `types.py`, `io.py`, `models.py`.

## Repo Map

- Start from the owning file, symbol, failing command, or failing test.
- Prefer `.slproj` project files over editing `~/.config/sattlint/config.toml` directly.
- For real-target debugging, check `~/.config/sattlint/config.toml` first; follow `program_dir`, `ABB_lib_dir`, `icf_dir`, and `other_lib_dirs` to the actual external SattLine libraries.
- Treat SattLine source files outside this repository root as read-only evidence; inspect them when needed, but do not edit them unless explicitly asked.
- Read only the matching `.github/instructions/*.md` files for the touched surface.
- Use `AGENTS_REFERENCE.md` for owner routing, validation routes, or gate details; use `ARCHITECTURE.md` for layering and runtime boundaries.
- Key docs: `AGENTS_REFERENCE.md`, `ARCHITECTURE.md`, `docs/README.md`, `.github/instructions/*.md`.

## SattLine Semantics

- A module type is always instantiated in the program or library that declares it. It may have no invocation anywhere else.
- A target-owned module type therefore always has an instance inside the analyzed picture. A `TypeDef:` path that still has no instance after the target rewrite names dependency code outside the analyzed scope, so analyzers drop it instead of reporting it. Do not add a special case that keeps an uninvoked target-owned type: that state does not exist.

## Critical Invariants

- Keep `AGENTS.md` as the only root AI authority (AGENTS_REFERENCE.md core-beliefs #2).
- Start from the owning seam. Run focused executable validation before widening.
- Parser-owned syntax validation stays strict (see the external `sattline-parser` tool); no silent fallback behavior.
- Do not add fallback or legacy compatibility code unless it is strictly required by a documented supported contract. Prefer failing loudly with a clear error over guessing, probing, or silently degrading. Remove existing fallback and legacy paths when touching the owning seam.
- Use Semble for codebase discovery before broad reading or grepping, then use targeted `read`, `grep`, `glob`, or `find` for known paths and exact lookups.
- Follow core-beliefs typing discipline (#14, #26, #27, #29): objects over dicts/tuples, no avoidable `Any`, Pyright strict-clean, typed dispatch over reflection.
- Right solution, not the safe solution (#28); root-cause fixes over compatibility shims (#25).
- Keep files at reasonable seams; prefer smaller focused modules over one giant file (core-beliefs #16/#17).
- Treat 100% focused coverage as the bar for the touched slice (core-beliefs #15).
- Use repo venv commands or existing VS Code tasks for executable proof.
- Use markdown links for workspace file and line references.

## Workflow

- Go from `AGENTS.md` to the owner file or failing command immediately.
- Load `AGENTS_REFERENCE.md` or `ARCHITECTURE.md` only when local routing is still unclear.
- Make the smallest grounded edit that tests the current hypothesis.
- Run the first focused validation immediately after the first substantive edit.
- Widen to Ruff, Pyright, `ruff format --check`, or pre-commit only after the local check passes.
- During edits, use `/fast`: focused pytest with `-x --no-cov`, UI snapshots when layout changed, and Ruff plus Pyright on changed files only.
- Run full Ruff, full Pyright, the full pytest suite, coverage, and `scripts/typing_budget.py --update` once, after the last substantive edit.
- Do not rerun the full suite after every small edit.
- Treat `tests/app/test_app_textual_snapshots.py` as the first UI check.
- Use `/fast` for the focused iteration loop, `/verify` for the full check ladder, and `/review` for a read-only review by the `sattlint-reviewer` subagent.
- Major work gets one reviewer pass, not a review loop. Treat a multi-file change, a new public seam, or an analyzer behavior change as major. Apply the findings, re-run `/verify`, and stop. Request a second review only when the user asks for one.
- Every parser upgrade phase ends with a review pass and a commit on the migration branch.
- `.opencode/agents/` holds the reviewer subagent. `.opencode/commands/` holds `fast`, `verify`, `review`, and `release`.
- The pull request template is the smallest checklist a change must satisfy.

## CI Gates (Easy to Miss)

These gates fail CI if not handled. They are enforced by tests, not by pre-commit.

### Analyzer cache version bumps

`tests/cache/test_analyzer_cache_versions.py` fingerprints each analyzer's
implementation. When you change code inside `src/sattlint/analyzers/` (excluding
wiring files like `_registry_spec_templates.py`), you MUST:

1. Bump the analyzer's `version` marker in `src/sattlint/analyzers/_registry_spec_templates.py`
   (use a date-based format like `2026-12-31-descriptive-name-1`)
2. Run the test to get the new digest from the failure message:
   `PYTHONPATH=src .venv/bin/python -m pytest tests/cache/test_analyzer_cache_versions.py -x --no-cov -q`
3. Update the digest pin in `PINS` in `tests/cache/test_analyzer_cache_versions.py`

The test failure message tells you exactly which analyzers changed and what
their new digests are.

### Typing budget ledger

`typing-budget.json` tracks type complexity per file. After changing any file
with type annotations, run:

```bash
PYTHONPATH=src .venv/bin/python scripts/typing_budget.py --update
```

Then verify: `PYTHONPATH=src .venv/bin/python -m pytest tests/test_typing_budget.py -x --no-cov -q`

## Standing Directives

These override all other guidance. They apply to every session.

1. **ALWAYS fix the root cause of an issue.** Never paper over symptoms with
   timeout increases, budget bumps, retries, or workarounds. Investigate why
   the issue occurs and fix that.
2. **ALWAYS fix an issue, even if it was pre-existing or not your fault.**
   Do not say "this was already broken" and move on. Fix it.
3. **Do not stop until the PR is merged.** Keep fixing CI failures, addressing
   review comments, and resolving conflicts until the PR merges.

## Guardrails

- Do not broaden changes aimlessly.
- Do not modify SattLine source files outside this repository unless explicitly requested.
- Do not preserve temporary compatibility seams unless the phase plan still requires them.
- Do not keep parallel AI workflow docs with independent rules.
- Do not skip focused validation when a narrower executable check exists.
- Use Semble for discovery before broad reading or grepping; targeted reads and exact lookups may use `read`, `grep`, `glob`, or `find`.
- **Platform-specific code**: POSIX-only APIs (`signal.SIGKILL`, `os.killpg`, `os.getpgid`, `select.POLLHUP`, `select.POLLERR`, `select.poll()`, `pty.*`, `fcntl.*`, `termios.*`, `prctl`) must be inside `os.name == "nt"` / `os.name != "nt"` guards. Pyright understands `os.name` guards and narrows types correctly. Do NOT use `getattr`/`cast` fallbacks. A pre-commit hook (`scripts/check-posix-apis.sh`) rejects violations. Test files named `*_posix.py` are excluded from Windows collection via `conftest.py`.

## Prohibited Actions (enforced by hooks)

| Action | Enforcement |
|--------|-------------|
| AI attribution trailers in commits | `commit-msg` hook rejects |
| Push with uncommitted changes | `pre-push` hook rejects |
| Creating git tags without authorization | Manual process only; `scripts/hooks/git-tag.sh` always fails |
| POSIX-only APIs outside `os.name` guards | `check-posix-apis.sh` pre-commit hook |
| Test timeout increases | `check-timeout-increase.sh` pre-commit hook |
| Using `sleep` for CI polling | Convention; use `gh pr checks --watch` or `wait` tool |
| Stacking PRs | Convention; each PR targets `main` independently |
| `rm -rf` | System gate blocks; use `trash-put` |

## Required Before Actions

| Before... | Do... |
|-----------|-------|
| Implementing a feature | Read the relevant plan document in `plans/` |
| Running benchmarks | Run `scripts/verify-env.sh` to verify venv resolution |
| Pushing | Verify `git status` is clean |
| Creating a PR | Ensure it targets `main`, not another feature branch |
| Adding platform-specific code | Use `os.name` guards, not `sys.platform` + `getattr`/`cast` |
| Writing tests that call `sys.stdin.fileno()` | Use `tests/helpers/stdin_mock.py` |

## Internal Identifiers

- Never include internal identifiers in anything a human reads: chat replies, code comments, docstrings, commit messages, pull request descriptions, GitHub comments, documentation, fixtures, test names, and user-facing output.
- Internal identifiers include private symbol names, internal rule IDs and finding kinds, internal enum values, ticket or issue numbers, build numbers, code addresses, and non-public customer, library, or project names.
- Describe behavior in plain language and use the documented user-facing label. Keep machine IDs inside machine-readable JSON when a consumer needs them.
- Public names are fine: repository file paths, public API names, and documented labels.

Last Updated: 2026-12-22

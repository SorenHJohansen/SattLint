# AGENTS.md

> Single AI control-plane entry for SattLint. Supporting docs are references, not parallel authorities.

## Public Repository

Public repo. Describe behavior, not origin. SattLint is unofficial; do not imply ABB affiliation.

## Quick Reference

**Purpose:** SattLine analysis, validation, reporting, and Change Review toolchain, with CLI and Textual TUI.
**Authority:** This file is the root AI guide. No competing workflow docs.
**Communication:** Terse and concrete.

## Codebase Exploration

- Use Semble for discovery before broad reading: `tools.semble.search({ query, repo: "<checkout>", content: "all" })`. One focused query, then navigate to results. Use `find_related` only when callers/tests are needed.
- Use `read`, `grep`, `rg`, `glob` for known files, exact symbols, config keys, or a Semble miss.
- Do not include Semble search queries or top-hit results in replies unless the user asks for them.

## Project System

`.slproj` captures targets, directories, mode, analyzer settings. Absolute paths, merged over `~/.config/sattlint/config.toml`.

- Commands: `sattlint project show|init|targets|check`, `review`, `baseline`, `runs`, `show`, `analyze`, `findings`, `analyzers list`.
- `--project PATH` selects explicit project; otherwise walks up from CWD.
- Implementation: `src/sattlint/project/`.

## SattLine Semantics

- A module type is always instantiated where declared. A `TypeDef:` path with no instance after target rewrite names dependency code outside analyzed scope; analyzers drop it. Do not add special cases for uninvoked target-owned types.
- Datecodes are authoritative. Equal effective datecodes prove unchanged content. Do not add per-declaration source hashing to "verify" this. Cache keys based on datecode digests are correct by construction.

## Critical Invariants

- Start from the owning seam. Run focused validation before widening.
- Parser-owned syntax validation stays strict; no silent fallback.
- No fallback/legacy code unless required by a documented contract. Fail loudly over guessing. Remove existing fallbacks when touching the owning seam.
- Typing: objects over dicts/tuples, no avoidable `Any`, Pyright strict-clean, typed dispatch over reflection.
- Right solution over safe solution; root-cause fixes over compatibility shims.
- Prefer smaller focused modules. 100% focused coverage for touched slices.
- Use markdown links for file/line references.

## Workflow

- Go from AGENTS.md to owner file or failing command immediately.
- Smallest grounded edit, then first focused validation immediately.
- Widen to Ruff, Pyright, pre-commit only after local check passes.
- `/fast`: focused pytest `-x --no-cov`, Ruff+Pyright on changed files. `/verify`: full ladder. `/review`: read-only reviewer subagent.
- Run full Ruff, Pyright, pytest, coverage, and `scripts/typing_budget.py --update` once after last edit.
- Major work (multi-file, new public seam, analyzer behavior change) gets one reviewer pass. Apply findings, re-run `/verify`, stop.
- PRs target `main`. PR template is the minimum checklist.

## CI Gates (Easy to Miss)

Enforced by tests, not pre-commit.

### Analyzer cache version bumps

`tests/cache/test_analyzer_cache_versions.py` fingerprints analyzer implementations. When changing code in `src/sattlint/analyzers/` (excluding wiring files):

1. Bump the analyzer's `version` in `_registry_spec_templates.py` (format: `YYYY-MM-DD-description-N`)
2. Run the test, get new digest from failure message
3. Update the digest in `PINS` in the test file

### Typing budget

After changing files with type annotations:

```bash
PYTHONPATH=src .venv/bin/python scripts/typing_budget.py --update
```

## Standing Directives

1. **ALWAYS fix root cause.** No timeout increases, budget bumps, retries, or workarounds.
2. **ALWAYS fix issues**, even pre-existing ones. Do not say "already broken" and move on.
3. **Do not stop until PR is merged.** Keep fixing CI, reviews, conflicts.

## Guardrails

- Do not broaden changes aimlessly or modify SattLine source outside this repo.
- Do not preserve temporary compatibility seams or parallel AI workflow docs.
- Do not skip focused validation when a narrower check exists.
- **POSIX-only APIs** (`signal.SIGKILL`, `os.killpg`, `os.getpgid`, `select.POLLHUP`, `select.POLLERR`, `select.poll()`, `pty.*`, `fcntl.*`, `termios.*`, `prctl`) must be inside `os.name == "nt"` / `os.name != "nt"` guards. No `getattr`/`cast` fallbacks. `scripts/check-posix-apis.sh` rejects violations. `*_posix.py` test files are excluded on Windows.

## Prohibited Actions

| Action | Enforcement |
|--------|-------------|
| AI attribution trailers | `commit-msg` hook |
| Push with uncommitted changes | `pre-push` hook |
| Git tags without authorization | `scripts/hooks/git-tag.sh` always fails |
| POSIX APIs outside `os.name` guards | `check-posix-apis.sh` |
| Test timeout increases | `check-timeout-increase.sh` |
| `sleep` for CI polling | Convention; use `gh pr checks --watch` |
| Stacking PRs | Convention; each targets `main` |
| `rm -rf` | System gate; use `trash-put` |

## Required Before Actions

| Before... | Do... |
|-----------|-------|
| Implementing a feature | Read relevant docs in `docs/` |
| Running benchmarks | Run `scripts/verify-env.sh` |
| Pushing | Verify `git status` is clean |
| Creating a PR | Ensure it targets `main` |
| Platform-specific code | Use `os.name` guards, not `sys.platform` + `getattr`/`cast` |
| Tests calling `sys.stdin.fileno()` | Use `tests/helpers/stdin_mock.py` |

## Internal Identifiers

Never include internal identifiers (private symbol names, internal rule IDs, finding kinds, enum values, ticket/issue numbers, build numbers, code addresses, non-public customer/library/project names) in anything human-readable: chat, code comments, docstrings, commits, PRs, docs, fixtures, test names, user-facing output. Describe behavior in plain language. Public names (file paths, public API names, documented labels) are fine.

Last Updated: 2026-12-31

---
name: review
description: "Review SattLint changes without editing"
user-invocable: true
---

Prefer delegating this review to the `sattlint-reviewer` subagent (spawn it with
config_name `sattlint-reviewer`); the checklist below is its instruction set.

Review the scope in the user's message after the command name. If it is empty,
review the uncommitted changes and the current branch diff against `main`.

Report findings in severity order with `file:line` references. Do not edit files.

Check:

1. Analyzer behavior, including references or writes that became invisible.
2. Parser boundary, import doors, and the exact parser pin.
3. Test evidence from real parser output.
4. Cache version when AST semantics or graphics attachments changed.
5. Changelog and matching instruction docs.
6. Public repository wording and dash punctuation.

Return only `severity path:line: issue` per finding, or exactly `No findings`.
Do not restate clean checklist categories, file summaries, or parent verification
commands. Mention a command only when it is required to explain a blocker.

---
name: release
description: "Prepare a SattLint release"
user-invocable: true
---

Prepare the release named in the user's message after the command name for
SattLint. Treat that text as the calendar version (`YYYY.M.N`). If it is empty,
derive the next version from `src/sattlint/__version__.py` and `CHANGELOG.md`,
then propose it before changing files.

Checklist:

1. Read `AGENTS.md`, `AGENTS_REFERENCE.md`, and the current `CHANGELOG.md`.
2. Confirm the version is not already released.
3. Confirm the parser pin matches the supported parser release.
4. Update `src/sattlint/__version__.py`.
5. Move the `Unreleased` entries under the new version and date, and leave a
   fresh `Unreleased` section.
6. Run the full verification ladder from `/verify`.
7. Build the artifacts with `python -m build` and run
   `python -m twine check dist/*`.
8. Smoke-test the built wheel in a clean environment.
9. Propose the exact tag and publish commands before running them. A `v*` tag
   push publishes to PyPI, so verify the release commit, changelog, and
   artifacts before pushing the tag.

Feature-branch commits, pushes, and the pull request follow the repository
workflow. Do not create the release tag or publish until the release version
and artifacts are verified.

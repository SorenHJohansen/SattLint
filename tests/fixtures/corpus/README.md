# Corpus Fixtures

This directory holds the analyzer corpus. Language-validation fixtures live in
the `sattline-parser` repository, whose validation manifest is the rule oracle;
this corpus never duplicates them.

Layout:

- `valid/` for fixtures that load and expose a documented analyzer result
- `edge_cases/` for high-risk semantics and parser corner cases
- `semantic/workspace/` for workspace-only semantic corpus fixtures
- `semantic/analyzer/` for analyzer-only corpus fixtures
- `semantic/shared/` for corpus fixtures reused by both workspace and analyzer manifests
- `project/` for multi-unit `.slproj` fixtures loaded through the production pipeline
- `manifests/` for the corpus manifests

Families:

- An `analyzer-<key>` manifest names one `.s` target and one analyzer.
- A `workspace` manifest names one `.s` target and runs every selectable
  analyzer over it.
- A `project` manifest names a `.slproj` and runs the selected analyzers over
  every configured target, including library targets and their reverse
  consumers.

Manifest shape, analyzer family:

```json
{
  "case_id": "analyzer-comment-code",
  "target_file": "../semantic/analyzer/CommentedCode.s",
  "mode": "analyzer-comment-code",
  "expectation": {
    "expected_finding_ids": ["comment_code"],
    "artifact_fragments": {
      "status.json": {
        "analyzer_key": "comment-code"
      },
      "summary.json": {
        "analyzer_key": "comment-code",
        "finding_count": 1,
        "rule_counts": {
          "comment_code": 1
        }
      }
    },
    "forbidden_finding_ids": ["corpus.execution-error", "syntax.parse"]
  },
  "required_artifacts": ["findings.json", "status.json", "summary.json"]
}
```

`expected_finding_ids` lists the finding ids the analyzer must emit, and
`forbidden_finding_ids` lists ids it must never emit for that target. The
analyzer runner compares the full `rule_counts` counter, so an extra finding
fails the case.

Manifest shape, workspace family:

```json
{
  "case_id": "semantic-dead-overwrite",
  "target_file": "../semantic/workspace/DeadOverwrite.s",
  "mode": "workspace",
  "expectation": {
    "expected_finding_ids": ["semantic.dead-overwrite"],
    "artifact_fragments": {
      "status.json": {
        "missing_dependency_count": 0
      },
      "summary.json": {
        "finding_count": 1,
        "rule_counts": {
          "semantic.dead-overwrite": 1
        }
      }
    },
    "forbidden_finding_ids": ["corpus.execution-error", "syntax.parse"]
  }
}
```

Workspace manifests state rules in the corpus vocabulary, for example
`semantic.never-read-write`; `tests/corpus/corpus_rules.py` is the one
translation to the analyzer finding id. `rule_counts` is exact: every finding
the run emits must be named. `finding_count` is the full run total. A case
whose purpose is deliberately narrower may list ids in
`unpinned_finding_ids`; every entry there must actually be emitted, so a stale
entry fails.

Manifest shape, project family:

```json
{
  "case_id": "project-cross-unit-chain",
  "mode": "project",
  "project_file": "../project/cross-unit/chain/project.slproj",
  "expectation": {
    "exit_status": 0,
    "selected_analyzers": ["variables", "datatype-fields", "moduletype-usage"],
    "targets": [
      {
        "name": "App",
        "is_library": false,
        "loaded_units": ["App", "LeafLib", "MiddleLib"],
        "missing_dependencies": [],
        "rule_counts": {},
        "finding_count": 0
      }
    ],
    "total_finding_count": 0,
    "forbidden_finding_ids": [],
    "forbidden_paths": [],
    "failures": []
  }
}
```

Project counts are exact per target and for the whole run. The runner also
asserts the selected analyzer list, target order, program or library
classification, the loaded unit closure, unavailable libraries, declared load
failures, and forbidden finding ids or module-path prefixes.

Execution:

- `tests/test_corpus_analyzers.py` loads every `analyzer-` manifest, runs the
  named analyzer over the target, and asserts the full finding counter and
  summary count against the expectation.
- `tests/corpus/test_workspace_corpus.py` loads every `workspace` manifest
  through the production project loader, runs every selectable analyzer, and
  asserts the exact rule counts, the run total, and the missing dependency
  count. A fixture that cannot meet its manifest yet is listed in
  `SCHEMA_ONLY_WORKSPACE_CASES` with a `blocked_by` category of `load`,
  `missing-dependency`, or `finding-expectation`. The suite re-checks every
  entry, so a case that starts passing, or fails for a different reason, must
  leave or update the list.
- `tests/corpus/test_project_corpus.py` loads every `project` manifest through
  `load_project`, `to_default_merged_config_dict`, and
  `collect_checks_result`. It never reads the developer configuration, and its
  counts have no subset escape hatch.
- `tests/analyzers/test_cross_unit_resolution.py` locks the resolver behavior
  behind the cross-unit fixtures: a library that depends on another library
  that a program depends on, a private type that a consumer must not reach, a
  private and public twin with the same name, and two roots that declare one
  name.
- `tests/corpus/test_analyzer_family_files.py` runs one real `.s` fixture per
  file-driven analyzer family, plus a shared clean control, and pins the exact
  family findings. The `icf` family is configuration-driven and is recorded as
  such instead of being given an `.s` fixture. Its own project fixture lives in
  `semantic/analyzer/icf/`: a program and two units in one library root that
  declare the module types and record the ICF paths resolve through, plus a
  channel file with in-scope and out-of-scope lines.
  `tests/analyzers/test_icf_corpus.py` loads that fixture through the
  production loader and pins the dependency chain and the findings.
- `tests/corpus/test_manifest_schema.py` validates every manifest under
  `manifests/`: it parses (rejecting duplicate JSON keys), requires the fields
  its family needs, names an existing fixture, resolves every analyzer key and
  rule label, rejects duplicate or negative counts, and requires each manifest
  to belong to exactly one runner. It does not run analyzers.
- Analyzer manifests may point at `semantic/analyzer/`, `semantic/shared/`,
  `valid/`, or a specialized fixture tree such as
  `tests/fixtures/analyzer_guardrails/`.

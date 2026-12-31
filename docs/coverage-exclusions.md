# Coverage exclusions

The reviewed exclusion register records every source pragma site the coverage
gate does not measure. Each row names a file, location, reason, and wave.

## Exclusion register

Approved only for foreign-platform code, optional-dependency import fallbacks,
`TYPE_CHECKING` blocks, interpreter entry guards, and typed protocol stubs.
Every entry needs file, location, reason, and wave. A location is one or more
line numbers, or a backticked fragment of the pragma line when a line number is
not stable; `tests/test_coverage_register.py` accepts either form and fails when
a fragment no longer appears on a coverage pragma line.

| File | Location | Reason | Wave |
| --- | --- | --- | --- |
| `config/io.py` | 159, 251, 256 | A validated section is either a table or absent; validation rejects `None` and `normalize` always returns a table. | 1 |
| `config/string_capacities.py` | 141 | Value guard repeats `_mapping_capacity_problems`, which runs immediately before extraction. | 1 |
| `runs/io.py` | `the preceding check guarantees mappings` | Guard also narrows the element type for the checker after an `all(...)` test. | 1 |
| `utils/_comment_scanning.py` | 295 | `next_ch` equals a non-empty quote, so the None arc cannot occur; the guard narrows the helper argument. | 1 |
| `reporting/variables_report.py` | 421 | The unknown-parameter-target kind is retired data: preserved for stored runs, deliberately omitted from the summary. The existing contract test asserts no section is shown. | 1 |
| `__main__.py` | 5 | `python -m sattlint` entry guard; a subprocess test proves the exit path but the parent coverage run cannot record it. | 7 |
| `analyzers/dataflow/_dataflow_conditions.py` | 165, 197, 227, 319 | Defensive fallbacks for a compare operator, UNKNOWN literal, raw float, and a ternary-parts disagreement that no producer creates. | 4 |
| `analyzers/dataflow/_dataflow_condition_facts.py` | 36, 68 | Produced compare facts use only `==` and `<>`. | 4 |
| `analyzers/dataflow/_dataflow_issue_reporting.py` | 144 | Every grouped entry is created with one of its three lists populated. | 4 |
| `analyzers/dataflow/_dataflow_state.py` | 344, 354 | Pending writes are filtered before the pop; nothing mutates the map in between. | 4 |
| `analyzers/icf/__init__.py` | 228, 965 | Resolved non-empty paths end on a module node; validation already proved the leaf datatype resolves. | 5 |
| `analyzers/shared/_validators.py` | 110 | The bounded-literal arm is reachable only for `str` literals, which take the preceding branch. | 5 |
| `analyzers/string_usage/_checks.py` | 260 | String declarations always resolve a capacity. | 5 |
| `analyzers/reset_contamination/__init__.py` | 147 | The visited-set guard is populated before the active-set guard. | 5 |
| `analyzers/same_cycle.py` | 199, 308 | Every walked path is registered; root typedefs are unique. | 5 |
| `analyzers/_registry_dispatch.py` | 70, 71 | Registry wrapper exercised through the registry entry point. | 5 |
| `core/string_inference/engine.py` | 479, 503, 859 | Literal bindings always carry a target name, contexts are built from module code, and unary operators are `+` or `-`. The guards narrow the Optional and enum types for the checker. | 5 |
| `change_review/semantic_diff.py` | 842, 870, 1055 | Connection and module unions guarantee one side; add/remove arms already returned. | 6 |
| `change_review/review.py` | 106, 341, 346 | Earlier guards bound the span; one coalesced location and one block always exist. | 6 |
| `change_review/source.py` | 151, 213 | Lines require a display document; `split_source_lines` always yields at least one line. | 6 |
| `change_review/impact.py` | 169, 306, 312, 368 | Touch-index identities and block maps come from one version; a context always names a containing object. | 6 |
| `project/targets.py` | `ordered roots drop duplicate real paths`, `same file reached through two roots` | Ordered roots drop a root whose real path repeats an earlier one, and the same file can be reached through two roots. | 6 |
| `project/models.py` | 108 | `to_config_dict` always supplies an `analysis` mapping. | 6 |
| `cache/__init__.py` | `Windows has no user ids` | Windows has no user ids, so the fallback names the default writer for the cache key path. | post-8 |
| `ui/_app_textual_actions.py` | `runtime-only fallback` | Runtime-only fallback in the action worker; a handler failure is reported through the UI. | post-8 |
| `ui/_app_textual_widgets.py` | `only reached on an unsupported Textual install` | Private Textual import guard; it only runs on a Textual version outside the pinned `>=8.2.7,<9` range. | post-8 |
| `plugins/verification.py` | `module execution entry point` | Module execution entry guard for `python -m sattlint.plugins.verification`. | post-8 |

Resolved after Wave 8:

- `analyzers/sfc/_sfc_guard_logic.py` — the compare algebra is wired. A
  `Compare` condition now normalizes through `_normalize_compare_guard`, so
  reordered equivalent guards such as `Mode < 2` and `2 > Mode` are reported as
  duplicates. The SFC report-cache marker is bumped.
- `core/_semantic_helpers.py` — the five formatting/query helpers are kept as
  the internal surface. They have no in-tree caller today, but they are covered
  by behavior tests and are the documented formatting seam rather than dead
  code.
- `application/cancellation.py`, `core/terminal.py`, and `__main__.py` — the
  POSIX and wrapper paths are tested; the foreign-platform and interpreter
  entry branches are in the exclusion register above.

No blanket file exclusions are planned.

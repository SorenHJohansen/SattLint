"""Headless CLI parser and dispatch.

``sattlint`` with no arguments launches the Textual shell when stdin and stdout
are terminals; otherwise it prints the usage and exits 2. Every subcommand here
is non-interactive, writes machine-readable data to stdout, and never prompts.
The parser is intentionally small: project inspection, analysis, and querying
stored runs.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import sys
from collections.abc import Callable
from typing import NoReturn, Protocol, cast

from ..__version__ import __version__
from ..utils.terminal_text import sanitize_terminal_text

EXIT_SUCCESS = 0
EXIT_USAGE_ERROR = 2

_MACHINE_OUTPUT_FORMATS = frozenset({"json", "ndjson", "sarif"})

AppCommandFn = Callable[[argparse.Namespace], int | None]

_machine_logging_suppressed = False


def _suppress_last_resort_logging() -> None:
    """Keep machine-readable stderr free of log records.

    Python's logging last-resort handler writes WARNING and ERROR records to
    stderr when no handler is configured. Headless JSON and NDJSON commands
    need stderr to carry only their error envelope, so a no-op root handler is
    installed once for those formats.
    """
    global _machine_logging_suppressed
    if _machine_logging_suppressed:
        return
    logging.getLogger().addHandler(logging.NullHandler())
    _machine_logging_suppressed = True


class _SubParserAction(Protocol):
    def add_parser(self, name: str, /, *, help: str | None = None) -> argparse.ArgumentParser: ...


class _UsageError(Exception):
    """A usage failure raised by the parser before a namespace exists.

    It stays independent of the output module so ``--help`` and ``--version``
    never import the command tree just to report a usage mistake.
    """

    def __init__(self, message: str, *, code: str = "usage_error", exit_code: int = EXIT_USAGE_ERROR) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.exit_code = exit_code


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise _UsageError(message, code="usage_error", exit_code=EXIT_USAGE_ERROR)


class _VersionAction(argparse.Action):
    """Print the version and any cached update advisory, without a network call."""

    def __init__(
        self,
        option_strings: list[str],
        dest: str,
        *,
        version: str = __version__,
        help: str | None = None,
    ) -> None:
        super().__init__(option_strings, dest, nargs=0, help=help)
        self._version = version

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        from ..config.paths import config_path_location  # noqa: PLC0415
        from ..utils.update_cache import cached_update_notice, updates_enabled_in_config  # noqa: PLC0415

        print(f"sattlint {self._version}")
        if updates_enabled_in_config(config_path_location()):
            notice = cached_update_notice()
            if notice is not None:
                print(sanitize_terminal_text(notice))
        parser.exit()


def _add_output_args(
    parser: argparse.ArgumentParser,
    *,
    formats: tuple[str, ...] = ("json", "text"),
) -> None:
    parser.add_argument(
        "--format",
        choices=formats,
        default="text",
        help="Output format. Use json for machine-readable data.",
    )
    parser.add_argument("--output", metavar="PATH", help="Write output to PATH instead of stdout.")
    parser.add_argument("--quiet", action="store_true", help="Suppress progress and diagnostic output on stderr.")


def _add_project_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", metavar="PATH", help="Path to a .slproj file or a directory containing one.")


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer value: {value!r}") from None
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return parsed


def _build_project_parser(subparsers: _SubParserAction) -> None:
    project_parser = subparsers.add_parser("project", help="Inspect a .slproj project.")
    project_sub = project_parser.add_subparsers(dest="project_command", required=True)
    show = project_sub.add_parser("show", help="Show the resolved project.")
    _add_project_arg(show)
    _add_output_args(show)
    targets = project_sub.add_parser("targets", help="List configured targets with their kind and resolved path.")
    _add_project_arg(targets)
    _add_output_args(targets)
    check = project_sub.add_parser("check", help="Validate the project schema, roots, and targets without analysis.")
    _add_project_arg(check)
    _add_output_args(check)
    init = project_sub.add_parser("init", help="Create a minimal version 2 project file.")
    init.add_argument(
        "path",
        nargs="?",
        default=None,
        metavar="PATH",
        help="Directory or .slproj path; default is the current directory.",
    )
    _add_output_args(init)
    migrate = project_sub.add_parser(
        "migrate",
        help="Upgrade a version 1 project file to the current version in place.",
    )
    _add_project_arg(migrate)
    _add_output_args(migrate)


def _build_analyzers_parser(subparsers: _SubParserAction) -> None:
    analyzers_parser = subparsers.add_parser("analyzers", help="List analyzer metadata.")
    analyzers_sub = analyzers_parser.add_subparsers(dest="analyzers_command", required=True)
    listing = analyzers_sub.add_parser("list", help="List analyzers, keys, and categories.")
    _add_output_args(listing)


def _build_analyze_parser(subparsers: _SubParserAction) -> None:
    parser = subparsers.add_parser("analyze", help="Run analyzers headlessly.")
    _add_project_arg(parser)
    parser.add_argument(
        "--analyzer",
        action="append",
        default=[],
        metavar="KEY",
        help="Analyzer key to run; repeatable. Overrides the project's analyzers list.",
    )
    parser.add_argument(
        "--target", action="append", default=[], metavar="NAME", help="Analyze only this target; repeatable."
    )
    parser.add_argument(
        "--module",
        action="append",
        default=[],
        metavar="PREFIX",
        help=(
            "Only report findings at or below this module path; repeatable. Only the report is filtered: the "
            "stored run keeps every analyzed finding, and a prefix that matches none exits 2."
        ),
    )
    parser.add_argument("--no-cache", action="store_true", help="Ignore stored analyzer reports for this run.")
    parser.add_argument(
        "--prewarm",
        action="store_true",
        help=(
            "Populate the per-unit result cache without writing a run record. "
            "Runs all selected analyzers, writes cache entries, and exits."
        ),
    )
    parser.add_argument(
        "--cache-read-only",
        action="store_true",
        help=(
            "Open the per-unit result cache for reading only: no writes, no eviction, no key creation. "
            "Also activates automatically when the cache directory is not writable."
        ),
    )
    parser.add_argument(
        "--refresh-ast",
        action="store_true",
        help="Load each target through the parser instead of reporting a cached target without loading its project.",
    )
    parser.add_argument("--no-save", action="store_true", help="Do not save the run to run history.")
    parser.add_argument(
        "--fail-on",
        choices=("error", "warning", "any", "none"),
        default="any",
        help=("Exit 1 at or above this severity: error, warning, or any finding; none always exits 0."),
    )
    parser.add_argument(
        "--baseline",
        metavar="PATH",
        help=(
            "Compare filtered findings with a checked-in baseline and fail only on new or more severe "
            "findings at the --fail-on threshold."
        ),
    )
    parser.add_argument(
        "--progress",
        action="store_true",
        help="Emit machine-readable progress records on stderr while the run is in progress.",
    )
    parser.add_argument(
        "--diagnostics",
        choices=("full", "summary", "none"),
        default="full",
        help=(
            "Detail of the human-readable report on stderr. full writes each report body, summary writes one "
            "line per analyzer with its finding count, and none writes no report body. Findings on stdout are "
            "unaffected."
        ),
    )
    parser.add_argument(
        "--run-id-file",
        metavar="PATH",
        help="Write the saved run id to PATH after the run is stored, so a caller need not read the output file.",
    )
    parser.add_argument("--internal-result-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--include-parser-diagnostics",
        action="store_true",
        help=(
            "Include the sites of parser diagnostics accepted without a finding in parser_diagnostics. "
            "Default output omits them."
        ),
    )
    _add_output_args(parser, formats=("json", "ndjson", "sarif", "text"))


def _build_prewarm_parser(subparsers: _SubParserAction) -> None:
    parser = subparsers.add_parser("prewarm", help=argparse.SUPPRESS)
    _add_project_arg(parser)
    parser.add_argument("--analyzer", action="append", default=[], metavar="KEY")
    parser.add_argument("--quiet", action="store_true")


def _build_review_parser(subparsers: _SubParserAction) -> None:
    parser = subparsers.add_parser(
        "review",
        help="Generate HTML Change Review reports without the interactive UI.",
    )
    _add_project_arg(parser)
    parser.add_argument(
        "--target",
        action="append",
        default=[],
        metavar="NAME",
        help="Review only this target; repeatable. Defaults to every configured target.",
    )
    parser.add_argument(
        "--output-dir",
        metavar="PATH",
        help="Directory for the review artifacts. Defaults to the configured Change Review directory.",
    )
    _add_output_args(parser)


def _build_findings_parser(subparsers: _SubParserAction) -> None:
    parser = subparsers.add_parser("findings", help="Query findings from a stored run.")
    _add_project_arg(parser)
    parser.add_argument(
        "--run",
        default="latest",
        metavar="ID",
        help="Run ID, unique prefix, or 'latest'. 'latest' resolves within the project.",
    )
    parser.add_argument(
        "--analyzer", action="append", default=[], metavar="KEY", help="Filter by analyzer key; repeatable."
    )
    parser.add_argument("--target", action="append", default=[], metavar="NAME", help="Filter by target name.")
    parser.add_argument(
        "--module",
        action="append",
        default=[],
        metavar="PREFIX",
        help="Filter by module path prefix, e.g. Root.A (matches descendants).",
    )
    parser.add_argument("--exact-module", action="store_true", help="Require an exact module path match.")
    parser.add_argument(
        "--kind",
        action="append",
        default=[],
        metavar="KIND",
        help="Filter by finding kind or its documented label; repeatable. An unknown value exits 2.",
    )
    parser.add_argument(
        "--exclude-kind",
        action="append",
        default=[],
        metavar="KIND",
        help="Exclude a finding kind or its documented label; repeatable. An unknown value exits 2.",
    )
    parser.add_argument(
        "--min-severity",
        choices=("error", "warning", "info"),
        default=None,
        metavar="SEVERITY",
        help="Keep only findings at or above this severity: error, warning, or info.",
    )
    parser.add_argument(
        "--fields",
        action="append",
        default=[],
        metavar="FIELD",
        help=("Limit finding JSON to these fields; repeatable or comma-separated. Applies to json and ndjson output."),
    )
    parser.add_argument(
        "--group-by",
        choices=("none", "module", "analyzer", "target", "kind"),
        default="none",
        help="Also return grouped counts for the selected findings.",
    )
    parser.add_argument(
        "--limit", type=_non_negative_int, metavar="N", help="Return at most N findings after filtering."
    )
    _add_output_args(parser, formats=("json", "ndjson", "sarif", "text"))


def _add_inspect_target_args(parser: argparse.ArgumentParser) -> None:
    _add_project_arg(parser)
    parser.add_argument(
        "--target",
        required=True,
        metavar="NAME",
        help="Configured target to inspect.",
    )
    parser.add_argument(
        "--refresh-ast",
        action="store_true",
        help="Load the target through the parser; its per-file AST cache is validated against the source bytes.",
    )
    _add_output_args(parser, formats=("json", "ndjson", "text"))


def _add_inspect_limit_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--limit", type=_non_negative_int, metavar="N", help="Return at most N records.")


def _add_inspect_module_filter_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--module",
        action="append",
        default=[],
        metavar="PREFIX",
        help="Only include records at or below this module path prefix; repeatable.",
    )


def _build_inspect_parser(subparsers: _SubParserAction) -> None:
    inspect_parser = subparsers.add_parser("inspect", help="Query project facts without running analyzers.")
    inspect_sub = inspect_parser.add_subparsers(dest="inspect_command", required=True)

    symbol = inspect_sub.add_parser("symbol", help="Find symbol definitions by name.")
    _add_inspect_target_args(symbol)
    symbol.add_argument("--name", required=True, metavar="QUERY", help="Symbol name or path suffix.")
    _add_inspect_limit_arg(symbol)

    references = inspect_sub.add_parser("references", help="Find references to a symbol.")
    _add_inspect_target_args(references)
    references.add_argument("--name", required=True, metavar="QUERY", help="Symbol name or path suffix.")
    _add_inspect_limit_arg(references)

    calls = inspect_sub.add_parser("calls", help="List builtin or procedure call signatures.")
    _add_inspect_target_args(calls)
    calls.add_argument("--name", default="", metavar="NAME", help="Call name; omit to list all calls.")
    _add_inspect_limit_arg(calls)

    modules = inspect_sub.add_parser("modules", help="List module instances and nested modules.")
    _add_inspect_target_args(modules)
    _add_inspect_module_filter_arg(modules)
    _add_inspect_limit_arg(modules)

    mappings = inspect_sub.add_parser("mappings", help="List parameter mappings.")
    _add_inspect_target_args(mappings)
    _add_inspect_module_filter_arg(mappings)
    _add_inspect_limit_arg(mappings)


def _build_show_parser(subparsers: _SubParserAction) -> None:
    parser = subparsers.add_parser("show", help="Show one finding by its stable ID.")
    parser.add_argument("finding_id", metavar="FINDING_ID")
    _add_project_arg(parser)
    parser.add_argument(
        "--run",
        default="latest",
        metavar="ID",
        help="Run ID, unique prefix, or 'latest'. 'latest' resolves within the project.",
    )
    parser.add_argument(
        "--context",
        type=_non_negative_int,
        metavar="N",
        default=None,
        help="Show N source lines before and after the finding line. Read-only; requires a source location.",
    )
    _add_output_args(parser, formats=("json", "markdown", "text"))


def _build_baseline_parser(subparsers: _SubParserAction) -> None:
    parser = subparsers.add_parser(
        "baseline",
        help="Accept known findings in a checked-in baseline and compare a run with it.",
    )
    baseline_sub = parser.add_subparsers(dest="baseline_command", required=True)
    update = baseline_sub.add_parser(
        "update",
        help="Rewrite the baseline from a stored run, accepting its findings and pruning stale entries.",
    )
    _add_project_arg(update)
    update.add_argument(
        "--run",
        default="latest",
        metavar="ID",
        help="Run ID, unique prefix, or 'latest'. 'latest' resolves within the project.",
    )
    update.add_argument(
        "--path",
        metavar="PATH",
        help="Baseline file. Defaults to .sattlint-baseline.json next to the project file.",
    )
    _add_output_args(update)

    difference = baseline_sub.add_parser(
        "diff",
        help="Compare a stored run with the baseline without writing it.",
    )
    _add_project_arg(difference)
    difference.add_argument(
        "--run",
        default="latest",
        metavar="ID",
        help="Run ID, unique prefix, or 'latest'. 'latest' resolves within the project.",
    )
    difference.add_argument(
        "--path",
        metavar="PATH",
        help="Baseline file. Defaults to .sattlint-baseline.json next to the project file.",
    )
    _add_output_args(difference)


def _build_runs_parser(subparsers: _SubParserAction) -> None:
    parser = subparsers.add_parser("runs", help="Inspect stored run history.")
    runs_sub = parser.add_subparsers(dest="runs_command", required=True)

    listing = runs_sub.add_parser("list", help="List stored runs, newest first, with status and counts.")
    _add_project_arg(listing)
    listing.add_argument("--limit", type=_non_negative_int, metavar="N", help="Show at most N runs.")
    listing.add_argument(
        "--verify",
        action="store_true",
        help="Parse every record instead of trusting its summary sidecar, and report damaged records.",
    )
    _add_output_args(listing)

    show = runs_sub.add_parser("show", help="Show one stored run, including analyzer and failure detail.")
    show.add_argument(
        "run_id",
        nargs="?",
        default="latest",
        metavar="RUN_ID",
        help="Run ID, unique prefix, or 'latest'; default 'latest'. 'latest' resolves within the project.",
    )
    _add_project_arg(show)
    _add_output_args(show)

    prune = runs_sub.add_parser(
        "prune",
        help="Remove unreadable run records, and optionally old readable ones for one project.",
    )
    _add_project_arg(prune)
    prune.add_argument(
        "--keep",
        type=_non_negative_int,
        metavar="N",
        help=(
            "Also delete readable runs in the selected project older than the newest N. Without it, readable "
            "runs are never deleted."
        ),
    )
    prune.add_argument(
        "--all-projects",
        action="store_true",
        help="Apply --keep across every project instead of the selected one.",
    )
    prune.add_argument(
        "--force",
        action="store_true",
        help=(
            "Also delete run records written by another schema version. Without it those records are listed and "
            "left in place, because a newer build may still read them."
        ),
    )
    _add_output_args(prune)


def build_cli_parser(*, version: str = __version__) -> argparse.ArgumentParser:
    parser = _Parser(prog="sattlint", description="Headless SattLint automation surface.")
    parser.add_argument(
        "--version",
        action=_VersionAction,
        version=version,
        help="Print the package version and any cached update advisory.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    _build_project_parser(subparsers)
    _build_analyzers_parser(subparsers)
    _build_analyze_parser(subparsers)
    _build_prewarm_parser(subparsers)
    _build_inspect_parser(subparsers)
    _build_review_parser(subparsers)
    _build_findings_parser(subparsers)
    _build_show_parser(subparsers)
    _build_baseline_parser(subparsers)
    _build_runs_parser(subparsers)
    return parser


def _handlers() -> dict[str, AppCommandFn]:
    from . import commands  # noqa: PLC0415

    return {
        "project": _dispatch_project,
        "analyzers": _dispatch_analyzers,
        "analyze": commands.command_analyze,
        "prewarm": commands.command_prewarm,
        "inspect": commands.command_inspect,
        "review": commands.command_review,
        "findings": commands.command_findings,
        "show": commands.command_show,
        "baseline": _dispatch_baseline,
        "runs": _dispatch_runs,
    }


def _dispatch_project(args: argparse.Namespace) -> int:
    from . import commands  # noqa: PLC0415

    if args.project_command == "targets":
        return commands.command_project_targets(args)
    if args.project_command == "check":
        return commands.command_project_check(args)
    if args.project_command == "init":
        return commands.command_project_init(args)
    if args.project_command == "migrate":
        return commands.command_project_migrate(args)
    return commands.command_project_show(args)


def _dispatch_analyzers(args: argparse.Namespace) -> int:
    from . import commands  # noqa: PLC0415

    return commands.command_analyzers_list(args)


def _dispatch_baseline(args: argparse.Namespace) -> int:
    from . import commands  # noqa: PLC0415

    if args.baseline_command == "update":
        return commands.command_baseline_update(args)
    return commands.command_baseline_diff(args)


def _dispatch_runs(args: argparse.Namespace) -> int:
    from . import commands  # noqa: PLC0415

    if args.runs_command == "list":
        return commands.command_runs_list(args)
    if args.runs_command == "show":
        return commands.command_runs_show(args)
    return commands.command_runs_prune(args)


def _format_from_args(args: argparse.Namespace) -> str:
    return str(getattr(args, "format", "text") or "text")


def _quiet_from_args(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "quiet", False))


def _requested_format(argv: list[str]) -> str:
    """Read ``--format`` before parsing fails and no namespace exists.

    argparse keeps the last occurrence of a repeated option, so the fallback
    must do the same or the pre-parse and post-parse error channels disagree.
    """
    requested = "text"
    for index, argument in enumerate(argv):
        if argument == "--format" and index + 1 < len(argv):
            requested = argv[index + 1]
        elif argument.startswith("--format="):
            requested = argument.split("=", 1)[1]
    return requested


_FILTER_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "analyze": ("analyzer", "target", "module"),
    "review": ("target",),
    "findings": ("analyzer", "target", "module", "kind", "exclude_kind", "fields"),
}


def _validate_args(args: argparse.Namespace) -> None:
    """Reject filter values that would otherwise match nothing on purpose.

    An empty filter value is never a meaningful selection: the module matcher
    drops a blank pattern, which hides every finding, and a blank project path
    falls back to discovery. Both silently change what the command queries.
    """
    command = str(args.command)
    for attribute in _FILTER_ARGUMENTS.get(command, ()):
        values = cast(list[str], getattr(args, attribute))
        if any(not value.strip() for value in values):
            flag = "--" + attribute.replace("_", "-")
            raise _UsageError(
                f"{flag} must not be empty.",
                code="usage_error",
                exit_code=EXIT_USAGE_ERROR,
            )
    if command == "findings" and bool(args.exact_module) and not cast(list[str], args.module):
        raise _UsageError(
            "--exact-module requires --module.",
            code="usage_error",
            exit_code=EXIT_USAGE_ERROR,
        )
    if command == "inspect":
        target = str(getattr(args, "target", ""))
        if not target.strip():
            raise _UsageError(
                "--target must not be empty.",
                code="usage_error",
                exit_code=EXIT_USAGE_ERROR,
            )
        if args.inspect_command in {"symbol", "references"} and not str(getattr(args, "name", "")).strip():
            raise _UsageError(
                "--name must not be empty.",
                code="usage_error",
                exit_code=EXIT_USAGE_ERROR,
            )
        for value in cast(list[str], getattr(args, "module", [])):
            if not value.strip():
                raise _UsageError(
                    "--module must not be empty.",
                    code="usage_error",
                    exit_code=EXIT_USAGE_ERROR,
                )
    project = getattr(args, "project", None)
    if project is not None and not str(project).strip():
        raise _UsageError(
            "--project must not be empty.",
            code="usage_error",
            exit_code=EXIT_USAGE_ERROR,
        )
    for attribute, flag in (
        ("baseline", "--baseline"),
        ("path", "--path"),
        ("output_dir", "--output-dir"),
        ("output", "--output"),
        ("run_id_file", "--run-id-file"),
    ):
        value = getattr(args, attribute, None)
        if value is not None and not str(value).strip():
            raise _UsageError(
                f"{flag} must not be empty.",
                code="usage_error",
                exit_code=EXIT_USAGE_ERROR,
            )
    if command == "baseline" and not str(getattr(args, "run", "")).strip():
        raise _UsageError(
            "--run must not be empty.",
            code="usage_error",
            exit_code=EXIT_USAGE_ERROR,
        )
    if command == "runs" and not str(getattr(args, "run_id", "latest")).strip():
        raise _UsageError(
            "RUN_ID must not be empty. Use 'latest', a run id, or a unique run-id prefix.",
            code="usage_error",
            exit_code=EXIT_USAGE_ERROR,
        )


def _drain_config_warnings() -> tuple[str, ...]:
    from ._project import drain_config_warnings  # noqa: PLC0415

    return drain_config_warnings()


def _emit_usage_error(error: _UsageError, output_format: str) -> None:
    from ._output import CliError, emit_error  # noqa: PLC0415

    emit_error(
        CliError(error.message, code=error.code, exit_code=error.exit_code),
        output_format=output_format,
    )


def run_cli(argv: list[str]) -> int:  # noqa: PLR0915 - CLI boundary
    parser = build_cli_parser()
    try:
        args = parser.parse_args(argv)
    except _UsageError as exc:
        _emit_usage_error(exc, _requested_format(argv))
        return exc.exit_code
    except SystemExit as exc:
        return int(exc.code or 0)

    # --help and --version exit inside parse_args, so the command tree, the
    # output helpers, and the project support are imported only by the
    # subcommand that needs them.
    from ._output import CliError, emit_error  # noqa: PLC0415

    if _format_from_args(args) in _MACHINE_OUTPUT_FORMATS:
        _suppress_last_resort_logging()

    try:
        _validate_args(args)
    except _UsageError as exc:
        _emit_usage_error(exc, _format_from_args(args))
        return exc.exit_code

    from ..plugins.state import configure_registry_disabled_plugins  # noqa: PLC0415

    configure_registry_disabled_plugins()
    handler = _handlers().get(args.command)
    if handler is None:
        emit_error(
            CliError(f"Unknown command: {args.command}", code="usage_error", exit_code=EXIT_USAGE_ERROR),
            output_format=_format_from_args(args),
        )
        return EXIT_USAGE_ERROR
    try:
        exit_code = int(handler(args) or EXIT_SUCCESS)
    except CliError as exc:
        warnings = _drain_config_warnings()
        if warnings and not _quiet_from_args(args):
            if _format_from_args(args) in _MACHINE_OUTPUT_FORMATS:
                exc.details.setdefault("warnings", list(warnings))
            else:
                for warning in warnings:
                    sys.stderr.write(f"{sanitize_terminal_text(warning)}\n")
        emit_error(exc, output_format=_format_from_args(args))
        return exc.exit_code
    except BrokenPipeError:
        # A consumer such as `head` closed the pipe. That is not an internal
        # error; exit like the tools this output is piped into.
        _drain_config_warnings()
        with contextlib.suppress(OSError):
            sys.stdout.close()
        return 141
    except KeyboardInterrupt:
        _drain_config_warnings()
        sys.stderr.write("sattlint: interrupted\n")
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary reports a stable error envelope
        error = CliError(
            f"Unexpected error: {exc}",
            code="internal_error",
            exit_code=3,
            details={"type": type(exc).__name__},
        )
        _drain_config_warnings()
        emit_error(error, output_format=_format_from_args(args))
        return 3
    warnings = _drain_config_warnings()
    if warnings and not _quiet_from_args(args) and _format_from_args(args) not in _MACHINE_OUTPUT_FORMATS:
        for warning in warnings:
            sys.stderr.write(f"{sanitize_terminal_text(warning)}\n")
    if not _quiet_from_args(args) and _format_from_args(args) not in _MACHINE_OUTPUT_FORMATS:
        from ..config.paths import config_path_location  # noqa: PLC0415
        from ..utils.update_cache import cached_update_notice, updates_enabled_in_config  # noqa: PLC0415

        if updates_enabled_in_config(config_path_location()):
            notice = cached_update_notice()
            if notice is not None:
                sys.stderr.write(f"{sanitize_terminal_text(notice)}\n")
    return exit_code


__all__ = [
    "build_cli_parser",
    "run_cli",
]

"""Generate a deterministic SattLine project for the benchmark harness.

The project uses only the pinned unit template in ``unit_template.s``. Unit
names, date codes, statement bodies, and the project file are derived from the
requested size, so two generations with the same arguments are byte identical.
No fixture is committed and nothing outside the target directory is read.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

TEMPLATE_PATH = Path(__file__).with_name("unit_template.s")

#: The analyzer set the benchmark measures. It is pinned so a project
#: generation does not depend on installed extras or an environment variable.
BENCHMARK_ANALYZERS: tuple[str, ...] = (
    "variables",
    "datatype-fields",
    "moduletype-usage",
    "module-layout",
    "picture-display-paths",
    "string-capacity",
    "string-style",
    "icf",
    "sfc",
    "comment-code",
    "alarm-integrity",
    "library-contracts",
    "cyclomatic-complexity",
    "same-cycle",
    "dataflow",
)

#: One body statement per requested line above the skeleton. The statement
#: reads and writes ``Acc`` and reads ``Input``, so it adds no finding of its
#: own; only the fixed write-only ``Output`` and unused ``Worker`` findings
#: remain.
BODY_STATEMENT = "      Acc = Acc + Input;"

#: Each unit contributes three findings: ``Output`` is written and never read,
#: the ``Worker`` type is invoked only inside its declaring library unit, which
#: has no consumer in the scanned workspace, and ``Acc`` is written and read but
#: never reaches an output. All counts are part of the harness correctness
#: assertion.
FINDINGS_PER_UNIT = 3

_PROJECT_TEMPLATE = """slproj_version = 2
analyzed_programs_and_libraries = [{targets}]
analyzers = [{analyzers}]
mode = "draft"
program_dir = "programs"
ABB_lib_dir = "libs"
icf_dir = "icf"
other_lib_dirs = []

[string_capacities]
identstring = 15
tagstring = 30
string = 40
linestring = 80
maxstring = 140
"""


@dataclass(frozen=True, slots=True)
class GeneratedProject:
    """A generated project and the counts its analysis must reproduce."""

    root: Path
    units: int
    lines_per_unit: int
    total_lines: int
    expected_targets: int
    expected_findings: int

    @property
    def project_file(self) -> Path:
        return self.root / "bench.slproj"


def unit_name(index: int) -> str:
    """A stable, zero-padded unit name for ``index``."""
    return f"BenchUnit{index:03d}"


def _template_text() -> str:
    return TEMPLATE_PATH.read_text(encoding="utf-8")


def _skeleton_line_count(template: str) -> int:
    """Lines in one rendered unit other than the generated body."""
    rendered = template.format(unit_name=unit_name(0), body=BODY_STATEMENT)
    return rendered.count("\n") - 1


def render_unit(template: str, name: str, lines_per_unit: int) -> str:
    """Render one unit with exactly ``lines_per_unit`` lines."""
    skeleton = _skeleton_line_count(template)
    body_lines = lines_per_unit - skeleton
    if body_lines < 1:
        raise ValueError(f"lines_per_unit must be at least {skeleton + 1}, got {lines_per_unit}")
    body = "\n".join(BODY_STATEMENT for _ in range(body_lines))
    text = template.format(unit_name=name, body=body)
    actual = text.count("\n")
    if actual != lines_per_unit:
        raise RuntimeError(f"unit template rendered {actual} lines, expected {lines_per_unit}")
    return text


def _project_text(targets: tuple[str, ...]) -> str:
    target_list = ", ".join(f'"{name}"' for name in targets)
    analyzer_list = ", ".join(f'"{key}"' for key in BENCHMARK_ANALYZERS)
    return _PROJECT_TEMPLATE.format(targets=target_list, analyzers=analyzer_list)


def generate_project(root: Path, *, units: int, lines_per_unit: int) -> GeneratedProject:
    """Write a new project below ``root`` and return its expected counts.

    ``root`` must not exist, so a stale larger project can never leak extra
    units into a smaller benchmark run.
    """
    if units < 1:
        raise ValueError(f"units must be positive, got {units}")
    if root.exists():
        raise FileExistsError(f"benchmark project directory already exists: {root}")

    (root / "programs").mkdir(parents=True)
    (root / "libs").mkdir()
    (root / "icf").mkdir()

    template = _template_text()
    names = tuple(unit_name(index) for index in range(units))
    total_lines = 0
    for name in names:
        text = render_unit(template, name, lines_per_unit)
        (root / "libs" / f"{name}.s").write_text(text, encoding="utf-8", newline="\n")
        total_lines += lines_per_unit

    (root / "bench.slproj").write_text(_project_text(names), encoding="utf-8", newline="\n")
    return GeneratedProject(
        root=root,
        units=units,
        lines_per_unit=lines_per_unit,
        total_lines=total_lines,
        expected_targets=units,
        expected_findings=units * FINDINGS_PER_UNIT,
    )


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer value: {value!r}") from None
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be one or greater")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate a deterministic SattLine benchmark project.")
    parser.add_argument("--root", type=Path, required=True, help="New directory for the generated project.")
    parser.add_argument("--units", type=_positive_int, default=50, help="Number of library units to generate.")
    parser.add_argument("--lines", type=_positive_int, default=40, help="Lines per generated unit.")
    args = parser.parse_args(argv)

    try:
        generated = generate_project(args.root, units=args.units, lines_per_unit=args.lines)
    except (OSError, ValueError) as error:
        parser.exit(2, f"error: {error}\n")

    print(
        f"generated {generated.units} units, {generated.total_lines} lines "
        f"({generated.lines_per_unit} lines/unit) in {generated.root}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

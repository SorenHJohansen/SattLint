"""Generate deterministic SattLine projects for the benchmark harness.

Two project shapes are provided:

* The simple shape renders the pinned unit template in ``unit_template.s``.
  Unit names, date codes, statement bodies, and the project file are derived
  from the requested size, so two generations with the same arguments are byte
  identical.
* The parametric shape generates layered library roots with nested module
  types, repeated instances, and repeated plus field-prefixed parameter
  mappings. Its structural counts are reported alongside the generated files so
  the benchmark can gate both timing and shape.

No fixture is committed and nothing outside the target directory is read.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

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

_PARAMETRIC_PROJECT_TEMPLATE = """slproj_version = 2
analyzed_programs_and_libraries = [{targets}]
analyzers = [{analyzers}]
mode = "draft"
program_dir = "programs"
ABB_lib_dir = ""
icf_dir = ""
other_lib_dirs = [{libraries}]

[string_capacities]
identstring = 15
tagstring = 30
string = 40
linestring = 80
maxstring = 140

[analysis]
"""

_PARAMETRIC_BODY_BLOCK = (
    "      Acc = Acc + Input;\n      Aux = Aux + Bias;\n      Data.Value = Acc;\n      Output = Acc + Offset;\n"
)


@dataclass(frozen=True, slots=True)
class StructuralCounts:
    """Planned structural counts for one generated project.

    ``targets``, ``module_type_definitions``, ``concrete_contexts``,
    ``mapping_links``, and ``unique_mapping_links`` cover all configured target
    analyses of the generated project. ``expected_findings`` is the exact total
    finding count the benchmark correctness check requires.
    """

    targets: int
    module_type_definitions: int
    concrete_contexts: int
    mapping_links: int
    unique_mapping_links: int
    expected_findings: int
    record_definitions: int = 0
    graphics_companions: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "targets": self.targets,
            "module_type_definitions": self.module_type_definitions,
            "record_definitions": self.record_definitions,
            "concrete_contexts": self.concrete_contexts,
            "mapping_links": self.mapping_links,
            "unique_mapping_links": self.unique_mapping_links,
            "graphics_companions": self.graphics_companions,
            "expected_findings": self.expected_findings,
        }


@dataclass(frozen=True, slots=True)
class ParametricShape:
    """Shape of a layered, nested, parameter-mapped generated project."""

    layers: int = 2
    units_per_layer: int = 2
    instances_per_unit: int = 2
    nested_instances: int = 1
    body_repetitions: int = 1
    types_per_unit: int = 1
    graphics_companions: int = 0

    def validated(self) -> ParametricShape:
        for name, value in (
            ("layers", self.layers),
            ("units_per_layer", self.units_per_layer),
            ("instances_per_unit", self.instances_per_unit),
            ("nested_instances", self.nested_instances),
            ("body_repetitions", self.body_repetitions),
            ("types_per_unit", self.types_per_unit),
        ):
            if value < 1:
                raise ValueError(f"{name} must be one or greater, got {value}")
        total_units = self.layers * self.units_per_layer
        if self.graphics_companions < 0 or self.graphics_companions > total_units:
            raise ValueError(f"graphics_companions must be between 0 and {total_units}, got {self.graphics_companions}")
        return self


@dataclass(frozen=True, slots=True)
class GeneratedProject:
    """A generated project and the counts its analysis must reproduce."""

    root: Path
    units: int
    lines_per_unit: int
    total_lines: int
    expected_targets: int
    expected_findings: int
    structure: StructuralCounts
    shape: Literal["simple", "parametric"] = "simple"
    layer_dirs: tuple[str, ...] = ()
    edit_relative_path: str = "libs/BenchUnit000.s"
    edit_marker: str = "      Output = Acc;"
    edit_statement: str = "      Acc = Acc + Acc;"

    @property
    def project_file(self) -> Path:
        return self.root / "bench.slproj"


@dataclass(frozen=True, slots=True)
class ParametricGeneratedProject(GeneratedProject):
    """A parametric generated project with its generator shape attached."""

    parametric_shape: ParametricShape = ParametricShape()


def unit_name(index: int) -> str:
    """A stable, zero-padded unit name for ``index``."""
    return f"BenchUnit{index:03d}"


def parametric_unit_name(layer: int, unit_index: int) -> str:
    """A stable name for one generated library unit in a layer."""
    return f"Layer{layer}Unit{unit_index}"


def parametric_layer_dir(layer: int) -> str:
    """Directory name for one generated library layer root."""
    return f"layer{layer}"


def _type_name(unit_name_value: str, type_index: int) -> str:
    if type_index == 0:
        return f"{unit_name_value}Type"
    return f"{unit_name_value}Type{type_index + 1}"


def _record_name(unit_name_value: str, type_index: int) -> str:
    if type_index == 0:
        return f"{unit_name_value}Data"
    return f"{unit_name_value}Data{type_index + 1}"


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


def _parametric_project_text(targets: tuple[str, ...], layer_dirs: tuple[str, ...]) -> str:
    target_list = ", ".join(f'"{name}"' for name in targets)
    analyzer_list = ", ".join(f'"{key}"' for key in BENCHMARK_ANALYZERS)
    library_list = ", ".join(f'"{name}"' for name in layer_dirs)
    return _PARAMETRIC_PROJECT_TEMPLATE.format(
        targets=target_list,
        analyzers=analyzer_list,
        libraries=library_list,
    )


def _nested_submodule_text(
    *,
    layer: int,
    type_index: int,
    shape: ParametricShape,
) -> str:
    if layer == 0:
        return ""
    child_layer = layer - 1
    child_type_index = type_index % shape.types_per_unit
    lines = ["   SUBMODULES"]
    for child_index in range(shape.units_per_layer):
        child_unit = parametric_unit_name(child_layer, child_index)
        child_name = _type_name(child_unit, child_type_index)
        for repetition in range(shape.nested_instances):
            header_name = f"ChildL{child_layer}U{child_index}T{child_type_index}R{repetition}"
            lines.extend(
                [
                    f"      {header_name} Invocation",
                    "         ( 0.0 , 0.0 , 0.0 , 0.2 , 0.2",
                    f"          ) : {child_name} (",
                    "         Input => Data.Value,",
                    "         Bias => Acc,",
                    "         Offset => Aux);",
                ]
            )
    return "\n".join(lines) + "\n\n"


def _type_definition_text(
    unit_name_value: str,
    type_index: int,
    *,
    layer: int,
    shape: ParametricShape,
) -> str:
    record_name = _record_name(unit_name_value, type_index)
    type_name_value = _type_name(unit_name_value, type_index)
    date_base = 9 + type_index * 2
    body = _PARAMETRIC_BODY_BLOCK * shape.body_repetitions
    nested_submodules = _nested_submodule_text(layer=layer, type_index=type_index, shape=shape)
    return f"""TYPEDEFINITIONS
   {record_name} = RECORD DateCode_ {date_base}
      Value: integer := 0;
      Scaled: real := 0.0;
      Valid: boolean State := False;
   ENDDEF
    (*{record_name}*);

TYPEDEFINITIONS
   {type_name_value} = MODULEDEFINITION DateCode_ {date_base + 1}
   MODULEPARAMETERS
      Input: integer;
      Bias: integer;
      Offset: integer;
   LOCALVARIABLES
      Acc: integer := 0;
      Aux: integer := 0;
      Output: integer := 0;
      Data: {record_name};
{nested_submodules}   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   GraphObjects :
      CompositeObject
   ModuleCode
   EQUATIONBLOCK Run COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
{body}   ENDDEF (*{type_name_value}*);

"""


def _graphics_companion_text() -> str:
    return """\" Syntax version 2.23, date: 2026-01-01-00:00:00.000 N \"

 5
 None  True  0.00000E+00 0.00000E+00
  1.00000E+00 1.00000E+00
 0
 2
 Var 0 6 Demand  Lit 0 2 -1     1
1 0 Self
 0
 None  True
t
           0
"""


def _parametric_unit_text(layer: int, unit_index: int, shape: ParametricShape) -> str:
    name = parametric_unit_name(layer, unit_index)
    definitions = "".join(
        _type_definition_text(name, type_index, layer=layer, shape=shape) for type_index in range(shape.types_per_unit)
    )
    top_instances: list[str] = []
    for type_index in range(shape.types_per_unit):
        own_type = _type_name(name, type_index)
        for repetition in range(shape.instances_per_unit):
            top_instances.extend(
                [
                    f"   SelfT{type_index + 1}R{repetition + 1} Invocation",
                    "      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0",
                    f"       ) : {own_type} (",
                    "      Input => Data.Value,",
                    "      Bias => Demand,",
                    "      Offset => Supply);",
                ]
            )
    top_submodules = "\n".join(top_instances)
    return f""""Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {name}"
(* Generated parametric benchmark unit. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

{definitions}LOCALVARIABLES
   Demand: integer := 0;
   Supply: integer := 0;
   Output: integer := 0;
   Data: {_record_name(name, 0)};

SUBMODULES
{top_submodules}

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
GraphObjects :
   CompositeObject

ENDDEF (*BasePicture*);
"""


def _parametric_structure(shape: ParametricShape) -> StructuralCounts:
    layer_depth = shape.layers - 1
    units_per_layer = shape.units_per_layer
    branch = units_per_layer * shape.nested_instances
    top_contexts = shape.types_per_unit * shape.instances_per_unit
    per_target_contexts = top_contexts * sum(branch**depth for depth in range(layer_depth + 1))
    targets = units_per_layer
    total_contexts = targets * per_target_contexts
    mapping_links = total_contexts * 3
    if layer_depth == 0:
        nested_unique_edges_per_target = 0
    else:
        nested_unique_edges_per_target = shape.types_per_unit * (
            units_per_layer + (layer_depth - 1) * units_per_layer * units_per_layer
        )
    unique_links = targets * 3 * (shape.types_per_unit + nested_unique_edges_per_target)
    findings_per_target = 3 + shape.types_per_unit * ((7 if shape.layers == 1 else 4) + 2 * shape.instances_per_unit)
    if shape.body_repetitions > 1:
        findings_per_target += 2 * shape.types_per_unit
    if shape.graphics_companions > 0:
        findings_per_target += 1
    return StructuralCounts(
        targets=targets,
        module_type_definitions=shape.layers * units_per_layer * shape.types_per_unit,
        concrete_contexts=total_contexts,
        mapping_links=mapping_links,
        unique_mapping_links=unique_links,
        expected_findings=targets * findings_per_target,
        record_definitions=shape.layers * units_per_layer * shape.types_per_unit,
        graphics_companions=shape.graphics_companions,
    )


def generate_project(root: Path, *, units: int, lines_per_unit: int) -> GeneratedProject:
    """Write a new simple project below ``root`` and return its expected counts.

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
    structure = StructuralCounts(
        targets=units,
        module_type_definitions=units,
        concrete_contexts=units,
        mapping_links=units,
        unique_mapping_links=units,
        expected_findings=units * FINDINGS_PER_UNIT,
    )
    return GeneratedProject(
        root=root,
        units=units,
        lines_per_unit=lines_per_unit,
        total_lines=total_lines,
        expected_targets=units,
        expected_findings=units * FINDINGS_PER_UNIT,
        structure=structure,
    )


def generate_parametric_project(
    root: Path,
    *,
    shape: ParametricShape | None = None,
) -> ParametricGeneratedProject:
    """Write a layered parametric project below ``root``.

    Each layer has a library root. Every unit defines ``types_per_unit`` records
    and module types; types in a higher layer instantiate every lower-layer
    unit's type at their matching type index, repeated by ``nested_instances``.
    Each top-layer unit is an analyzed target and repeats every own type by
    ``instances_per_unit`` with both repeated and field-prefixed parameter
    mappings. Sidecars in each unit list the next lower layer so loading a
    target pulls the whole closure.
    """
    resolved_shape = (shape or ParametricShape()).validated()
    if root.exists():
        raise FileExistsError(f"benchmark project directory already exists: {root}")

    (root / "programs").mkdir(parents=True)
    layer_dirs = tuple(parametric_layer_dir(layer) for layer in range(resolved_shape.layers))
    for layer_dir in layer_dirs:
        (root / layer_dir).mkdir()

    total_lines = 0
    total_units = 0
    companions_written = 0
    for layer in range(resolved_shape.layers):
        layer_path = root / parametric_layer_dir(layer)
        lower_names = ""
        if layer > 0:
            lower_names = "\n".join(
                parametric_unit_name(layer - 1, unit_index) for unit_index in range(resolved_shape.units_per_layer)
            )
            lower_names += "\n"
        for unit_index in range(resolved_shape.units_per_layer):
            unit_name_value = parametric_unit_name(layer, unit_index)
            text = _parametric_unit_text(layer, unit_index, resolved_shape)
            (layer_path / f"{unit_name_value}.s").write_text(text, encoding="utf-8", newline="\n")
            if lower_names:
                (layer_path / f"{unit_name_value}.l").write_text(lower_names, encoding="utf-8", newline="\n")
            if companions_written < resolved_shape.graphics_companions:
                (layer_path / f"{unit_name_value}.g").write_text(
                    _graphics_companion_text(), encoding="utf-8", newline="\n"
                )
                companions_written += 1
            total_lines += text.count("\n")
            total_units += 1

    top_layer = resolved_shape.layers - 1
    targets = tuple(parametric_unit_name(top_layer, unit_index) for unit_index in range(resolved_shape.units_per_layer))
    (root / "bench.slproj").write_text(
        _parametric_project_text(targets, layer_dirs),
        encoding="utf-8",
        newline="\n",
    )
    structure = _parametric_structure(resolved_shape)
    edit_relative_path = f"{parametric_layer_dir(top_layer)}/{parametric_unit_name(top_layer, 0)}.s"
    return ParametricGeneratedProject(
        root=root,
        units=total_units,
        lines_per_unit=total_lines // total_units,
        total_lines=total_lines,
        expected_targets=structure.targets,
        expected_findings=structure.expected_findings,
        structure=structure,
        shape="parametric",
        layer_dirs=layer_dirs,
        edit_relative_path=edit_relative_path,
        edit_marker="      Acc = Acc + Input;",
        edit_statement="      Acc = Acc + Acc;",
        parametric_shape=resolved_shape,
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
    parser.add_argument("--shape", choices=("simple", "parametric"), default="simple")
    parser.add_argument("--units", type=_positive_int, default=50, help="Number of library units to generate.")
    parser.add_argument("--lines", type=_positive_int, default=40, help="Lines per generated unit.")
    parser.add_argument("--layers", type=_positive_int, default=2, help="Layers in a parametric project.")
    parser.add_argument(
        "--units-per-layer",
        type=_positive_int,
        default=2,
        help="Units per layer in a parametric project.",
    )
    parser.add_argument(
        "--instances-per-unit",
        type=_positive_int,
        default=2,
        help="Repeated top-level instances per parametric type (one or two).",
    )
    parser.add_argument(
        "--nested-instances",
        type=_positive_int,
        default=1,
        help="Repeated child instances per lower-layer type (one or two).",
    )
    parser.add_argument(
        "--body-repetitions",
        type=_positive_int,
        default=1,
        help="Repeated equation blocks in each parametric module type.",
    )
    parser.add_argument(
        "--types-per-unit",
        type=_positive_int,
        default=1,
        help="Module-type definitions per parametric unit.",
    )
    args = parser.parse_args(argv)

    try:
        if args.shape == "simple":
            generated = generate_project(args.root, units=args.units, lines_per_unit=args.lines)
        else:
            shape = ParametricShape(
                layers=args.layers,
                units_per_layer=args.units_per_layer,
                instances_per_unit=args.instances_per_unit,
                nested_instances=args.nested_instances,
                body_repetitions=args.body_repetitions,
                types_per_unit=args.types_per_unit,
            )
            generated = generate_parametric_project(args.root, shape=shape)
    except (OSError, ValueError) as error:
        parser.exit(2, f"error: {error}\n")

    structure = generated.structure
    print(
        f"generated {generated.units} units, {generated.total_lines} lines "
        f"({generated.lines_per_unit} lines/unit) in {generated.root}; "
        f"targets={structure.targets}, module_type_definitions={structure.module_type_definitions}, "
        f"concrete_contexts={structure.concrete_contexts}, mapping_links={structure.mapping_links}, "
        f"unique_mapping_links={structure.unique_mapping_links}, "
        f"expected_findings={structure.expected_findings}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

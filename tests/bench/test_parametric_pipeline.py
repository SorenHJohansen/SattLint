# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false
"""The generated parametric project analyzes through the production pipeline."""

from __future__ import annotations

from pathlib import Path

from bench.generate_project import ParametricShape, generate_parametric_project
from sattlint.application import checks as checks_application
from sattlint.config.types import ConfigDict
from sattlint.project.io import load_project as load_project_file


def test_generated_parametric_project_loads_and_reports_expected_findings(tmp_path: Path) -> None:
    shape = ParametricShape(
        layers=2,
        units_per_layer=1,
        instances_per_unit=1,
        nested_instances=1,
        body_repetitions=1,
        types_per_unit=2,
    )
    generated = generate_parametric_project(tmp_path / "project", shape=shape)
    project = load_project_file(generated.project_file)
    cfg: ConfigDict = project.to_default_merged_config_dict()

    result = checks_application.collect_run_checks_result(
        cfg,
        ["variables", "datatype-fields", "moduletype-usage"],
        use_cache=False,
        refresh_ast=True,
        persist_run=False,
        self_check_fn=lambda _cfg: True,
        emit_output=None,
    )

    targets = [target for target in result.targets if not target.is_pseudo]
    assert [target.target_name for target in targets] == ["Layer1Unit0"]
    findings = sum(analyzer.issue_count or 0 for target in targets for analyzer in target.analyzers)
    assert findings == generated.structure.expected_findings == 15
    assert not result.failures
    assert all(analyzer.status == "completed" for target in targets for analyzer in target.analyzers)

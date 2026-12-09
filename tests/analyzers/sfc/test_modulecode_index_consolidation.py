"""The SFC passes share one per-target module-code index."""

from __future__ import annotations

from collections.abc import Sequence as SequenceABC

from sattlint.analyzers.framework import AnalysisContext, AnalysisSharedArtifacts, iter_modulecodes_shared
from sattlint.analyzers.sfc import analyze_sfc
from sattlint.analyzers.shared.module_code_walk import iter_modulecodes
from sattlint.analyzers.shared.target_origin import OriginNode
from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleCode,
    ModuleHeader,
    ModuleTypeDef,
    Sequence,
    SFCAlternative,
    SFCBodyItem,
    SFCCodeBlocks,
    SFCFork,
    SFCStep,
    SFCTransition,
    SingleModule,
)


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 0.0, 0.0))


def _sequence(name: str | None, nodes: SequenceABC[SFCBodyItem]) -> Sequence:
    return Sequence(
        name=name,
        type="sequence",
        position=(0.0, 0.0),
        size=(1.0, 1.0),
        code=list(nodes),
    )


def _step(name: str) -> SFCStep:
    return SFCStep(kind="step", name=name, code=SFCCodeBlocks())


def _fork_step(name: str, targets: tuple[str, ...]) -> SFCStep:
    return SFCStep(
        kind="step",
        name=name,
        code=SFCCodeBlocks(),
        fork=SFCFork(targets=targets),
    )


def _fork_transition(name: str, targets: tuple[str, ...]) -> SFCTransition:
    return SFCTransition(
        name=name,
        condition=True,
        fork=SFCFork(targets=targets),
    )


def _modulecode_with_findings(prefix: str) -> ModuleCode:
    return ModuleCode(
        sequences=[
            _sequence(
                f"{prefix}Main",
                [
                    SFCStep(kind="init", name=f"{prefix}Start", code=SFCCodeBlocks()),
                    _fork_transition(f"{prefix}Gate", (f"{prefix}Start",)),
                    _fork_step(f"{prefix}Break", (f"{prefix}Later",)),
                    _step(f"{prefix}Skipped"),
                    SFCAlternative(
                        branches=[
                            [SFCTransition(name=f"{prefix}A", condition=True), _step(f"{prefix}A1")],
                            [SFCTransition(name=f"{prefix}B", condition=True), _step(f"{prefix}B1")],
                        ]
                    ),
                ],
            ),
            _sequence(f"{prefix}NoInit", [_step(f"{prefix}Work")]),
        ]
    )


def _base_picture() -> tuple[BasePicture, ModuleTypeDef, ModuleTypeDef]:
    target_type = ModuleTypeDef(name="TargetType", modulecode=_modulecode_with_findings("Type"), origin_file="Root.s")
    dependency_type = ModuleTypeDef(
        name="DependencyType",
        modulecode=_modulecode_with_findings("Dep"),
        origin_file="Dependency.s",
    )
    base_picture = BasePicture(
        header=_hdr("Root"),
        origin_file="Root.s",
        modulecode=_modulecode_with_findings("Root"),
        submodules=[
            SingleModule(
                header=_hdr("Nested"),
                modulecode=_modulecode_with_findings("Nested"),
                submodules=[
                    FrameModule(
                        header=_hdr("Frame"),
                        modulecode=_modulecode_with_findings("Frame"),
                        submodules=[],
                    )
                ],
            )
        ],
        moduletype_defs=[target_type, dependency_type],
    )
    return base_picture, target_type, dependency_type


def test_sfc_passes_build_the_modulecode_index_once_and_match_the_uncached_path() -> None:
    base_picture, target_type, dependency_type = _base_picture()

    uncached = analyze_sfc(base_picture)

    shared_artifacts = AnalysisSharedArtifacts()
    context = AnalysisContext(base_picture=base_picture, shared_artifacts=shared_artifacts)
    cached = analyze_sfc(base_picture, analysis_context=context)

    assert cached.issues == uncached.issues
    # Every SFC pass group ran, so the counter is evidence that they shared one index.
    assert {issue.kind for issue in cached.issues} >= {
        "sfc_missing_initial_step",
        "sfc_unreachable_sequence_node",
        "sfc_duplicate_transition_guard",
        "sfc_self_fork",
    }
    assert shared_artifacts.counters.modulecode_index_builds == 1
    assert shared_artifacts.modulecode_index is not None

    indexed_paths = {entry.module_path for entry in shared_artifacts.modulecode_index}
    # The index is target-unfiltered, so the dependency typedef is present even
    # though filtering keeps its findings out.
    assert ("Root", "TypeDef:DependencyType") in indexed_paths

    def _target_only(moduletype: OriginNode) -> bool:
        return moduletype is target_type

    cached_filtered = list(
        iter_modulecodes_shared(
            base_picture,
            shared_artifacts=shared_artifacts,
            moduletype_filter=_target_only,
        )
    )
    uncached_filtered = list(iter_modulecodes(base_picture, moduletype_filter=_target_only))
    assert cached_filtered == uncached_filtered
    assert all("TypeDef:DependencyType" not in path for path, _code in cached_filtered)
    assert any("TypeDef:TargetType" in path for path, _code in cached_filtered)
    assert dependency_type is not target_type
    assert shared_artifacts.counters.modulecode_index_builds == 1


def test_sfc_runs_without_shared_artifacts() -> None:
    base_picture, _target_type, _dependency_type = _base_picture()

    report = analyze_sfc(base_picture)

    assert report.issues
    assert {issue.kind for issue in report.issues} >= {
        "sfc_missing_initial_step",
        "sfc_duplicate_transition_guard",
        "sfc_self_fork",
    }

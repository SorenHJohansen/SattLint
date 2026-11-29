# These tests exercise private analyzer index seams.
# pyright: reportPrivateUsage=false
"""Language identity in name-keyed analyzer indexes.

SattLine compares names with its CP1252 name table. Unicode case folding merges
pairs the language keeps apart (``Straße`` and ``STRASSE``) and keeps pairs the
language merges only one way. These fixtures pin that behavior at the analyzer
seams that key variables, module types, and field paths.
"""

from __future__ import annotations

from sattline_parser import parse_source_text
from sattline_parser.models.ast_model import BasePicture, ModuleHeader, ModuleTypeDef, ModuleTypeInstance

from sattlint.analyzers.dataflow import analyze_dataflow
from sattlint.analyzers.string_inference import _candidate_moduletype_index
from sattlint.analyzers.variables import analyze_variables
from sattlint.reporting.variables_report import IssueKind
from sattlint.resolution.common import resolve_moduletype_def_strict
from sattlint.utils.casefolding import identifier_key


def _hdr(name: str) -> ModuleHeader:
    return ModuleHeader(name=name, invoke_coord=(0.0, 0.0, 0.0, 1.0, 1.0))


def _program(first: str, second: str) -> BasePicture:
    source = f"""
"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: Identity"
BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
   {first}: integer := 0;
   {second}: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Eq COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   {first} = 1;
EQUATIONBLOCK Eq2 COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   {second} = 2;
ENDDEF (*BasePicture*);
"""
    return parse_source_text(source)


def _never_read_names(base_picture: BasePicture) -> set[str]:
    report = analyze_variables(base_picture)
    return {issue.variable.name for issue in report.issues if issue.kind is IssueKind.NEVER_READ}


def test_casefold_colliding_locals_stay_distinct_entities() -> None:
    base_picture = _program("Straße", "STRASSE")

    assert [variable.name for variable in base_picture.localvariables] == ["Straße", "STRASSE"]
    assert identifier_key("Straße") != identifier_key("STRASSE")

    shadowing = analyze_variables(base_picture, selected_issue_kinds=frozenset({IssueKind.SHADOWING}))
    assert shadowing.issues == []

    # Each spelling is its own declaration, so each is written and never read.
    assert _never_read_names(base_picture) == {"Straße", "STRASSE"}

    # The two writes belong to different symbols, so neither is a multi-site
    # conflict for the other.
    dataflow = analyze_dataflow(base_picture)
    assert [issue for issue in dataflow.issues if issue.kind == "dataflow.non_state_multi_site"] == []


def test_distinct_ascii_locals_keep_the_same_behavior() -> None:
    base_picture = _program("Alpha", "Beta")

    shadowing = analyze_variables(base_picture, selected_issue_kinds=frozenset({IssueKind.SHADOWING}))
    assert shadowing.issues == []
    assert _never_read_names(base_picture) == {"Alpha", "Beta"}
    dataflow = analyze_dataflow(base_picture)
    assert [issue for issue in dataflow.issues if issue.kind == "dataflow.non_state_multi_site"] == []


def test_ascii_case_variants_are_one_identity() -> None:
    base_picture = _program("Value", "value")

    # The language treats an ASCII case pair as one name, so the second
    # declaration is the same variable as the first, not a second entity.
    assert identifier_key("Value") == identifier_key("value")
    assert len(analyze_variables(base_picture).issues) >= 1


def test_casefold_equal_non_ascii_names_share_one_key_without_duplicates() -> None:
    first = ModuleTypeDef(name="œ", moduleparameters=[], localvariables=[], origin_file="Root.s")
    second = ModuleTypeDef(name="Œ", moduleparameters=[], localvariables=[], origin_file="Root.s")
    base_picture = BasePicture(
        header=_hdr("Root"),
        moduletype_defs=[first, second],
        submodules=[],
    )

    # Unicode folding and language identity agree here, so the two spellings
    # are one name and one index key, not two candidate buckets.
    assert identifier_key("œ") == identifier_key("Œ")
    index = _candidate_moduletype_index(base_picture, None)
    assert list(index) == [identifier_key("œ")]
    # Same identity, library, and file, so the index keeps one definition
    # instead of listing the spelling twice.
    assert index[identifier_key("Œ")] == (first,)


def test_casefold_colliding_moduletypes_resolve_by_library_without_ambiguity() -> None:
    lower = ModuleTypeDef(
        name="Straße",
        moduleparameters=[],
        localvariables=[],
        origin_file="LibA.s",
        origin_lib="LibA",
    )
    upper = ModuleTypeDef(
        name="STRASSE",
        moduleparameters=[],
        localvariables=[],
        origin_file="LibB.s",
        origin_lib="LibB",
    )
    base_picture = BasePicture(header=_hdr("Root"), moduletype_defs=[lower, upper], submodules=[])

    assert resolve_moduletype_def_strict(base_picture, "Straße", current_library="LibA").origin_lib == "LibA"
    assert resolve_moduletype_def_strict(base_picture, "STRASSE", current_library="LibB").origin_lib == "LibB"

    # Without a library only the identity's own spelling matches, so no
    # ambiguous-module-type error is raised.
    resolved = resolve_moduletype_def_strict(base_picture, "straße")
    assert resolved.name == "Straße"
    assert resolve_moduletype_def_strict(base_picture, "strasse").name == "STRASSE"


def test_casefold_colliding_moduletypes_do_not_cross_attribute_instance_parameters() -> None:
    lower = ModuleTypeDef(
        name="Straße",
        moduleparameters=[],
        localvariables=[],
        origin_file="LibA.s",
        origin_lib="LibA",
    )
    upper = ModuleTypeDef(
        name="STRASSE",
        moduleparameters=[],
        localvariables=[],
        origin_file="LibB.s",
        origin_lib="LibB",
    )
    base_picture = BasePicture(header=_hdr("Root"), moduletype_defs=[lower, upper], submodules=[])
    instance = ModuleTypeInstance(header=_hdr("I"), moduletype_name="Straße", parametermappings=[])

    # The instance carries its own library through resolution; the pair never
    # collapses into one ambiguous definition.
    resolved = resolve_moduletype_def_strict(base_picture, instance.moduletype_name, current_library="LibA")
    assert resolved.origin_lib == "LibA"
    assert resolved is lower

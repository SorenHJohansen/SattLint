from sattline_parser import parse_source_text

from sattlint.validation.policy import validate_basepicture_strict
from sattlint.validation.shared import StructuralValidationError

_VALID_SOURCE = """\"SyntaxVersion\"
\"OriginalFileDate\"
\"ProgramDate\"
BasePicture Invocation (0.0,0.0,0.0,1.0,1.0) : MODULEDEFINITION DateCode_ 1
LOCALVARIABLES
    A: integer := 0;
ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
    EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
        A = Missing;
ENDDEF (*BasePicture*);
"""


def test_strict_validation_error_carries_the_diagnostic_length() -> None:
    basepic = parse_source_text(_VALID_SOURCE)

    try:
        validate_basepicture_strict(basepic)
    except StructuralValidationError as exc:
        assert (exc.line, exc.column, exc.length) == (11, 13, len("Missing"))
    else:
        raise AssertionError("expected a structural validation error")

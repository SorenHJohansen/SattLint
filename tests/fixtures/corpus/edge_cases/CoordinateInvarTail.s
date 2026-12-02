"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: CoordInvarTail"
(* Edge case: invariant/coord tail syntax, expression branch.
   Grammar rule: coord_invar_tail expression alternative.
   The only read of 'Source' is the expression inside ClippingBounds. If the
   analyzer ignored the coordinate tail, 'Source' would be unused instead of
   read-only but not const, so the pinned finding proves the tail is read. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Source: real  := 10.0;

ModuleDef
ClippingBounds = ( -1.0 : (Source + 1) , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

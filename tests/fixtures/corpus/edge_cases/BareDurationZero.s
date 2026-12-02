"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: BareDurationZero"
(* Covers bare "0" as a duration init value, the plain-seconds boundary form.
   In SattLine a duration may be initialized with a bare quoted string that is
   purely the digit "0" without a unit suffix. The declarations are the
   assertion: if the parser rejected the form the fixture would not load.
   Durations cannot be compared in an equation, so the variables are unused. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   ZeroDur: duration  := "0";
   ZeroFull: duration  := Duration_Value "0d0h0m0s0ms";

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: NegDurationVal"
(* Covers negative duration initialization using the Duration_Value form.
   A negative duration represents a time in the past or reverse elapsed time,
   and the leading minus applies to the whole value. The declarations are the
   assertion: if the parser rejected the form the fixture would not load.
   Durations cannot be compared in an equation, so the variables are unused. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   NegFive: duration  := Duration_Value "-0d0h5m0s0ms";
   NegHour: duration  := Duration_Value "-1d0h0m0s0ms";
   NegSmall: duration  := Duration_Value "-0d0h0m30s500ms";

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

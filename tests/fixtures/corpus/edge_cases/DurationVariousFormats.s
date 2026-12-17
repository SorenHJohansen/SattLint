"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: DurationFormats"
(* EDGE CASE: All documented valid duration literal forms in one file.
   Covers bare quoted duration strings in every supported format variation
   plus the Duration_Value wrapper form and negative duration.
   The declarations are the assertion: a form the parser rejects makes the
   whole fixture fail to load. Durations cannot be compared or assigned in an
   equation, so the variables are intentionally left unused.
   Expected: strict syntax-check passes. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   D01: duration  := Duration_Value "0d0h0m0s0ms";
   D02: duration  := Duration_Value "1d2h3m4s500ms";
   D03: duration  := Duration_Value "-0d0h5m0s0ms";
   D04: duration  := "1h";
   D05: duration  := "4m";
   D06: duration  := "30s";
   D07: duration  := "7m6s123ms";
   D08: duration  := "5d5h3m6.5s";
   D09: duration  := "1h30m";
   D10: duration  := "2h15m30s";
   D11: duration  := "12.345s";
   D12: duration  := "0";
   D13: duration  := "3600s";

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

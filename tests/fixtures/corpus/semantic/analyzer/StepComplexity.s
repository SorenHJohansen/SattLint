"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: StepComplexity"
(* One SFC step carries a long conjunction, so its own complexity clears the
   step threshold while the owning module stays below the module threshold. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Gate1, Gate2, Gate3, Gate4, Gate5, Gate6, Gate7, Gate8, Gate9, Gate10, Gate11: boolean  := False;
   Count: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE Busy COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP InitBusy
      SEQTRANSITION TrStart WAIT_FOR True
      SEQSTEP Heavy
         ACTIVECODE
            IF Gate1 AND Gate2 AND Gate3 AND Gate4 AND Gate5 AND Gate6
               AND Gate7 AND Gate8 AND Gate9 AND Gate10 AND Gate11 THEN
               Count = Count + 1;
            ENDIF;
      SEQTRANSITION TrDone WAIT_FOR True
   ENDSEQUENCE

ENDDEF (*BasePicture*);

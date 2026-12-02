"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: StepComplexityClean"
(* Control for StepComplexity: a step guard well below the step threshold. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Gate1, Gate2: boolean  := False;
   Count: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE Calm COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP InitCalm
      SEQTRANSITION TrStart WAIT_FOR True
      SEQSTEP Light
         ACTIVECODE
            IF Gate1 AND Gate2 THEN
               Count = Count + 1;
            ENDIF;
      SEQTRANSITION TrDone WAIT_FOR True
   ENDSEQUENCE

ENDDEF (*BasePicture*);

"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: SfcStructuralClean"
(* Control for SfcStructuralDefects: forward forks, no dead branch, no self loop. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE Straight COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP InitStraight
      SEQTRANSITION TrStart WAIT_FOR True
      SEQSTEP Work
      SEQTRANSITION TrSkip WAIT_FOR True
         SEQFORK Finish
      SEQSTEP Finish
      SEQTRANSITION TrDone WAIT_FOR True
   ENDSEQUENCE

ENDDEF (*BasePicture*);

"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: DuplicateGuard"
(* Direct analyzer fixture for the sfc family.
   Both alternative branches enter on the same guard expression. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   StartCmd: boolean  := False;
   Selector: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE Alt (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Init
      SEQTRANSITION TrGo WAIT_FOR StartCmd
      SEQSTEP Gate
      ALTERNATIVESEQ
         SEQTRANSITION TrA WAIT_FOR Selector == 1
         SEQSTEP BranchA
         SEQTRANSITION TrADone WAIT_FOR True
      ALTERNATIVEBRANCH
         SEQTRANSITION TrB WAIT_FOR Selector == 1
         SEQSTEP BranchB
         SEQTRANSITION TrBDone WAIT_FOR True
      ENDALTERNATIVE
      SEQSTEP Finish
      SEQTRANSITION TrEnd WAIT_FOR True
   ENDSEQUENCE

ENDDEF (*BasePicture*);

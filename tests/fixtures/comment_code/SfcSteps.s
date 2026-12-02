"Syntax version 2.23, date: 2026-11-29-10:00:00.000 N"
"Original file date: ---"
"Program date: 2026-11-29-10:00:00.000, name: SfcSteps"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Ready: boolean  := False;
   Count: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE SfcFlow (SeqControl) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Idle
         ENTERCODE
            Count = 0;
      SEQTRANSITION ToChoice WAIT_FOR Ready
      SEQSTEP Dispatch
         ENTERCODE
            Count = 1;
      ALTERNATIVESEQ
         SEQTRANSITION PickA WAIT_FOR Count > 0
         SEQSTEP BranchA
            ACTIVECODE
               (* Count = Count + 1; *)
         SEQTRANSITION DoneA WAIT_FOR Count > 3
      ALTERNATIVEBRANCH
         SEQTRANSITION PickB WAIT_FOR Count <= 0
         SEQSTEP BranchB
            ACTIVECODE
               (* Count = Count - 1; *)
         SEQTRANSITION DoneB WAIT_FOR Count < 0
      ENDALTERNATIVE
      PARALLELSEQ
         SEQSTEP Left
            ACTIVECODE
               (* Count = Count + 2; *)
      PARALLELBRANCH
         SEQSTEP Right
            ACTIVECODE
               (* Count = Count - 2; *)
      ENDPARALLEL
      SEQTRANSITION AllDone WAIT_FOR Ready
      SUBSEQUENCE Nested
         SEQSTEP Inside
            ACTIVECODE
               (* Count = Count + 3; *)
         SEQTRANSITION InsideDone WAIT_FOR Ready
      ENDSUBSEQUENCE
   ENDSEQUENCE

ENDDEF (*BasePicture*);

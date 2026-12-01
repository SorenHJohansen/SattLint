"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: SeqParEdge"
(* Edge case: parallel branch with two simultaneous steps.
   Grammar rules: seqparallel / PARALLELBRANCH.
   The sequence closes with a transition after the sync step so the block
   loads; the parallel region itself is unchanged. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   DoneA: boolean  := False;
   DoneB: boolean  := False;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE Par (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Init
      SEQTRANSITION TrGo WAIT_FOR True
      PARALLELSEQ
         SEQSTEP BranchA
      PARALLELBRANCH
         SEQSTEP BranchB
      ENDPARALLEL
      SEQTRANSITION TrSync WAIT_FOR DoneA AND DoneB
      SEQSTEP Sync
      SEQTRANSITION TrEnd WAIT_FOR DoneA OR DoneB
   ENDSEQUENCE

ENDDEF (*BasePicture*);

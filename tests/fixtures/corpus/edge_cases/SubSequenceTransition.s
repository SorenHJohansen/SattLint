"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: SubSeqTransEdge"
(* Edge case: transition inside a SUBSEQTRANSITION block.
   Grammar rule: seqtransitionsub.
   The subsequence transition body holds an ALTERNATIVESEQ whose two branches
   open with the same guard, so the sfc analyzer reports a duplicate transition
   guard. The guard scan only reaches that alternative by descending into the
   SUBSEQTRANSITION body, so removing the block or ignoring its body removes
   the finding. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

MODULEPARAMETERS
   Start: boolean  := False;
   Done: boolean  := False;

LOCALVARIABLES
   Step: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE Main (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Idle
         ENTERCODE
            Step = 0;
      SEQTRANSITION Tr1 WAIT_FOR Start
      SEQSTEP Pre
         ENTERCODE
            Step = Step + 1;
      SUBSEQTRANSITION TrSub
         ALTERNATIVESEQ
            SEQTRANSITION TrFast WAIT_FOR Start
            SEQSTEP Fast
               ENTERCODE
                  Step = Step + 1;
            SEQTRANSITION TrFastDone WAIT_FOR Done
         ALTERNATIVEBRANCH
            SEQTRANSITION TrSlow WAIT_FOR Start
            SEQSTEP Slow
               ENTERCODE
                  Step = Step + 1;
            SEQTRANSITION TrSlowDone WAIT_FOR Done
         ENDALTERNATIVE
      ENDSUBSEQTRANSITION
      SEQSTEP Finish
         ENTERCODE
            Step = Step + 1;
      SEQTRANSITION TrEnd WAIT_FOR NOT Start
   ENDSEQUENCE

ENDDEF (*BasePicture*);

"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: SequenceLatch"
(* Synthetic corpus unit for performance and resident-memory checks. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Enable: integer := 0;
   StartCmd: boolean := False;
   Output: integer := 0;
      Flag00: boolean := False;
      Flag01: boolean := False;
      Flag02: boolean := False;
      Flag03: boolean := False;
      Flag04: boolean := False;
      Flag05: boolean := False;
      Flag06: boolean := False;
      Flag07: boolean := False;
      Flag08: boolean := False;
      Flag09: boolean := False;
      Flag10: boolean := False;
      Flag11: boolean := False;
      Flag12: boolean := False;
      Flag13: boolean := False;
      Flag14: boolean := False;
      Flag15: boolean := False;
      Flag16: boolean := False;
      Flag17: boolean := False;
      Flag18: boolean := False;
      Flag19: boolean := False;
      Flag20: boolean := False;
      Flag21: boolean := False;
      Flag22: boolean := False;
      Flag23: boolean := False;
      Flag24: boolean := False;
      Flag25: boolean := False;
      Flag26: boolean := False;
      Flag27: boolean := False;
      Flag28: boolean := False;
      Flag29: boolean := False;
      Flag30: boolean := False;
      Flag31: boolean := False;
   LatchFlag: boolean := False;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE MainSeq (SeqControl, SeqTimer) COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Init
         ENTERCODE
            LatchFlag = False;
      SEQTRANSITION TrStart WAIT_FOR StartCmd
      SEQSTEP Run
         ACTIVECODE
            IF Enable > 0 THEN
               Flag00 = True;
            ELSE
               Flag00 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag01 = True;
            ELSE
               Flag01 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag02 = True;
            ELSE
               Flag02 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag03 = True;
            ELSE
               Flag03 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag04 = True;
            ELSE
               Flag04 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag05 = True;
            ELSE
               Flag05 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag06 = True;
            ELSE
               Flag06 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag07 = True;
            ELSE
               Flag07 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag08 = True;
            ELSE
               Flag08 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag09 = True;
            ELSE
               Flag09 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag10 = True;
            ELSE
               Flag10 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag11 = True;
            ELSE
               Flag11 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag12 = True;
            ELSE
               Flag12 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag13 = True;
            ELSE
               Flag13 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag14 = True;
            ELSE
               Flag14 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag15 = True;
            ELSE
               Flag15 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag16 = True;
            ELSE
               Flag16 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag17 = True;
            ELSE
               Flag17 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag18 = True;
            ELSE
               Flag18 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag19 = True;
            ELSE
               Flag19 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag20 = True;
            ELSE
               Flag20 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag21 = True;
            ELSE
               Flag21 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag22 = True;
            ELSE
               Flag22 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag23 = True;
            ELSE
               Flag23 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag24 = True;
            ELSE
               Flag24 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag25 = True;
            ELSE
               Flag25 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag26 = True;
            ELSE
               Flag26 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag27 = True;
            ELSE
               Flag27 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag28 = True;
            ELSE
               Flag28 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag29 = True;
            ELSE
               Flag29 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag30 = True;
            ELSE
               Flag30 = False;
            ENDIF;
            IF Enable > 0 THEN
               Flag31 = True;
            ELSE
               Flag31 = False;
            ENDIF;
            IF Enable > 0 THEN
               LatchFlag = True;
            ENDIF;
      ALTERNATIVESEQ
         SEQTRANSITION TrA WAIT_FOR Enable == 1
         SEQSTEP BranchA
            ACTIVECODE
               Flag00 = True;
               Flag01 = False;
         SEQTRANSITION DoneA WAIT_FOR True
      ALTERNATIVEBRANCH
         SEQTRANSITION TrB WAIT_FOR Enable == 2
         SEQSTEP BranchB
            ACTIVECODE
               Flag02 = True;
         SEQTRANSITION DoneB WAIT_FOR True
      ENDALTERNATIVE
      SEQSTEP Dispatch
         ENTERCODE
            Output = Output + 0;
      SEQTRANSITION TrFork WAIT_FOR True
      PARALLELSEQ
         SEQSTEP ParA
            ACTIVECODE
               Flag03 = True;
         SEQTRANSITION ParDoneA WAIT_FOR True
         SEQSTEP JoinedA
      PARALLELBRANCH
         SEQSTEP ParB
            ACTIVECODE
               Flag04 = True;
         SEQTRANSITION ParDoneB WAIT_FOR True
         SEQSTEP JoinedB
      ENDPARALLEL
      SEQTRANSITION TrFinish WAIT_FOR True
      SEQSTEP Finish
         ENTERCODE
            Output = Output + 1;
      SEQTRANSITION TrReset WAIT_FOR NOT StartCmd
   ENDSEQUENCE

ENDDEF (*BasePicture*);

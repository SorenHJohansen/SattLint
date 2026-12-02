"Syntax version 2.23, date: 2026-11-29-10:00:00.000 N"
"Original file date: ---"
"Program date: 2026-11-29-10:00:00.000, name: SequenceSteps"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Ready: boolean  := False;
   Count: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   OPENSEQUENCE MainSequence (SeqControl) COORD 0.0, 0.2 OBJSIZE 2.0, 1.68
      (* Count = 0; *)
      SEQINITSTEP InitStep
         ENTERCODE
            (* Ready = False; *)
      SEQTRANSITION ToRunning WAIT_FOR Ready
      SEQSTEP Running
         ACTIVECODE
            (* Count = Count + 1; *)
   ENDOPENSEQUENCE

ENDDEF (*BasePicture*);

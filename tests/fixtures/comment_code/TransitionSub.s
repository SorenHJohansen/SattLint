"Syntax version 2.23, date: 2026-12-26-10:00:00.000 N"
"Original file date: ---"
"Program date: 2026-12-26-10:00:00.000, name: TransitionSub"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Counter: integer  := 0;
   Running: boolean  := False;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   OPENSEQUENCE MainSequence (SeqControl) COORD 0.0, 0.2 OBJSIZE 2.0, 1.68
      SEQINITSTEP InitStep
         ENTERCODE
            Counter = 0;
      SEQTRANSITION ToSub WAIT_FOR Running
      SEQSTEP PreSub
         ACTIVECODE
            Counter = Counter + 2;
      SUBSEQTRANSITION SubFlow
         SEQTRANSITION ToInner WAIT_FOR Running
         SEQSTEP InnerStep
            ACTIVECODE
               (* Counter = Counter + 1; *)
         SEQTRANSITION InnerDone WAIT_FOR NOT Running
      ENDSUBSEQTRANSITION
      SEQSTEP DoneStep
         ACTIVECODE
            Counter = Counter - 1;
      SEQTRANSITION Done WAIT_FOR Running
   ENDOPENSEQUENCE
ENDDEF (*BasePicture*);

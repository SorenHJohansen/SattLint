"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: VariableReadBeforeWriteClean"
(* Control for VariableReadBeforeWrite: every value is written before it is read. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   InputSignal: boolean ;
   OutputSignal: boolean ;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE Lifecycle COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP Start
         ACTIVECODE
            InputSignal = True;
            OutputSignal = InputSignal;
            ObservedSignal = OutputSignal;
      SEQTRANSITION TrDone WAIT_FOR OutputSignal
   ENDSEQUENCE

ENDDEF (*BasePicture*);

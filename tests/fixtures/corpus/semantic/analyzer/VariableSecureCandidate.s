"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: VariableSecureCandidate"
(* A step writes a local that a transition guard reads, so a restart must keep it. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

SUBMODULES
   MixingAfl Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      MediaTargetVol: real ;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
      SEQUENCE OpSeq COORD 0.0 , 0.5 OBJSIZE 1.0, 0.5
         SEQINITSTEP Calc
            ENTERCODE
               MediaTargetVol = 0.0;
         SEQTRANSITION Gate WAIT_FOR MediaTargetVol > 0
      ENDSEQUENCE
   ENDDEF (*MixingAfl*);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

"Syntax version 2.23, date: 2026-11-29-10:00:00.000 N"
"Original file date: ---"
"Program date: 2026-11-29-10:00:00.000, name: ModuleTypeEquation"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   WorkerType = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      Input: integer ;
   LOCALVARIABLES
      Held: integer  := 0;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ModuleCode
      EQUATIONBLOCK TypedefWork :
         (* Held = Input; *)
   ENDDEF (*WorkerType*);

LOCALVARIABLES
   Source: integer  := 3;

SUBMODULES
   Worker1 Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       ) : WorkerType (
      Input => Source);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

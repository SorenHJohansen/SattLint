"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: UnusedModuleType"
(* Direct analyzer fixture for the moduletype-usage family.
   SpareType is declared in the target and never instantiated. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   SpareType = MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      Value: integer  := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Spare COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Value = 0;
   ENDDEF (*SpareType*);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

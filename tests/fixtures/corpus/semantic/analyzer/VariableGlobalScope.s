"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: VariableGlobalScope"
(* The program global is used only inside one submodule subtree. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   SharedValue: integer  := 0;

SUBMODULES
   Writer Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      SharedValue: integer;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Write COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      SharedValue = 1;
   ENDDEF (*Writer*) ( SharedValue => SharedValue );

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: {unit_name}"
(* Generated benchmark unit. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Worker = MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      Input: integer;
   LOCALVARIABLES
      Output: integer := 0;
      Acc: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Work COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
{body}
      Output = Acc;
   ENDDEF (*Worker*);

SUBMODULES
   Worker1 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : Worker (
      Input => Acc);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

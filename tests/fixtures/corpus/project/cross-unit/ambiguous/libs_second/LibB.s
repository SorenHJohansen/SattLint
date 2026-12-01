"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: LibB"
(* Cross-unit corpus fixture: second library root.
   Declares Shared with a different local than the first root, and instances it
   inside this unit. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Shared = MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      SecondLocal: integer := 2;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ENDDEF (*Shared*);

SUBMODULES
   LocalShared Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : Shared;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

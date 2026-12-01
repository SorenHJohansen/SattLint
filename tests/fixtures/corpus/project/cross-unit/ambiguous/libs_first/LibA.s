"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: LibA"
(* Cross-unit corpus fixture: first library root.
   Declares Shared with a local the other root does not have, so a consumer can
   prove which definition it bound, and instances it inside this unit. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Shared = MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      FirstLocal: integer := 1;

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

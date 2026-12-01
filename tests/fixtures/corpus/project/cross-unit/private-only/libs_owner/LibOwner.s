"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: LibOwner"
(* Cross-unit corpus fixture: owner library.
   Declares a private Internal type with a local no other definition has, and
   instances it inside this unit as the language requires. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Internal = PRIVATE_ MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      OwnerLocal: integer := 1;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ENDDEF (*Internal*);

SUBMODULES
   OwnerInst Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : Internal;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

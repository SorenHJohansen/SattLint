"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: LibPublic"
(* Cross-unit corpus fixture: public library.
   Declares a public Internal type with a different local than the private one
   in LibOwner, so a consumer can prove which definition it bound. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Internal = MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      PublicLocal: integer := 2;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ENDDEF (*Internal*);

SUBMODULES
   PublicInst Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : Internal;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

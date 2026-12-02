"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: MiddleLib"
(* Cross-unit corpus fixture: middle library.
   MiddleType instances the leaf type and declares a variable of the leaf
   library's nested record, so a reference crosses two libraries. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   MiddleType = MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      Status: LeafStatus ;
      Output: integer := 0;

   SUBMODULES
      Inner Invocation
         ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3
          ) : LeafType;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ENDDEF (*MiddleType*);

SUBMODULES
   LocalMiddle Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : MiddleType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

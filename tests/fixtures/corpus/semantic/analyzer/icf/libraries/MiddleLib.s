"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: MiddleLib"
(* ICF corpus fixture: middle library.
   OuterType holds an instance of InnerType, so an ICF path crosses two
   libraries before it reaches a variable. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   OuterType = MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      Output: integer := 0;

   SUBMODULES
      Inner Invocation
         ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3
          ) : InnerType;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ENDDEF (*OuterType*);

SUBMODULES
   LocalOuter Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : OuterType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

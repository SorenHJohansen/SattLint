"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: App"
(* Cross-unit corpus fixture: program importing a private and a public type of
   the same name. The invocation must bind the public definition. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

SUBMODULES
   Consumer Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : Internal;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

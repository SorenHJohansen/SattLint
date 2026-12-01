"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: App"
(* Cross-unit corpus fixture: program importing two library roots that each
   declare Shared. No library and no sidecar picks one definition. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

SUBMODULES
   Consumer Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : Shared;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

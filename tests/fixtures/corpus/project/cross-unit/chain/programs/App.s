"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: App"
(* Cross-unit corpus fixture: program.
   App instances MiddleType, which instances LeafType, which owns the nested
   record. The program itself never names either library. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

SUBMODULES
   Chain Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : MiddleType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

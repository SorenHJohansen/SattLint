"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: IcfProgram"
(* ICF corpus fixture: program that instances a library module type.
   Unit10 and Unit20 are mapped identically, Unit30 differs. Every ICF path
   crosses MiddleLib and InnerLib before it reaches a variable. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

SUBMODULES
   Unit10 Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : OuterType;

   Unit20 Invocation
      ( 0.6 , 0.1 , 0.0 , 0.4 , 0.4
       ) : OuterType;

   Unit30 Invocation
      ( 0.1 , 0.6 , 0.0 , 0.4 , 0.4
       ) : OuterType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

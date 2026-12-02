"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: GapLib"
(* ICF gap fixture: library module type with one local variable and a record. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   GapStatus = RECORD DateCode_ 1
      OPR_ID: integer := 0;
   ENDDEF
    (*GapStatus*);

TYPEDEFINITIONS
   GapType = MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      Output: integer := 0;
      T: GapStatus ;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ENDDEF (*GapType*);

SUBMODULES
   LocalGap Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : GapType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: InnerLib"
(* ICF corpus fixture: leaf library.
   Declares the module type and journal record that the ICF paths resolve
   through. The module type is instanced here as well, because a library owns
   the types it declares. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   InnerStatus = RECORD DateCode_ 1
      OPR_ID: integer := 0;
      CR_ID: integer := 0;
      CYCLE: integer := 0;
      SEQ: integer := 0;
      TRY: integer := 0;
      TIME: time ;
   ENDDEF
    (*InnerStatus*);

TYPEDEFINITIONS
   InnerType = MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      T: InnerStatus ;
      Output: integer := 0;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ENDDEF (*InnerType*);

SUBMODULES
   LocalInner Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : InnerType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

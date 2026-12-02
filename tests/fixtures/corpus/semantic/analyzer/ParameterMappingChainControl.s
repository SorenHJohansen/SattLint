"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: ParameterMappingChainControl"
(* Control for ParameterMappingChain: the chain is rooted in a literal, so the
   program local is unused. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   GrandType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Input2: integer  := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Input2 = Input2 + Input2;
   ENDDEF (*GrandType*);

   ChildType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Input1: integer  := 0;
   SUBMODULES
      Grand Invocation
         ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
          ) : GrandType (Input2 => Input1);
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*ChildType*);

LOCALVARIABLES
   Signal: integer  := 0;

SUBMODULES
   Child Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : ChildType (Input1 => 0);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

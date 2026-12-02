"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: LeafLib"
(* Cross-unit corpus fixture: leaf library.
   Declares a record whose field is another record, and the module type that
   owns the whole nested record. MiddleLib reaches both one hop away, App two
   hops away. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   LeafDetail = RECORD DateCode_ 1
      Count: integer := 0;
   ENDDEF
    (*LeafDetail*);
   LeafStatus = RECORD DateCode_ 2
      Detail: LeafDetail ;
      Code: integer := 0;
   ENDDEF
    (*LeafStatus*);

TYPEDEFINITIONS
   LeafType = MODULEDEFINITION DateCode_ 2
   LOCALVARIABLES
      Data: LeafStatus ;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ENDDEF (*LeafType*);

SUBMODULES
   LocalLeaf Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : LeafType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

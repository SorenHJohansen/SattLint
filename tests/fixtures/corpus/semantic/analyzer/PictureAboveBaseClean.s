"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: PictureAboveBaseClean"
(* Control for PictureAboveBase: the companion path resolves to a declared child. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   PanelType = MODULEDEFINITION DateCode_ 1
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*PanelType*);

SUBMODULES
   Panel Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : PanelType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
GraphObjects :
   CompositeObject

ENDDEF (*BasePicture*);

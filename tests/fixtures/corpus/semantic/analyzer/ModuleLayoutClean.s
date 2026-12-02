"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: ModuleLayoutClean"
(* Control for ModuleLayoutDefects: centered clipping, on-grid size, object inside. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Square = MODULEDEFINITION DateCode_ 1
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*Square*);

SUBMODULES
   Square1 Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : Square;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
GraphObjects :
   RectangleObject ( -0.5 , 0.5 ) ( 0.5 , -0.5 )
      OutlineColour : Colour0 = 5

ENDDEF (*BasePicture*);

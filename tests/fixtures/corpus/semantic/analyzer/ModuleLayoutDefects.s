"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: ModuleLayoutDefects"
(* One module type per layout defect plus a graph object outside the base clipping. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   EmptyClip = MODULEDEFINITION DateCode_ 1
   ModuleDef
   ClippingBounds = ( 0.0 , 0.0 ) ( 0.0 , 0.0 )
   ENDDEF (*EmptyClip*);

   SkewedOrigin = MODULEDEFINITION DateCode_ 1
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.02 )
   ENDDEF (*SkewedOrigin*);

   OddSize = MODULEDEFINITION DateCode_ 1
   ModuleDef
   ClippingBounds = ( -1.005 , -1.0 ) ( 1.005 , 1.0 )
   ENDDEF (*OddSize*);

SUBMODULES
   Empty1 Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : EmptyClip;

   Skewed1 Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : SkewedOrigin;

   Odd1 Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : OddSize;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
GraphObjects :
   RectangleObject ( 2.0 , 2.0 ) ( 3.0 , 3.0 )
      OutlineColour : Colour0 = 5

ENDDEF (*BasePicture*);

"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: FrameModuleInv"
(* Edge case: FRAME_MODULE (Frame_Module) invocation syntax on base module.
   Grammar rule: frame_module.
   This is a load-only edge. No selectable analyzer reads the Frame_Module
   marker, so the pinned findings below come from the child type and its
   instance, not from the marker itself. The fixture still proves the marker
   loads and round-trips; it makes no analyzer claim about frame modules. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1 (Frame_Module)

TYPEDEFINITIONS
   FrameChild = MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      Value: integer  := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*FrameChild*);

SUBMODULES
   FrameInst Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : FrameChild;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

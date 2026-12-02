"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: OffGridModule"
(* Direct analyzer fixture for the module-layout family.
   The child sits at 0.05 on both axes, which is half a 0.02 drawing grid step
   away from the grid. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   CellType = MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      Value: integer  := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Cell COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Value = 1;
   ENDDEF (*CellType*);

SUBMODULES
   Cell Invocation
      ( 0.05 , 0.05 , 0.0 , 0.4 , 0.4
       ) : CellType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

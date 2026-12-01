"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: PrivateModuleType"
(* The private helper type is file scoped, so only the public twin is unused. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   Helper = PRIVATE_ MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      Value: integer  := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Spare COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Value = 0;
   ENDDEF (*Helper*);

   PublicTwin = MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      Value: integer  := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Spare COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Value = 0;
   ENDDEF (*PublicTwin*);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

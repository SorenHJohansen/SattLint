"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: DataflowConditionDefects"
(* A constant is overwritten after a read, and a condition compares one
   variable with itself. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Sample: integer  := 0;
   Mirror: integer  := 0;
   Count: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Sample = 1;
      Mirror = Sample;
      Sample = 2;
      IF Count == Count THEN
         Count = Count + 1;
      ENDIF;

ENDDEF (*BasePicture*);

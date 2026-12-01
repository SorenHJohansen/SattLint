"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: DataflowConditionClean"
(* Control for DataflowConditionDefects: one constant write read once, and a
   condition that compares two different variables. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Sample: integer  := 0;
   Mirror: integer  := 0;
   Count: integer ;
   Limit: integer ;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Sample = 1;
      Mirror = Sample;
      IF Count == Limit THEN
         Count = Count + 1;
      ENDIF;

ENDDEF (*BasePicture*);

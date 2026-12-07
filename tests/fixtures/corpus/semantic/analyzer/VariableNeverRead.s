"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: VariableNeverRead"
(* Direct analyzer fixture for the variables family.
   Sink is written and never read, and Source is only read and is not Const. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Sink: integer  := 0;
   Source: integer  := 5;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      Sink = Source + 42;

ENDDEF (*BasePicture*);

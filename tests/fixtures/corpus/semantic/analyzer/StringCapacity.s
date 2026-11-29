"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: StringCapacity"
(* Direct analyzer fixture for the string-capacity family.
   CopyString moves a 16 character constant into an identstring local, past the
   procedure argument capacity. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   LongSource: string Const  := "ABCDEFGHIJKLMNOP";
   BatchName: identstring  := "";
   Status: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      CopyString(LongSource, BatchName, Status);

ENDDEF (*BasePicture*);

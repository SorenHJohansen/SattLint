"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: OldNewStateField"
(* EDGE CASE: :Old accessed on a dotted record field that is declared State.
   Validation resolves the final field's state flag, not just the root record
   variable. CMD.WaterPipeFull:Old is valid because the leaf field
   WaterPipeFull is declared with the State modifier.
   The equation writes the field and then reads its :Old value in the same
   scan, so the dataflow analyzer reports a stale :Old read. The finding only
   exists when :Old is resolved on the dotted state field. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   CmdType = RECORD DateCode_ 1
      WaterPipeFull: boolean State  := False;
      Other: boolean  := False;
   ENDDEF
    (*CmdType*);

LOCALVARIABLES
   CMD: CmdType ;
   PipeJustFull: boolean  := False;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      CMD.WaterPipeFull = True;
      PipeJustFull = CMD.WaterPipeFull:Old;

ENDDEF (*BasePicture*);

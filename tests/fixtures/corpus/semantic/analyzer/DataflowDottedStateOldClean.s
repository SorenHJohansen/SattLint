"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: DataflowDottedStateOldClean"
(* Control for DataflowDottedStateOld: the current value is read instead. *)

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
      PipeJustFull = CMD.WaterPipeFull;

ENDDEF (*BasePicture*);

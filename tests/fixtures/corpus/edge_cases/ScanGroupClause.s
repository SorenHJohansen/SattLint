"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: ScanGroupClause"
(* Edge case: scan_group clause on the module definition header.
   Grammar rule: scan_group.
   'FastScan' is the group name the clause names. It is declared as a local and
   read only from that clause, so the variables analyzer reports it read-only
   but not const. If the clause were dropped or ignored, 'FastScan' would be
   unused and the finding would change. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1 (GroupConn=FastScan)

LOCALVARIABLES
   FastScan: integer  := 0;
   InputA: integer  := 0;
   OutputB: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Fast COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      OutputB = InputA + 1;

ENDDEF (*BasePicture*);

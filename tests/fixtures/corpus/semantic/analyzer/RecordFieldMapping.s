"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: RecordFieldMapping"
(* A parameter mapping sources a leaf inside a nested record, so that leaf is
   used and only its sibling stays unused. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   OpType = RECORD DateCode_ 1
      LOP19: boolean  := False;
      LOP20: boolean  := False;
   ENDDEF
    (*OpType*);

TYPEDEFINITIONS
   PanelType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      ThisOPStation: boolean  := False;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK ReadParam COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      ThisOPStation = ThisOPStation;
   ENDDEF (*PanelType*);

LOCALVARIABLES
   Config: OpType ;

SUBMODULES
   Panel Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : PanelType (ThisOPStation => Config.LOP19);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

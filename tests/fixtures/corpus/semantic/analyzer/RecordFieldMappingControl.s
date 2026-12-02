"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: RecordFieldMappingControl"
(* Control for RecordFieldMapping: the mapping sources a scalar, so both record
   leaves are unused. *)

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
   ScalarValue: boolean  := False;

SUBMODULES
   Panel Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : PanelType (ThisOPStation => ScalarValue);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

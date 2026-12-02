"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: VariableRecordOrder"
(* A positional record read depends on the record's declared component order. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   SensorType = RECORD DateCode_ 1
      First: integer  := 0;
      Second: real  := 0.0;
   ENDDEF
    (*SensorType*);

LOCALVARIABLES
   Sensor: SensorType ;
   Copy: SensorType ;
   Status: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      GetRecordComponent(Sensor, 2, Copy, Status);

ENDDEF (*BasePicture*);

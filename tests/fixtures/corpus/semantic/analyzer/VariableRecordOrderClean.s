"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: VariableRecordOrderClean"
(* Control for VariableRecordOrder: a named field read has no positional dependence. *)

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

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Copy.Second = Sensor.Second;

ENDDEF (*BasePicture*);

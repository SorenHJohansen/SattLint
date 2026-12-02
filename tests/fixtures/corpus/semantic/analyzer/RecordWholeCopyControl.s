"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: RecordWholeCopyControl"
(* Control for RecordWholeCopy: a per-field copy leaves the other field unused. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   SensorType = RECORD DateCode_ 1
      UsedField: real  := 0.0;
      SpareField: real  := 0.0;
   ENDDEF
    (*SensorType*);

LOCALVARIABLES
   Source: SensorType ;
   Copy: SensorType ;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Source.UsedField = 1.0;
      Copy.UsedField = Source.UsedField;

ENDDEF (*BasePicture*);

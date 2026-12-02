"Syntax version 2.23, date: 2026-11-29-10:00:00.000 N"
"Original file date: ---"
"Program date: 2026-11-29-10:00:00.000, name: RecordTypedef"
(* A record typedef sits between the header and the module code. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   ReadingType = RECORD DateCode_ 2
      Value: integer  := 0;
      Valid: boolean  := False;
   ENDDEF
    (*ReadingType*);

LOCALVARIABLES
   Reading: ReadingType ;
   Output: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ModuleCode
   EQUATIONBLOCK Read :
      (* Reading.Value = 0; *)
      Output = Reading.Value;
   EQUATIONBLOCK Publish :
      (* Output = Reading.Value + 1; *)

ENDDEF (*BasePicture*);

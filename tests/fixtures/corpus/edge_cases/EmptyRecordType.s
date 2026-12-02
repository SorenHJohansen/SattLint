"Syntax version 2.23, date: 2026-06-19-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-19-12:00:00.000, name: EmptyRecordType"
(* Edge case: RECORD type with zero fields.
   Grammar rule: RECORD empty field list.
   This is a load-only edge. No selectable analyzer inspects a record's field
   count, so the pinned findings come from the unused variable and the unused
   non-empty record; they do not assert anything about empty-record-ness. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   EmptyRec = RECORD DateCode_ 1
   ENDDEF
    (*EmptyRec*);

   MarkerRec = RECORD DateCode_ 1
      Marker: boolean  := True;
      Count: integer  := 0;
   ENDDEF
    (*MarkerRec*);

LOCALVARIABLES
   Marker: MarkerRec ;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

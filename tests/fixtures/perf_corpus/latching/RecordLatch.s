"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: RecordLatch"
(* Synthetic corpus unit for performance and resident-memory checks. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   LatchRecord = RECORD DateCode_ 9
      Armed: boolean State := False;
      Tripped: boolean State := False;
      Count: integer := 0;
   ENDDEF
    (*LatchRecord*);

TYPEDEFINITIONS
   RecordLatchType = MODULEDEFINITION DateCode_ 10
   MODULEPARAMETERS
      Enable: integer;
   LOCALVARIABLES
      Data: LatchRecord;
      Acc: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Main COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 0;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 1;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 2;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 3;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 4;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 5;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 6;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 7;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 8;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 9;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 10;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 11;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 12;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 13;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 14;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 15;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 16;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 17;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 18;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 19;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 20;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 21;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 22;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 23;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 24;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 25;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 26;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 27;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 28;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 29;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 30;
      IF Enable > 0 THEN
         Data.Armed = True;
      ELSE
         Data.Armed = False;
      ENDIF;
      Data.Count = 31;
      IF Enable > 0 THEN
         Data.Armed = True;
      ENDIF;
   ENDDEF (*RecordLatchType*);

LOCALVARIABLES
   Enable: integer := 0;
   Output: integer := 0;

SUBMODULES
   Latch1 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : RecordLatchType (
      Enable => Enable);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      Enable = Enable + 1;
      Output = Enable;

ENDDEF (*BasePicture*);

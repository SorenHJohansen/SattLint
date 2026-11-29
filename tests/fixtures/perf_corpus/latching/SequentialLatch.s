"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: SequentialLatch"
(* Synthetic corpus unit for performance and resident-memory checks. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   SequentialLatchType = MODULEDEFINITION DateCode_ 10
   MODULEPARAMETERS
      Enable: integer;
   LOCALVARIABLES
      Stage00: boolean := False;
      Stage01: boolean := False;
      Stage02: boolean := False;
      Stage03: boolean := False;
      Stage04: boolean := False;
      Stage05: boolean := False;
      Stage06: boolean := False;
      Stage07: boolean := False;
      Stage08: boolean := False;
      Stage09: boolean := False;
      Stage10: boolean := False;
      Stage11: boolean := False;
      Stage12: boolean := False;
      Stage13: boolean := False;
      Stage14: boolean := False;
      Stage15: boolean := False;
      Stage16: boolean := False;
      Stage17: boolean := False;
      Stage18: boolean := False;
      Stage19: boolean := False;
      Stage20: boolean := False;
      Stage21: boolean := False;
      Stage22: boolean := False;
      Stage23: boolean := False;
      Stage24: boolean := False;
      Stage25: boolean := False;
      Stage26: boolean := False;
      Stage27: boolean := False;
      Stage28: boolean := False;
      Stage29: boolean := False;
      Stage30: boolean := False;
      Stage31: boolean := False;
      Stage32: boolean := False;
      Stage33: boolean := False;
      Stage34: boolean := False;
      Stage35: boolean := False;
      Stage36: boolean := False;
      Stage37: boolean := False;
      Stage38: boolean := False;
      Stage39: boolean := False;
      Stage40: boolean := False;
      Stage41: boolean := False;
      Stage42: boolean := False;
      Stage43: boolean := False;
      Stage44: boolean := False;
      Stage45: boolean := False;
      Stage46: boolean := False;
      Stage47: boolean := False;
      Stage48: boolean := False;
      Stage49: boolean := False;
      Stage50: boolean := False;
      Stage51: boolean := False;
      Stage52: boolean := False;
      Stage53: boolean := False;
      Stage54: boolean := False;
      Stage55: boolean := False;
      Stage56: boolean := False;
      Stage57: boolean := False;
      Stage58: boolean := False;
      Stage59: boolean := False;
      Stage60: boolean := False;
      Stage61: boolean := False;
      Stage62: boolean := False;
      Stage63: boolean := False;
      Stage64: boolean := False;
      Acc: integer := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      IF Enable > 0 THEN
         Stage00 = True;
      ELSE
         Stage00 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage01 = True;
      ELSE
         Stage01 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage02 = True;
      ELSE
         Stage02 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage03 = True;
      ELSE
         Stage03 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage04 = True;
      ELSE
         Stage04 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage05 = True;
      ELSE
         Stage05 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage06 = True;
      ELSE
         Stage06 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage07 = True;
      ELSE
         Stage07 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage08 = True;
      ELSE
         Stage08 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage09 = True;
      ELSE
         Stage09 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage10 = True;
      ELSE
         Stage10 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage11 = True;
      ELSE
         Stage11 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage12 = True;
      ELSE
         Stage12 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage13 = True;
      ELSE
         Stage13 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage14 = True;
      ELSE
         Stage14 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage15 = True;
      ELSE
         Stage15 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage16 = True;
      ELSE
         Stage16 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage17 = True;
      ELSE
         Stage17 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage18 = True;
      ELSE
         Stage18 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage19 = True;
      ELSE
         Stage19 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage20 = True;
      ELSE
         Stage20 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage21 = True;
      ELSE
         Stage21 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage22 = True;
      ELSE
         Stage22 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage23 = True;
      ELSE
         Stage23 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage24 = True;
      ELSE
         Stage24 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage25 = True;
      ELSE
         Stage25 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage26 = True;
      ELSE
         Stage26 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage27 = True;
      ELSE
         Stage27 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage28 = True;
      ELSE
         Stage28 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage29 = True;
      ELSE
         Stage29 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage30 = True;
      ELSE
         Stage30 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage31 = True;
      ELSE
         Stage31 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage32 = True;
      ELSE
         Stage32 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage33 = True;
      ELSE
         Stage33 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage34 = True;
      ELSE
         Stage34 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage35 = True;
      ELSE
         Stage35 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage36 = True;
      ELSE
         Stage36 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage37 = True;
      ELSE
         Stage37 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage38 = True;
      ELSE
         Stage38 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage39 = True;
      ELSE
         Stage39 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage40 = True;
      ELSE
         Stage40 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage41 = True;
      ELSE
         Stage41 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage42 = True;
      ELSE
         Stage42 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage43 = True;
      ELSE
         Stage43 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage44 = True;
      ELSE
         Stage44 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage45 = True;
      ELSE
         Stage45 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage46 = True;
      ELSE
         Stage46 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage47 = True;
      ELSE
         Stage47 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage48 = True;
      ELSE
         Stage48 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage49 = True;
      ELSE
         Stage49 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage50 = True;
      ELSE
         Stage50 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage51 = True;
      ELSE
         Stage51 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage52 = True;
      ELSE
         Stage52 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage53 = True;
      ELSE
         Stage53 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage54 = True;
      ELSE
         Stage54 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage55 = True;
      ELSE
         Stage55 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage56 = True;
      ELSE
         Stage56 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage57 = True;
      ELSE
         Stage57 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage58 = True;
      ELSE
         Stage58 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage59 = True;
      ELSE
         Stage59 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage60 = True;
      ELSE
         Stage60 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage61 = True;
      ELSE
         Stage61 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage62 = True;
      ELSE
         Stage62 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage63 = True;
      ELSE
         Stage63 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage64 = True;
      ELSE
         Stage64 = False;
      ENDIF;
      IF Enable > 0 THEN
         Stage00 = True;
      ENDIF;
   ENDDEF (*SequentialLatchType*);

LOCALVARIABLES
   Enable: integer := 0;
   Output: integer := 0;

SUBMODULES
   Latch1 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : SequentialLatchType (
      Enable => Enable);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Enable = Enable + 1;
      Output = Enable;

ENDDEF (*BasePicture*);

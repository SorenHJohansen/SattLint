"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: RatioController"
(* Synthetic corpus unit for performance and resident-memory checks. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   RatioControllerData = RECORD DateCode_ 9
      Value: integer := 0;
      Scaled: real := 0.0;
      Valid: boolean State := False;
   ENDDEF
    (*RatioControllerData*);

TYPEDEFINITIONS
   RatioControllerType = MODULEDEFINITION DateCode_ 10
   MODULEPARAMETERS
      Primary: integer;
      Secondary: integer;
   LOCALVARIABLES
      Acc: integer := 0;
      Scaled: real := 0.0;
      Flag: boolean := False;
      Label: string := "idle";
      Data: RatioControllerData;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Run COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Acc = Acc + Primary;
      Scaled = Acc * 0.1;
      Flag = Acc > 0;
      IF Flag THEN
         CopyString(Label, "run", Acc);
      ELSE
         CopyString(Label, "idle", Acc);
      ENDIF;
      Scaled = Scaled + 0.5;
      Acc = Acc + Primary;
      Scaled = Acc * 0.1;
      Flag = Acc > 0;
      IF Flag THEN
         CopyString(Label, "run", Acc);
      ELSE
         CopyString(Label, "idle", Acc);
      ENDIF;
      Scaled = Scaled + 0.5;
      Acc = Acc + Primary;
      Scaled = Acc * 0.1;
      Flag = Acc > 0;
      IF Flag THEN
         CopyString(Label, "run", Acc);
      ELSE
         CopyString(Label, "idle", Acc);
      ENDIF;
      Scaled = Scaled + 0.5;
      Acc = Acc + Primary;
      Scaled = Acc * 0.1;
      Flag = Acc > 0;
      IF Flag THEN
         CopyString(Label, "run", Acc);
      ELSE
         CopyString(Label, "idle", Acc);
      ENDIF;
      Scaled = Scaled + 0.5;
      Acc = Acc + Primary;
      Scaled = Acc * 0.1;
      Flag = Acc > 0;
      IF Flag THEN
         CopyString(Label, "run", Acc);
      ELSE
         CopyString(Label, "idle", Acc);
      ENDIF;
      Scaled = Scaled + 0.5;
      Acc = Acc + Primary;
      Scaled = Acc * 0.1;
      Flag = Acc > 0;
      IF Flag THEN
         CopyString(Label, "run", Acc);
      ELSE
         CopyString(Label, "idle", Acc);
      ENDIF;
      Scaled = Scaled + 0.5;
      Acc = Acc + Primary;
      Scaled = Acc * 0.1;
      Flag = Acc > 0;
      IF Flag THEN
         CopyString(Label, "run", Acc);
      ELSE
         CopyString(Label, "idle", Acc);
      ENDIF;
      Scaled = Scaled + 0.5;
      Acc = Acc + Primary;
      Scaled = Acc * 0.1;
      Flag = Acc > 0;
      Data.Value = Acc;
      Data.Valid = Flag;
      Acc = Acc + Secondary;
   ENDDEF (*RatioControllerType*);

LOCALVARIABLES
   Demand: integer := 0;
   Output: integer := 0;

SUBMODULES
   Self1 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : RatioControllerType (
      Primary => Demand,
      Secondary => Demand);
   Dep010 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : PidLoopType (
      Setpoint => Demand,
      Feedback => Demand);
   Dep020 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : FlowMeterType (
      Raw => Demand,
      Enable => Demand);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Demand = Demand + 1;
      Output = Demand;

ENDDEF (*BasePicture*);

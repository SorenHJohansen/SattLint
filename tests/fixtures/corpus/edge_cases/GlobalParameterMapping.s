"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: GlobalParamMap"
(* Covers mixed GLOBAL and non-global parameter mappings on the same submodule.
   'Setpoint' and 'Gain' map from caller locals, while 'SharedBias' maps from
   the root global 'GlobalBias' through the GLOBAL keyword.
   No selectable analyzer distinguishes a GLOBAL-mapped source from a normal
   mapping today, so this case stays schema-only until one does. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   ControllerType = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Setpoint: real  := 0.0;
      Gain: real  := 1.0;
      SharedBias: real  := 0.0;
      EnableControl: boolean  := False;
   LOCALVARIABLES
      Error: real  := 0.0;
      Output: real  := 0.0;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK Ctrl COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      IF EnableControl THEN
         Error = Setpoint - Output;
         Output = Output + Gain * Error + SharedBias;
      ENDIF;

   ENDDEF (*ControllerType*);

LOCALVARIABLES
   LocalSetpoint: real  := 75.0;
   LocalGain: real  := 0.5;
   LocalEnable: boolean  := True;
   GlobalBias: real  := 0.0;

SUBMODULES
   Ctrl Invocation
      ( 0.1 , 0.1 , 0.0 , 0.8 , 0.8
       ) : ControllerType (
      Setpoint => LocalSetpoint,
      Gain => LocalGain,
      SharedBias => GLOBAL GlobalBias,
      EnableControl => LocalEnable);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0 , 0.0 OBJSIZE 1.0 , 1.0 :
      LocalSetpoint = LocalSetpoint + 0.1;
      GlobalBias = LocalGain;

ENDDEF (*BasePicture*);

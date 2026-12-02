"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: Line06"
(* Synthetic corpus unit for performance and resident-memory checks. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Demand: integer := 0;
   Output: integer := 0;

SUBMODULES
   Machine010 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : MixerSkidType (
      Demand => Demand,
      Level => Demand,
      Heat => Demand);
   Machine020 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : ReactorSkidType (
      Demand => Demand,
      Raw => Demand,
      Start => Demand);
   Machine030 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : FillingStationType (
      Demand => Demand,
      Raw => Demand,
      Command => Demand);
   Machine040 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : LineSupervisorType (
      Start => Demand,
      Recipe => Demand);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0 , 1.0 :
      Demand = Demand + 1;
      Output = Demand;

ENDDEF (*BasePicture*);

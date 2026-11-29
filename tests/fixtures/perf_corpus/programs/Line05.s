"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: Line05"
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
       ) : DrainSystemType (
      Command => Demand,
      Level => Demand,
      Start => Demand);
   Machine020 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : DosingSkidType (
      Demand => Demand,
      Raw => Demand,
      Pulse => Demand);
   Machine030 Invocation
      ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
       ) : LineCoordinatorType (
      Start => Demand,
      Command => Demand);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0 , 1.0 :
      Demand = Demand + 1;
      Output = Demand;

ENDDEF (*BasePicture*);

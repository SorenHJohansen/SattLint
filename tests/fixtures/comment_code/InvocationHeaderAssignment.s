"Syntax version 2.23, date: 2026-11-29-10:00:00.000 N"
"Original file date: ---"
"Program date: 2026-11-29-10:00:00.000, name: InvocationHeaderAssign"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Output: integer  := 0;

SUBMODULES
   Child Invocation
      ( 0.0 , 0.0 , 0.0 , 0.5 , 0.5
       Gain = 5 ) : MODULEDEFINITION DateCode_ 2
   MODULEPARAMETERS
      Gain: integer ;
   LOCALVARIABLES
      Inside: integer  := 0;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ModuleCode
      EQUATIONBLOCK Inner :
         (* Inside = Gain + 1; *)
   ENDDEF (*Child*);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ModuleCode
   EQUATIONBLOCK Main :
      (* Output = 2; *)

ENDDEF (*BasePicture*);

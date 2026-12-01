"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: DataflowNonStateSites"
(* Two submodules write the same program global from their equation blocks. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   SharedValue: integer  := 0;

SUBMODULES
   WriterA Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : MODULEDEFINITION DateCode_ 1
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK WriteA COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      SharedValue = 1;
   ENDDEF (*WriterA*);

   WriterB Invocation
      ( 0.2 , 0.2 , 0.0 , 0.4 , 0.4
       ) : MODULEDEFINITION DateCode_ 1
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK WriteB COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      SharedValue = 2;
   ENDDEF (*WriterB*);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

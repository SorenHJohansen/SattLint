"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: DataflowNonStateSitesClean"
(* Control for DataflowNonStateSites: only one submodule writes the global. *)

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

   ReaderB Invocation
      ( 0.2 , 0.2 , 0.0 , 0.4 , 0.4
       ) : MODULEDEFINITION DateCode_ 1
   LOCALVARIABLES
      Copy: integer  := 0;
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ModuleCode
   EQUATIONBLOCK ReadB COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Copy = SharedValue;
   ENDDEF (*ReaderB*);

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

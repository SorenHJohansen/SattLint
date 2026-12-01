"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: LibA"

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   LibAType = MODULEDEFINITION DateCode_ 2
   SUBMODULES
      Inner Invocation
         ( 0.1 , 0.1 , 0.0 , 0.3 , 0.3
          ) : LibBType;

   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

   ENDDEF (*LibAType*);

SUBMODULES
   LocalA Invocation
      ( 0.1 , 0.1 , 0.0 , 0.4 , 0.4
       ) : LibAType;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

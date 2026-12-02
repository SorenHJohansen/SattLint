"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: LibraryContracts"
(* Direct analyzer fixture for the library-contracts family.
   Slot3 maps the hardware Name parameter to a different literal, and Header1
   maps DispHeader Usage to an undocumented value. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   dim16 = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Name: identstring  := "";
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*dim16*);

   DispHeader = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Usage: identstring  := "";
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*DispHeader*);

SUBMODULES
   Slot3 Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : dim16 (
      Name => "Slot4");
   Header1 Invocation
      ( 0.5 , 0.0 , 0.0 , 0.4 , 0.4
       ) : DispHeader (
      Usage => "Status");

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: AlarmCompositeTags"
(* Two instances of each composite tag module type reuse one assembled tag. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   OpMessage = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      TagPrefix: tagstring := "";
      TagSuffixAck: tagstring := "";
      TagSuffixInfo: tagstring := "";
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*OpMessage*);

   EventP2 = MODULEDEFINITION DateCode_ 1
   MODULEPARAMETERS
      Prefix: tagstring := "";
      Delimiter: tagstring := "";
      Name: tagstring := "";
   ModuleDef
   ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
   ENDDEF (*EventP2*);

SUBMODULES
   MessageA Invocation
      ( 0.0 , 0.0 , 0.0 , 0.4 , 0.4
       ) : OpMessage (TagPrefix => "PUMP", TagSuffixAck => "ACK", TagSuffixInfo => "INFO");

   MessageB Invocation
      ( 0.2 , 0.2 , 0.0 , 0.4 , 0.4
       ) : OpMessage (TagPrefix => "PUMP", TagSuffixAck => "ACK", TagSuffixInfo => "INFO");

   EventA Invocation
      ( 0.4 , 0.4 , 0.0 , 0.4 , 0.4
       ) : EventP2 (Prefix => "PUMP", Delimiter => ".", Name => "START");

   EventB Invocation
      ( 0.6 , 0.6 , 0.0 , 0.4 , 0.4
       ) : EventP2 (Prefix => "PUMP", Delimiter => ".", Name => "START");

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )

ENDDEF (*BasePicture*);

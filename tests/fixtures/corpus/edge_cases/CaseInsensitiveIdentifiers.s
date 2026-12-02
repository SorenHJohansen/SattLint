"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: CaseInsensitiveIds"
(* Covers case-insensitive identifier matching.
   SattLine identifiers compare case-insensitively via casefold().
   A single variable 'counter' is declared and then accessed in three
   different case forms in the same equation block, so all refer to the
   same variable and the last assignment wins each scan cycle.
   'Limit' is declared with an initializer and never written, then read as
   'LIMIT'. Under case-insensitive identity the read reaches the declared
   variable and the analyzer reports it as read-only but not const. A
   case-sensitive lookup would leave it unused and change the finding.
   Expected: strict syntax-check passes. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   counter: integer  := 0;
   Limit: integer  := 5;
   Output: integer  := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      counter = counter + 1;
      Counter = Counter + 10;
      COUNTER = COUNTER + 100;
      Output = LIMIT + counter;

ENDDEF (*BasePicture*);

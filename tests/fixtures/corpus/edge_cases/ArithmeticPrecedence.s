"Syntax version 2.23, date: 2026-04-23-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-04-23-12:00:00.000, name: ArithmeticPrecedence"
(* Covers arithmetic operator precedence and parenthesized sub-expressions.
   Verifies the parser correctly models:
   - Multiplication before addition (A + B * C means A + (B * C))
   - Parentheses override default precedence ((A + B) * C)
   - Unary minus on a variable (-A)
   - Unary minus on the right operand (A * -B)
   - Division and combined expressions
   The final condition only holds when multiplication binds tighter than
   addition: A + B * C is 2 + 12 = 14, while a left-to-right flattening would
   give (2 + 3) * 4 = 20. The analyzer therefore has to report the guard as
   always true; a flattening parser would report it always false instead.
   Expected: strict syntax-check passes. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

MODULEPARAMETERS
   Gain: real  := 1.0;

LOCALVARIABLES
   A: real  := 2.0;
   B: real  := 3.0;
   C: real  := 4.0;
   R1: real  := 0.0;
   R2: real  := 0.0;
   R3: real  := 0.0;
   R4: real  := 0.0;
   R5: real  := 0.0;
   R6: real  := 0.0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      R1 = A + B * C;
      R2 = (A + B) * C;
      R3 = -A + B;
      R4 = A * -B;
      R5 = A / B + C * -A;
      R6 = A + B * -C + A / (B + C);
      IF A + B * C == 14.0 THEN
         R6 = R6 + Gain;
      ENDIF;

ENDDEF (*BasePicture*);

"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: NestedRecordLeafControl"
(* Control for NestedRecordLeaf: both nested leaves are used. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

TYPEDEFINITIONS
   LeafType = RECORD DateCode_ 1
      LeafA: boolean  := False;
      LeafB: boolean  := False;
   ENDDEF
    (*LeafType*);

   OuterType = RECORD DateCode_ 1
      Inner: LeafType ;
   ENDDEF
    (*OuterType*);

LOCALVARIABLES
   Outer: OuterType ;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   EQUATIONBLOCK Main COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
      Outer.Inner.LeafA = True;
      Outer.Inner.LeafB = Outer.Inner.LeafA;

ENDDEF (*BasePicture*);

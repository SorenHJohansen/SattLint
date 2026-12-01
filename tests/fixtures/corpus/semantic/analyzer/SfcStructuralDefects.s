"Syntax version 2.23, date: 2026-06-25-12:00:00.000 N"
"Original file date: ---"
"Program date: 2026-06-25-12:00:00.000, name: SfcStructuralDefects"
(* One sequence per SFC structural defect: dead branch after a fork, a fork
   back into the transition's own step, and a multi-target fork that leaves
   its sequence. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
   SEQUENCE Dead COORD 0.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP InitDead
      SEQTRANSITION TrGoDead WAIT_FOR True
      SEQSTEP ForkPoint
      SEQTRANSITION TrFork WAIT_FOR True
         SEQFORK Later
      SEQSTEP DeadStep
      SEQTRANSITION TrDead WAIT_FOR True
      SEQSTEP Later
      SEQTRANSITION TrAfterLater WAIT_FOR True
   ENDSEQUENCE
   SEQUENCE Loop COORD 1.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP InitLoop
      SEQTRANSITION TrStartLoop WAIT_FOR True
      SEQSTEP Spin
      SEQTRANSITION TrSpin WAIT_FOR True
         SEQFORK Spin
   ENDSEQUENCE
   SEQUENCE First COORD 2.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP InitFirst
      SEQTRANSITION TrLeave WAIT_FOR True
         SEQFORK TargetOne, TargetTwo
   ENDSEQUENCE
   SEQUENCE Second COORD 3.0, 0.0 OBJSIZE 1.0, 1.0
      SEQINITSTEP InitSecond
      SEQTRANSITION TrOne WAIT_FOR True
      SEQSTEP TargetOne
      SEQTRANSITION TrTwo WAIT_FOR True
      SEQSTEP TargetTwo
      SEQTRANSITION TrDone WAIT_FOR True
   ENDSEQUENCE

ENDDEF (*BasePicture*);

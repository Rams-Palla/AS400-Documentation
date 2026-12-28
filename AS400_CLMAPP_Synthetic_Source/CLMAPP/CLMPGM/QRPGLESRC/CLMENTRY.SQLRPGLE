**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-f CLMREQD workstn;
/copy QRPGLESRC,PROCPR
dcl-s actorId char(8); dcl-s rc char(16); dcl-s userName char(10);
dcl-ds jobInfo psds;
  jobUser char(10) pos(254);
end-ds;
actorId=%subst(jobUser:1:8);
dou *in03;
 exfmt REQREC;
 if *in03; leave; endif;
 if SRID=*blanks or SCID=*blanks; SMSG='Request and claim required'; iter; endif;
 exec sql insert into CREQ values (:SRID,:SACT,:SCID,:SPID,:actorId,:SDATE,
  :SVER,:SAMT,:SPAY,:SAP,:STXT);
 if sqlcode<>0; SMSG='Queue insert failed'; exec sql rollback; iter; endif;
 exec sql commit;
 if sqlcode<>0; SMSG='Queue commit failed'; exec sql rollback; iter; endif;
 Process(SRID:rc);
 SMSG=rc;
enddo;
*inlr=*on;
return;

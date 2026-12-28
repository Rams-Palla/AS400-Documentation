**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-f CLMINQD workstn;
dou *in03;
 exfmt INQREC;
 if *in03; leave; endif;
 clear QPOL; clear QSTAT; clear QCCY; clear QVER;
 clear QNET; clear QRES; clear QPAID; clear QREC;
 exec sql select C.POLICYID,C.CLMSTAT,C.CURRENCY,C.VERSION,
  F.NETAMT,F.RESAMT,F.PAIDAMT,F.RECAMT into :QPOL,:QSTAT,:QCCY,:QVER,
  :QNET,:QRES,:QPAID,:QREC from CCLAIM C join CFEAT F on C.CLAIMID=F.CLAIMID
  where C.CLAIMID=:QCID and F.COVCODE='COL';
 if sqlcode=0; QMSG='Claim found'; else; QMSG='Claim not found or SQL error'; endif;
 exec sql rollback;
enddo;
*inlr=*on;
return;

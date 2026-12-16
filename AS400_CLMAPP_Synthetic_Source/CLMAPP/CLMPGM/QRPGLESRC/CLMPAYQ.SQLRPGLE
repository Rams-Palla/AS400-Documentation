**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-pi *n;
  rid char(12) const;
  rc char(16);
end-pi;
dcl-s cid char(12);
dcl-s amt packed(13:2);
dcl-s pay char(12);
dcl-s reserve packed(13:2); dcl-s paid packed(13:2); dcl-s net packed(13:2);
dcl-s pend packed(13:2); dcl-s n int(10); dcl-s blocked char(1);
rc='OK';
exec sql select CLAIMID, AMOUNT, PAYID into :cid, :amt, :pay from CREQ where REQID=:rid;
if sqlcode<>0; rc='SQLERROR'; return; endif;
if amt<=0 or pay=*blanks; rc='BADAMOUNT'; return; endif;
exec sql select count(*) into :n from CPAY where PAYID=:pay;
if sqlcode<>0; rc='SQLERROR'; return; endif;
if n>0; rc='PAYEXISTS'; return; endif;
exec sql select P.BLOCKED into :blocked from CCLAIM C join CPOL O
on C.POLICYID=O.POLICYID join CPART P on P.PARTYID=O.PARTYID where C.CLAIMID=:cid;
if sqlcode<>0; rc='NOPARTY'; return; endif;
if blocked='Y'; rc='BLOCKED'; return; endif;
exec sql select RESAMT,PAIDAMT,NETAMT into :reserve,:paid,:net
from CFEAT where CLAIMID=:cid and COVCODE='COL';
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql select coalesce(sum(AMOUNT),0) into :pend from CPAY where CLAIMID=:cid and PAYSTAT='P';
if sqlcode<>0; rc='SQLERROR'; return; endif;
if amt+pend+paid>reserve; rc='NORESERVE'; return; endif;
if amt+pend+paid>net; rc='ASSESSCAP'; return; endif;
exec sql insert into CPAY values (:pay,:cid,:amt,'P','00000000');
if sqlcode<>0; rc='SQLERROR'; endif;

return;

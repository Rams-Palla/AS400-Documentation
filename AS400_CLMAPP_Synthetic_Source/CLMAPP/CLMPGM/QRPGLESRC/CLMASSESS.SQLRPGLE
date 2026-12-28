**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-pi *n;
  rid char(12) const;
  rc char(16);
end-pi;
dcl-s cid char(12);
dcl-s amt packed(13:2);
dcl-s lim packed(13:2); dcl-s ded packed(13:2); dcl-s net packed(13:2);
dcl-s paid packed(13:2); dcl-s pending packed(13:2);
dcl-pr Calc extpgm('CLMNET');
 gross packed(13:2) const; deductible packed(13:2) const;
 limit packed(13:2) const; payable packed(13:2); result char(16);
end-pr;
rc='OK';
exec sql select CLAIMID, AMOUNT into :cid, :amt from CREQ where REQID=:rid;
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql select V.LIMAMT,V.DEDAMT into :lim,:ded from CCLAIM C
join CCOV V on V.POLICYID=C.POLICYID where C.CLAIMID=:cid and V.COVCODE='COL';
if sqlcode<>0; rc='NOCOVER'; return; endif;
Calc(amt:ded:lim:net:rc);
if rc<>'OK'; return; endif;
exec sql select PAIDAMT into :paid from CFEAT where CLAIMID=:cid and COVCODE='COL';
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql select coalesce(sum(AMOUNT),0) into :pending from CPAY where CLAIMID=:cid and PAYSTAT='P';
if sqlcode<>0; rc='SQLERROR'; return; endif;
if net<paid+pending; rc='ASSESSFLOOR'; return; endif;
exec sql update CFEAT set GROSSAMT=:amt,NETAMT=:net
where CLAIMID=:cid and COVCODE='COL';
if sqlcode<>0; rc='SQLERROR'; endif;

return;

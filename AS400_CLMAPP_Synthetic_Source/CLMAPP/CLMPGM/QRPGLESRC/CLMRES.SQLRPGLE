**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-pi *n;
  rid char(12) const;
  rc char(16);
end-pi;
dcl-s cid char(12);
dcl-s amt packed(13:2);
dcl-s dt char(8);
dcl-s reserve packed(13:2); dcl-s paid packed(13:2);
dcl-s pend packed(13:2); dcl-s lim packed(13:2); dcl-s ccy char(3);
rc='OK';
exec sql select CLAIMID, AMOUNT, EVENTDATE into :cid, :amt, :dt from CREQ where REQID=:rid;
if sqlcode<>0; rc='SQLERROR'; return; endif;
if amt=0; rc='BADAMOUNT'; return; endif;
exec sql select F.RESAMT,F.PAIDAMT,V.LIMAMT,C.CURRENCY
into :reserve,:paid,:lim,:ccy from CFEAT F join CCLAIM C on C.CLAIMID=F.CLAIMID
join CCOV V on V.POLICYID=C.POLICYID and V.COVCODE=F.COVCODE
where F.CLAIMID=:cid and F.COVCODE='COL';
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql select coalesce(sum(AMOUNT),0) into :pend from CPAY
where CLAIMID=:cid and PAYSTAT='P';
if sqlcode<>0; rc='SQLERROR'; return; endif;
reserve+=amt;
if reserve<paid+pend; rc='RESFLOOR'; return; endif;
if reserve>lim; rc='COVLIMIT'; return; endif;
exec sql update CFEAT set RESAMT=:reserve where CLAIMID=:cid and COVCODE='COL';
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql insert into CLEDGER values (:rid,:cid,'RA',:amt,:ccy,'',:dt);
if sqlcode<>0; rc='SQLERROR'; endif;

return;

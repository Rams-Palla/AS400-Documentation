**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-pi *n;
  rid char(12) const;
  rc char(16);
end-pi;
dcl-s cid char(12);
dcl-s amt packed(13:2);
dcl-s dt char(8);
dcl-s paid packed(13:2); dcl-s recovered packed(13:2); dcl-s ccy char(3);
rc='OK';
exec sql select CLAIMID, AMOUNT, EVENTDATE into :cid, :amt, :dt from CREQ where REQID=:rid;
if sqlcode<>0; rc='SQLERROR'; return; endif;
if amt<=0; rc='BADAMOUNT'; return; endif;
exec sql select F.PAIDAMT,F.RECAMT,C.CURRENCY into :paid,:recovered,:ccy
from CFEAT F join CCLAIM C on C.CLAIMID=F.CLAIMID where F.CLAIMID=:cid and F.COVCODE='COL';
if sqlcode<>0; rc='SQLERROR'; return; endif;
if recovered+amt>paid; rc='RECOVCAP'; return; endif;
exec sql update CFEAT set RECAMT=RECAMT+:amt where CLAIMID=:cid and COVCODE='COL';
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql insert into CLEDGER values (:rid,:cid,'RC',:amt,:ccy,'',:dt);
if sqlcode<>0; rc='SQLERROR'; endif;

return;

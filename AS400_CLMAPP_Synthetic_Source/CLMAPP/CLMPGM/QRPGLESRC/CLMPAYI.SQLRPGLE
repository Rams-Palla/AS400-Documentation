**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-pi *n;
  rid char(12) const;
  rc char(16);
end-pi;
dcl-s cid char(12);
dcl-s pay char(12);
dcl-s dt char(8);
dcl-s amt packed(13:2); dcl-s owner char(12); dcl-s ps char(1);
dcl-s reserve packed(13:2); dcl-s paid packed(13:2); dcl-s net packed(13:2);
dcl-s ccy char(3); dcl-s cents packed(11:0); dcl-s raw char(64);
rc='OK';
exec sql select CLAIMID, PAYID, EVENTDATE into :cid, :pay, :dt from CREQ where REQID=:rid;
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql select CLAIMID,AMOUNT,PAYSTAT into :owner,:amt,:ps from CPAY where PAYID=:pay;
if sqlcode=100; rc='NOPAY'; return; endif;
if sqlcode<>0; rc='SQLERROR'; return; endif;
if owner<>cid or ps<>'P'; rc='PAYSTATE'; return; endif;
exec sql select F.RESAMT,F.PAIDAMT,F.NETAMT,C.CURRENCY into :reserve,:paid,:net,:ccy
from CFEAT F join CCLAIM C on F.CLAIMID=C.CLAIMID where F.CLAIMID=:cid and F.COVCODE='COL';
if sqlcode<>0; rc='SQLERROR'; return; endif;
if paid+amt>reserve; rc='NORESERVE'; return; endif;
if paid+amt>net; rc='ASSESSCAP'; return; endif;
if amt>999999999.99; rc='IFLIMIT'; return; endif;
exec sql update CPAY set PAYSTAT='I',ISSUE_DATE=:dt where PAYID=:pay;
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql update CFEAT set PAIDAMT=PAIDAMT+:amt where CLAIMID=:cid and COVCODE='COL';
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql insert into CLEDGER values (:rid,:cid,'PI',:amt,:ccy,:pay,:dt);
if sqlcode<>0; rc='SQLERROR'; return; endif;
cents=amt*100; raw=cid+pay+%editc(cents:'X')+ccy+dt+'I';
exec sql insert into COUTBOUND values (:pay,:raw);
if sqlcode<>0; rc='SQLERROR'; endif;

return;

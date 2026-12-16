**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-pi *n;
  rid char(12) const;
  rc char(16);
end-pi;
dcl-s cid char(12);
dcl-s pay char(12);
dcl-s owner char(12); dcl-s ps char(1);rc='OK';
exec sql select CLAIMID, PAYID into :cid, :pay from CREQ where REQID=:rid;
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql select CLAIMID,PAYSTAT into :owner,:ps from CPAY where PAYID=:pay;
if sqlcode=100; rc='NOPAY'; return; endif;
if sqlcode<>0; rc='SQLERROR'; return; endif;
if owner<>cid or ps<>'P'; rc='PAYSTATE'; return; endif;
exec sql update CPAY set PAYSTAT='V' where PAYID=:pay;
if sqlcode<>0; rc='SQLERROR'; endif;

return;

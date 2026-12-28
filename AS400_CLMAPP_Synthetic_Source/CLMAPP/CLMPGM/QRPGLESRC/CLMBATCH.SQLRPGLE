**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
/copy QRPGLESRC,PROCPR
dcl-pi *n; end-pi;
dcl-s rid char(12); dcl-s rc char(16);
dcl-s runid packed(9:0); dcl-s dt char(8);
dcl-s done packed(7:0) inz(0); dcl-s rejected packed(7:0) inz(0);
dt=%char(%date():*iso0);
exec sql select coalesce(max(RUNID),0)+1 into :runid from CRUN;
if sqlcode<>0; return; endif;
dou *inlr;
 exec sql select Q.REQID into :rid from CREQ Q where not exists
  (select 1 from CRECEIPT R where R.REQID=Q.REQID)
  order by Q.REQID fetch first 1 row only;
 if sqlcode=100; leave; endif;
 if sqlcode<>0; exec sql rollback; return; endif;
 Process(rid:rc);
 if rc='SQLERROR' or rc='NOREQUEST'; exec sql rollback; return; endif;
 done+=1;
 if rc<>'OK'; rejected+=1; endif;
enddo;
exec sql insert into CRUN values (:runid,:dt,:done,:rejected);
if sqlcode=0; exec sql commit; else; exec sql rollback; endif;
*inlr=*on;
return;

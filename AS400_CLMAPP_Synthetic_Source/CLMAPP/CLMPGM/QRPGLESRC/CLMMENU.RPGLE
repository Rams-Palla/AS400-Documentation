**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-f CLMMNUD workstn;
dcl-pr EnterReq extpgm('CLMENTRY'); end-pr;
dcl-pr Inquiry extpgm('CLMINQ'); end-pr;
dou *in03;
 exfmt MENUREC;
 if *in03; leave; endif;
 select;
  when OPT='1'; EnterReq(); MMSG='Returned from request screen';
  when OPT='2'; Inquiry(); MMSG='Returned from inquiry';
  other; MMSG='Enter 1 or 2';
 endsl;
 clear OPT;
enddo;
*inlr=*on;
return;

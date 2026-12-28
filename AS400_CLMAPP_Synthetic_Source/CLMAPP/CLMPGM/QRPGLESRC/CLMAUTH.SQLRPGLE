**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-pi *n;
  rid char(12) const;
  rc char(16);
end-pi;
dcl-s act char(2);
dcl-s who char(8);
dcl-s ap char(8);
dcl-s amt packed(13:2);
dcl-s activeFlag char(1); dcl-s fin char(1); dcl-s lim packed(13:2);
rc='OK';
exec sql select ACTION, ACTOR, APPROVER, AMOUNT into :act, :who, :ap, :amt from CREQ where REQID=:rid;
if sqlcode<>0; rc='SQLERROR'; return; endif;
exec sql select ACTIVE,FINFLAG,AUTHLIM into :activeFlag,:fin,:lim from CUSER where ACTOR=:who;
if sqlcode=100; rc='NOUSER'; return; endif;
if sqlcode<>0; rc='SQLERROR'; return; endif;
if activeFlag<>'Y'; rc='INACTIVE'; return; endif;
if act='RA' or act='PQ' or act='PI' or act='PV' or act='RC';
 if fin<>'Y'; rc='FINAUTH'; return; endif;
 if (act='RA' or act='PQ') and %abs(amt)>lim;
  if ap=who or ap=*blanks; rc='APPROVAL'; return; endif;
  exec sql select ACTIVE,FINFLAG,AUTHLIM into :activeFlag,:fin,:lim from CUSER where ACTOR=:ap;
  if sqlcode<>0; rc='APPROVAL'; return; endif;
  if activeFlag<>'Y' or fin<>'Y' or %abs(amt)>lim; rc='APPROVAL'; endif;
 endif;
endif;

return;

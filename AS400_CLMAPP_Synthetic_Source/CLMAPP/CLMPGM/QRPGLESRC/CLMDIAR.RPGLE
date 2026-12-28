**free
ctl-opt dftactgrp(*no) actgrp(*caller) option(*srcstmt);
dcl-f CDIARYDUE keyed usage(*input);
dcl-f CLMDIARP printer usage(*output);
write HEAD;
setll ('O') CDIARYDUE;
reade ('O') CDIARYDUE;
dow not %eof(CDIARYDUE);
 DCLAIM=CLAIMID; DDATE=DUEDATE; DNOTE=NOTE;
 write DETAIL;
 reade ('O') CDIARYDUE;
enddo;
*inlr=*on;
return;

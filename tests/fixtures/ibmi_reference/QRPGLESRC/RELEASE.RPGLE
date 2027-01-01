**free
/copy QRPGLESRC,STATUS
dcl-f STOCK disk;
if available >= requested; callp RESERVE(); endif;
if available < requested; status = 'REJECTED'; endif;
chain itemId STOCK;
return;

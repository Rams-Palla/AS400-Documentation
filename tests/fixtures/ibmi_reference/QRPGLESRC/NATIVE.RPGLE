**free
dcl-f STOCK disk;
dcl-f REPORTP printer usage(*output);
chain(e) (itemId : region) STOCK;
setll itemId STOCK;
reade(e) itemId STOCK;
write STOCKR;
write STOCKR;
update STOCKR;
delete STOCKR;
write PRINTROW;
exec sql update ORDERLOG set QUANTITY = QUANTITY + 1 where ITEMID = :itemId;
return;

#!/QOpenSys/usr/bin/sh
# Run from CLMAPP root in PASE. CLMSYN must be a new, dedicated library.
set -eu
system "CRTLIB LIB(CLMSYN) TEXT('Synthetic claims sandbox')"
for sf in QDDSSRC QRPGLESRC QCBLLESRC QCLSRC; do
  system "CRTSRCPF FILE(CLMSYN/$sf) RCDLEN(240) CCSID(37)"
done
# Manifest paths have no whitespace or commas. Convert UTF-8 source to EBCDIC members.
tail -n +2 operations/source_members.csv | tr -d '\r' | while IFS=, read -r path sf member typ; do
  system "ADDPFM FILE(CLMSYN/$sf) MBR($member) SRCTYPE($typ)"
  system "CPYFRMSTMF FROMSTMF('$PWD/$path') TOMBR('/QSYS.LIB/CLMSYN.LIB/$sf.FILE/$member.MBR') MBROPT(*REPLACE) STMFCCSID(1208)"
done
system 'CRTBNDCL PGM(CLMSYN/CLMBUILD) SRCFILE(CLMSYN/QCLSRC) DFTACTGRP(*NO) ACTGRP(CLMAPP)'
system 'CALL PGM(CLMSYN/CLMBUILD)'

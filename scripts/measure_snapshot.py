"""Run in a fresh process using python -m scripts.measure_snapshot SIZE_MIB."""
import base64
import json
import os
import sys
import time
from tempfile import TemporaryDirectory
from pathlib import Path

import psutil

from app.intake import snapshot
from app.discovery import unpack
from app.store import digest


def measure(mib):
    process = psutil.Process()
    started = time.monotonic()
    with TemporaryDirectory() as folder:
        root = Path(folder)
        src = root / "members"
        src.mkdir()
        for n in range(mib):
            with (src / f"PROGRAM{n}.RPGLE").open("wb") as stream:
                stream.write(b"**free\n")
                for _ in range(16):
                    stream.write(b"// " + base64.b64encode(os.urandom(49149)) + b"\n")
                stream.write(b"return;\n")
        size = sum(f.stat().st_size for f in src.iterdir())
        before = time.monotonic()
        _, archive, _ = snapshot(src, workspace=root)
        assert len(unpack(archive, validate_only=True)) == mib
        stats = {"members": mib, "expanded": size, "archive": archive.stat().st_size,
                 "peak_data_bytes": size + archive.stat().st_size, "sha256": digest(archive),
                 "snapshot_and_validation_seconds": time.monotonic()-before,
                 "peak_working_set": process.memory_info().peak_wset}
    stats.update(cleaned=not root.exists(), seconds=time.monotonic()-started)
    print(json.dumps(stats))


if __name__ == "__main__":
    measure(int(sys.argv[1]))

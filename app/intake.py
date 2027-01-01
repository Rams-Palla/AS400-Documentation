"""Create an immutable source snapshot from a ZIP or a staged read-only directory."""
import tempfile
import shutil
import io
from .config import MAX_FILES, MAX_MEMBER, MIN_FREE
import os
import stat
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .config import MAX_ARCHIVE, MAX_EXPANDED
from .discovery import unpack


class _BoundedSnapshotWriter:
    """Seekable ZIP output that reserves capacity for each increase in file length."""
    def __init__(self, path, workspace):
        self.path = path
        self.workspace = workspace
        self.stream = path.open("xb", buffering=0)
        self.length = 0
        self.failure = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if exc_value is None:
            self.close()
        else:
            try:
                self.close()
            except BaseException:
                pass
        return False

    def write(self, data):
        if self.failure is not None:
            raise ValueError("Snapshot writer is unusable after an earlier write failure.") from self.failure
        end = self.stream.tell() + len(data)
        growth = max(0, end - self.length)
        try:
            if end > MAX_ARCHIVE:
                raise ValueError("Snapshot exceeds archive limit. Reduce the source size or raise SOURCE_MAX_ARCHIVE_BYTES.")
            if growth and shutil.disk_usage(self.workspace).free - growth < MIN_FREE:
                raise ValueError("Insufficient disk space while creating snapshot. Free space or lower SOURCE_MIN_FREE_BYTES.")
            written = self.stream.write(data)
            if written != len(data):
                raise OSError("Short write while creating snapshot.")
            self.length = max(self.length, self.stream.tell())
            return written
        except BaseException as exc:
            if self.failure is None:
                self.failure = exc
            raise

    def tell(self):
        return self.stream.tell()

    def seek(self, offset, whence=io.SEEK_SET):
        return self.stream.seek(offset, whence)

    def flush(self):
        try:
            self.stream.flush()
        except BaseException as exc:
            if self.failure is None:
                self.failure = exc
            raise

    def close(self):
        try:
            self.stream.close()
        except BaseException as exc:
            if self.failure is None:
                self.failure = exc
            raise

    def seekable(self):
        return True

    def writable(self):
        return True

    def readable(self):
        return False


def regular(info):
    return not (stat.S_ISLNK(info.st_mode) or
                getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def staged_files(root):
    def failed(exc):
        raise ValueError("Could not read the mapped source folder.") from exc

    count = total = 0
    for directory, subdirs, filenames in os.walk(root, followlinks=False, onerror=failed):
        subdirs.sort()
        for name in subdirs:
            if not regular((Path(directory) / name).lstat()):
                raise ValueError("Mapped sources cannot contain symbolic links or reparse points.")
        for name in sorted(filenames):
            path = Path(directory) / name
            before = path.lstat()
            if not regular(before) or not stat.S_ISREG(before.st_mode):
                raise ValueError("Mapped sources must contain only regular files and directories.")
            count += 1
            total += before.st_size
            if before.st_size > MAX_MEMBER or count > MAX_FILES or total > MAX_EXPANDED:
                raise ValueError("Mapped source exceeds the file or expanded-size limit.")
            yield path.relative_to(root).as_posix(), path, before


def staged_directories(root):
    """Record explicit and empty directories so the repository manifest can account for them."""
    root = Path(root)
    for directory, subdirs, _ in os.walk(root, followlinks=False):
        subdirs.sort()
        for name in subdirs:
            path = Path(directory) / name
            if not regular(path.lstat()) or not stat.S_ISDIR(path.lstat().st_mode):
                raise ValueError("Mapped sources cannot contain symbolic links or reparse points.")
            yield path.relative_to(root).as_posix()


def snapshot(source, *, workspace=None):
    source = Path(source).expanduser().absolute()
    info = source.lstat()
    if not regular(info):
        raise ValueError("Select the actual mapped folder or ZIP path.")
    if workspace is None:
        with tempfile.TemporaryDirectory() as folder:
            name, path, origin = snapshot(source, workspace=folder)
            return name, path.read_bytes(), origin
    data = Path(workspace) / "snapshot.zip"
    if shutil.disk_usage(workspace).free < MIN_FREE:
        raise ValueError("Insufficient snapshot disk space.")
    if stat.S_ISDIR(info.st_mode):
        origin = "mapped folder"
        created = False
        writer = None
        try:
            writer = _BoundedSnapshotWriter(data, workspace)
            created = True
            with writer:
                archive = ZipFile(writer, "w", compression=ZIP_DEFLATED)
                with archive:
                    try:
                        for relative, path, before in staged_files(source):
                            entry = ZipInfo(relative)
                            entry.compress_type = ZIP_DEFLATED
                            entry.file_size = before.st_size
                            try:
                                with path.open("rb") as stream, archive.open(entry, "w") as output:
                                    if not os.path.samestat(before, os.fstat(stream.fileno())):
                                        raise ValueError("Mapped source changed before opening.")
                                    remaining = before.st_size
                                    while remaining:
                                        chunk = stream.read(min(262144, remaining))
                                        if not chunk:
                                            raise ValueError("Mapped source truncated during snapshot.")
                                        output.write(chunk)
                                        remaining -= len(chunk)
                                    if stream.read(1) or os.fstat(stream.fileno()).st_mtime_ns != before.st_mtime_ns:
                                        raise ValueError("Mapped source changed during snapshot.")
                            except BaseException as exc:
                                if writer.failure is None:
                                    writer.failure = exc
                                raise
                        for index, relative in enumerate(staged_directories(source), 1):
                            if index > MAX_FILES:
                                raise ValueError("Too many source directories.")
                            archive.writestr(ZipInfo(relative + "/"), b"")
                    except BaseException as exc:
                        if writer.failure is None:
                            writer.failure = exc
                        raise
        except BaseException as exc:
            if created:
                try:
                    data.unlink(missing_ok=True)
                except OSError:
                    pass
            raise (writer.failure if writer is not None and writer.failure is not None else exc)
    elif stat.S_ISREG(info.st_mode) and source.suffix.lower() == ".zip":
        if info.st_size > MAX_ARCHIVE:
            raise ValueError("ZIP exceeds archive limit.")
        created = False
        try:
            if shutil.disk_usage(workspace).free < MIN_FREE + info.st_size:
                raise ValueError("Insufficient disk space while copying source ZIP.")
            with source.open("rb") as stream, data.open("xb") as output:
                created = True
                if not os.path.samestat(info, os.fstat(stream.fileno())):
                    raise ValueError("Source ZIP changed before opening.")
                copied = 0
                while True:
                    chunk = stream.read(262144)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > MAX_ARCHIVE or copied > info.st_size:
                        raise ValueError("Source ZIP grew beyond its archive limit during snapshot.")
                    if shutil.disk_usage(workspace).free < MIN_FREE + len(chunk):
                        raise ValueError("Insufficient disk space while copying source ZIP.")
                    output.write(chunk)
                after = os.fstat(stream.fileno())
                if copied != info.st_size or after.st_size != info.st_size or after.st_mtime_ns != info.st_mtime_ns:
                    raise ValueError("Source ZIP changed during snapshot.")
        except BaseException:
            if created:
                data.unlink(missing_ok=True)
            raise
        origin = "zip"
    else:
        raise ValueError("Select a source folder or a .zip file.")
    unpack(data, validate_only=True)
    return source.name, data, origin

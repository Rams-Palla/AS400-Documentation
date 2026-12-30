"""Create an immutable source snapshot from a ZIP or a staged read-only directory."""
import tempfile
import shutil
from .config import MAX_FILES, MIN_FREE
import os
import stat
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .config import MAX_ARCHIVE, MAX_EXPANDED
from .discovery import unpack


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
            if count > MAX_FILES or total > MAX_EXPANDED:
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
        with ZipFile(data, "x", compression=ZIP_DEFLATED) as archive:
            for relative, path, before in staged_files(source):
                entry = ZipInfo(relative)
                entry.compress_type = ZIP_DEFLATED
                entry.file_size = before.st_size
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
                        if archive.fp.tell() > MAX_ARCHIVE:
                            raise ValueError("Snapshot exceeds archive limit.")
                    if stream.read(1) or os.fstat(stream.fileno()).st_mtime_ns != before.st_mtime_ns:
                        raise ValueError("Mapped source changed during snapshot.")
            for index, relative in enumerate(staged_directories(source), 1):
                if index > MAX_FILES:
                    raise ValueError("Too many source directories.")
                archive.writestr(ZipInfo(relative + "/"), b"")
    elif stat.S_ISREG(info.st_mode) and source.suffix.lower() == ".zip":
        if info.st_size > MAX_ARCHIVE:
            raise ValueError("ZIP exceeds archive limit.")
        with source.open("rb") as stream, data.open("xb") as output:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError("Source ZIP changed before opening.")
            shutil.copyfileobj(stream, output, 262144)
            if stream.tell() != info.st_size or os.fstat(stream.fileno()).st_mtime_ns != info.st_mtime_ns:
                raise ValueError("Source ZIP changed during snapshot.")
        origin = "zip"
    else:
        raise ValueError("Select a source folder or a .zip file.")
    unpack(data, validate_only=True)
    return source.name, data, origin

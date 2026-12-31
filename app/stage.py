"""Stream a remote source directory over OpenSSH and validate it locally."""
import logging
import json
import os
from threading import Timer
from tempfile import TemporaryFile
import time
import re
import shlex
import shutil
import subprocess
import tarfile
from pathlib import PurePosixPath
from sys import platform
from tempfile import TemporaryDirectory  # Kept for the existing SSH handoff test hook.

from .config import MAX_FILES, MAX_EXPANDED, SSH_TIMEOUT, EXTRACT_TIMEOUT, MIN_FREE
from .intake import staged_files
from .staging_lifecycle import SSH_REGISTRY, staging


def remote_tar_command(remote):
    """Apply optional exclusions at the source root before bytes enter SSH."""
    raw = os.getenv("SOURCE_SSH_EXCLUDE_ROOT", "[]")
    try:
        patterns = json.loads(raw)
    except ValueError as exc:
        raise ValueError("SOURCE_SSH_EXCLUDE_ROOT must be a JSON list of top-level name patterns.") from exc
    if not isinstance(patterns, list) or any(
        not isinstance(pattern, str) or not pattern or "/" in pattern or "\\" in pattern
        or any(ord(char) < 32 for char in pattern)
        for pattern in patterns
    ):
        raise ValueError("SOURCE_SSH_EXCLUDE_ROOT entries must be top-level name patterns.")
    quoted = shlex.quote(remote)
    options = "".join(" --exclude=" + shlex.quote("./" + pattern) for pattern in patterns)
    return (f"command -v tar >/dev/null || exit 127; "
            f"test -r {quoted} && test -x {quoted} || exit 126; exec tar -C {quoted}{options} -cf - .")


def stage(host, user, port, remote, destination, identity, known_hosts):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", user):
        raise ValueError("Supply a valid SSH hostname and username.")
    if not 1 <= port <= 65535 or not re.fullmatch(r"/(?:[A-Za-z0-9_.$@# -]+/)*[A-Za-z0-9_.$@# -]+", remote):
        raise ValueError("Supply an absolute approved directory and valid SSH port.")
    if set(remote.split("/")) & {".", ".."}:
        raise ValueError("The approved directory must be an explicit remote path.")
    identity, known_hosts = identity.resolve(strict=True), known_hosts.resolve(strict=True)
    if not identity.is_file() or not known_hosts.is_file() or not known_hosts.stat().st_size:
        raise ValueError("Provide an SSH identity file and an independently verified known_hosts file.")
    if destination.exists() or destination.is_symlink():
        raise ValueError("Choose a fresh staging directory.")
    tool = shutil.which("ssh")
    if not tool:
        raise ValueError("OpenSSH ssh is required on the operator machine.")
    destination = destination.absolute()
    parent = destination.parent.resolve(strict=True)
    registry = parent / SSH_REGISTRY
    if any(part.rstrip(" .").casefold() == SSH_REGISTRY for part in (*parent.parts, destination.name)):
        raise ValueError("Choose a staging destination outside the SSH staging registry.")

    def publish(source):
        # Windows rename already rejects an existing directory, even an empty one.
        if platform == "win32":
            source.rename(destination)
            return

        import ctypes
        import errno

        libc = ctypes.CDLL(None, use_errno=True)
        paths = os.fsencode(source), os.fsencode(destination)
        if platform == "linux" and hasattr(libc, "renameat2"):
            result = libc.renameat2(-100, paths[0], -100, paths[1], 1)  # AT_FDCWD, RENAME_NOREPLACE
        elif platform == "darwin" and hasattr(libc, "renamex_np"):
            result = libc.renamex_np(*paths, 4)  # RENAME_EXCL
        else:
            raise OSError(errno.ENOTSUP, "Exclusive directory rename unavailable")
        if result:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), str(destination))

    with staging(parent, registry_root=registry) as (workspace, _bind):
        shutil.copyfile(known_hosts, workspace / "pinned_hosts")
        (workspace / "ssh-config").touch()
        payload = workspace / "payload"
        payload.mkdir()
        remote_command = remote_tar_command(remote)
        args = [tool, "-F", "ssh-config", "-p", str(port), "-i", str(identity),
                "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes",
                "-o", "UserKnownHostsFile=pinned_hosts", "-o", "GlobalKnownHostsFile=none",
                "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=15", f"{user}@{host}"]
        logging.getLogger(__name__).info("SSH executable=%s host=%s user=%s port=%d remote=%s destination=%s",
                                         tool, host, user, port, remote, destination)
        if shutil.disk_usage(workspace).free < MIN_FREE:
            raise ValueError("Insufficient SSH staging disk space.")
        args.append(remote_command)
        _transfer(args, workspace, payload)
        if not any(staged_files(payload)):
            raise ValueError("Empty SSH source folder.")
        if destination.exists() or destination.is_symlink():
            raise ValueError("The destination already exists.")
        try:
            publish(payload)
        except PermissionError:
            # Windows may deny moving a directory out of a temporary staging root.
            with staging(parent, registry_root=registry) as (candidate, _bind):
                shutil.copytree(payload, candidate, dirs_exist_ok=True)
                publish(candidate)
    return destination


def _transfer(args, workspace, payload):
    """Stream the SSH channel into a private directory and wait for remote success."""
    with TemporaryFile(dir=workspace) as errors, subprocess.Popen(
            args, cwd=workspace, stdout=subprocess.PIPE, stderr=errors) as process:
        timer = Timer(SSH_TIMEOUT, process.kill)
        timer.start()
        try:
            try:
                _extract_source_tar(process.stdout, payload)
            except tarfile.TarError as exc:
                process.stdout.close()
                if process.wait() == 0:
                    raise ValueError("SSH returned an invalid TAR stream.") from exc
            finally:
                process.stdout.close()
            code = process.wait()
            if not timer.is_alive():
                raise ValueError("SSH transfer timed out.")
            if code:
                errors.seek(0)
                message = errors.read(8192).lower()
                reason = ("host key verification" if b"host key" in message else
                          "authentication or read permissions" if b"permission denied" in message or code == 126 else
                          "remote tar unavailable" if code == 127 else
                          "connection" if code == 255 else "remote tar or source path")
                raise ValueError(f"SSH failed during {reason} (exit {code}).")
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()


def _extract_source_tar(archive_path, destination):
    """Extract only regular files and directories from a streamed source tar."""
    root = destination.resolve()
    start = time.monotonic()
    count = total = 0
    options = {"fileobj": archive_path} if hasattr(archive_path, "read") else {"name": archive_path}
    with tarfile.open(mode="r|", **options) as archive:
        for index, member in enumerate(archive, 1):
            if index > MAX_FILES * 2 + 1 or time.monotonic() - start > EXTRACT_TIMEOUT:
                raise ValueError("SSH extraction exceeded entry or time limit.")
            raw_name = member.name
            path = PurePosixPath(raw_name)
            parts = path.parts
            if (path.is_absolute() or "\\" in raw_name or ":" in raw_name
                    or any(part == ".." for part in raw_name.split("/"))):
                raise ValueError("The remote source archive contains an unsafe path.")
            if not parts:
                continue
            target = destination.joinpath(*parts)
            resolved = target.resolve()
            if resolved != root and root not in resolved.parents:
                raise ValueError("The remote source archive contains an unsafe path.")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                count += 1
                total += member.size
                if count > MAX_FILES or total > MAX_EXPANDED:
                    raise ValueError("SSH source exceeds file or expanded-size limit.")
                if shutil.disk_usage(root).free < MIN_FREE + member.size:
                    raise ValueError("Insufficient SSH extraction disk space.")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise ValueError("The remote source archive contains an unreadable file.")
                with source, target.open("xb") as output:
                    while chunk := source.read(262144):
                        if time.monotonic() - start > EXTRACT_TIMEOUT:
                            raise ValueError("SSH extraction timed out.")
                        output.write(chunk)
            else:
                raise ValueError("The remote source archive contains a link or special file.")


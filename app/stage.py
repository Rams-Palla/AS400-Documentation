"""Stream a remote source directory over OpenSSH and validate it locally."""
import logging
from threading import Timer
from tempfile import TemporaryFile
import time
import re
import shlex
import shutil
import subprocess
import tarfile
from pathlib import Path
from pathlib import PurePosixPath
from tempfile import TemporaryDirectory

from .config import MAX_FILES, MAX_EXPANDED, SSH_TIMEOUT, EXTRACT_TIMEOUT, MIN_FREE
from .intake import staged_files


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
    with TemporaryDirectory(dir=destination.parent, prefix=".as400-stage-") as folder:
        workspace = Path(folder)
        shutil.copyfile(known_hosts, workspace / "pinned_hosts")
        (workspace / "ssh-config").touch()
        payload = workspace / "payload"
        payload.mkdir()
        quoted = shlex.quote(remote)
        remote_command = (f"command -v tar >/dev/null || exit 127; "
                          f"test -r {quoted} && test -x {quoted} || exit 126; exec tar -C {quoted} -cf - .")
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
            payload.rename(destination)
        except PermissionError:
            # Windows may deny moving a directory out of a temporary staging root.
            shutil.copytree(payload, destination)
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


"""Stream a remote source directory over OpenSSH and validate it locally."""
import re
import shlex
import shutil
import subprocess
import tarfile
from pathlib import Path
from pathlib import PurePosixPath
from tempfile import TemporaryDirectory

from .intake import snapshot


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
        archive_path = workspace / "source.tar"
        payload = workspace / "payload"
        payload.mkdir()
        remote_command = f"tar -C {shlex.quote(remote)} -cf - ."
        args = [tool, "-F", "ssh-config", "-p", str(port), "-i", str(identity),
                "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes", "-o", "BatchMode=yes",
                "-o", "UserKnownHostsFile=pinned_hosts", "-o", "GlobalKnownHostsFile=none",
                "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=15", f"{user}@{host}"]
        args.append(remote_command)
        with archive_path.open("wb") as stream:
            subprocess.run(args, cwd=workspace, stdout=stream, timeout=240, check=True)
        _extract_source_tar(archive_path, payload)
        snapshot(payload)
        if destination.exists() or destination.is_symlink():
            raise ValueError("The destination already exists.")
        try:
            payload.rename(destination)
        except PermissionError:
            # Windows may deny moving a directory out of a temporary staging root.
            shutil.copytree(payload, destination)
    return destination


def _extract_source_tar(archive_path, destination):
    """Extract only regular files and directories from a streamed source tar."""
    root = destination.resolve()
    with tarfile.open(archive_path, mode="r|*") as archive:
        for member in archive:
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
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise ValueError("The remote source archive contains an unreadable file.")
                with source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
            else:
                raise ValueError("The remote source archive contains a link or special file.")


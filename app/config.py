import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / "config/.env")
MODE = os.getenv("APP_MODE", "local")
if MODE not in {"local", "azure"}:
    raise RuntimeError("APP_MODE must be local or azure.")
AGENT_RUNTIME = os.getenv("AGENT_RUNTIME", "direct" if MODE == "azure" else "deterministic")
if AGENT_RUNTIME not in {"deterministic", "direct"} or MODE == "azure" and AGENT_RUNTIME != "direct":
    raise RuntimeError("AGENT_RUNTIME must be deterministic or direct. Azure mode requires direct.")
DATA = Path(os.getenv("APP_DATA", str(ROOT / ".runtime/headless"))).resolve()
def limit(name, default, minimum=1):
    value = os.getenv(name, str(default))
    if not value.isdecimal() or int(value) < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return int(value)


MAX_ARCHIVE = limit("SOURCE_MAX_ARCHIVE_BYTES", 25 * 1024 * 1024)
MAX_EXPANDED = limit("SOURCE_MAX_EXPANDED_BYTES", 100 * 1024 * 1024)
MAX_MEMBER = limit("SOURCE_MAX_MEMBER_BYTES", min(MAX_EXPANDED, 32 * 1024 * 1024))
MAX_FILES = limit("SOURCE_MAX_FILES", 4000)
SSH_TIMEOUT = limit("SOURCE_SSH_TIMEOUT", 240)
EXTRACT_TIMEOUT = limit("SOURCE_EXTRACT_TIMEOUT", 240)
MIN_FREE = limit("SOURCE_MIN_FREE_BYTES", 0, 0)
RETENTION = limit("SOURCE_RETENTION_SECONDS", 0, 0)
BATCH_BYTES = limit("SOURCE_BATCH_BYTES", 8000, 1024)


def required(*names):
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        raise RuntimeError("Missing configuration: " + ", ".join(missing))
    return [os.environ[name] for name in names]


def remote_source_settings():
    """Return pinned SSH settings; accept prior SFTP-prefixed names for compatibility."""
    names = ("HOST", "USER", "PORT", "REMOTE_PATH", "IDENTITY_FILE", "KNOWN_HOSTS")
    values = [os.getenv(f"SOURCE_SSH_{name}") or os.getenv(f"SOURCE_SFTP_{name}") for name in names]
    missing = [f"SOURCE_SSH_{name}" for name, value in zip(names, values) if not value]
    if missing:
        raise RuntimeError("Missing configuration: " + ", ".join(missing))
    host, user, port, remote, identity, known_hosts = values
    try:
        port = int(port)
    except ValueError as exc:
        raise RuntimeError("SOURCE_SSH_PORT must be an integer.") from exc
    return {"host": host, "user": user, "port": port, "remote": remote,
            "identity": Path(identity).expanduser(), "known_hosts": Path(known_hosts).expanduser()}

def credential():
    from azure.identity import AzureCliCredential, ManagedIdentityCredential
    if MODE == "azure":
        client_id, = required("AZURE_CLIENT_ID")
        return ManagedIdentityCredential(client_id=client_id)
    return AzureCliCredential(process_timeout=45)

def instrument():
    if os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING"):
        from azure.monitor.opentelemetry import configure_azure_monitor
        configure_azure_monitor(enable_live_metrics=False, instrumentation_options={
            "azure_sdk": {"enabled": False}, "requests": {"enabled": False},
            "urllib": {"enabled": False}, "urllib3": {"enabled": False},
        })

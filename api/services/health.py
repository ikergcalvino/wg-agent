import os
import shutil
from pathlib import Path

from api.services import wireguard

# What the health check reads, besides the tools on PATH and the config directory: the process's capabilities.
PROC_STATUS = Path("/proc/self/status")
_CAP_NET_ADMIN = 12  # bit number, from linux/capability.h


def health_errors() -> list[str]:
    """What keeps the agent from managing WireGuard on this host, without running any command."""
    # wg-quick needs ip too, and the agent reads the interfaces' addresses with it.
    errors = [f"{tool} is not installed" for tool in ("wg", "wg-quick", "ip") if shutil.which(tool) is None]
    if not _has_net_admin():
        errors.append("the agent lacks CAP_NET_ADMIN")
    # create, delete and save write there; a read-only mount fails this as well, even for root.
    if not os.access(wireguard.CONFIG_DIR, os.W_OK):
        errors.append(f"{wireguard.CONFIG_DIR} is not writable")
    return errors


def _has_net_admin() -> bool:
    for line in PROC_STATUS.read_text().splitlines():
        if line.startswith("CapEff:"):
            return bool(int(line.split()[1], 16) >> _CAP_NET_ADMIN & 1)
    return False

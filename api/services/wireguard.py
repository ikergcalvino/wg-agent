"""Every call to wg, wg-quick and ip.

wg-quick brings interfaces up and down; wg show and wg set read and change them, and their peers, while they run.
The file reads top-down: interfaces and peers in the routers' order, then the helpers they share, then how
commands run.
"""

import asyncio
import contextlib
import json
import logging
import os
import signal
from pathlib import Path

from api.exceptions import (
    InterfaceAlreadyExists,
    InterfaceNotFound,
    InterfaceNotRunning,
    InterfaceRunning,
    PeerAlreadyExists,
    PeerNotFound,
    WireGuardError,
    WireGuardTimeout,
    WireGuardUnavailable,
)
from api.models.interfaces import Interface, InterfaceCreate, InterfaceUpdate
from api.models.peers import Peer, PeerCreate, PeerUpdate
from api.types import INTERFACE_NAME_PATTERN, RESERVED_INTERFACE_NAMES

logger = logging.getLogger("wg-agent")

# Not configurable: wg-quick always reads /etc/wireguard/<name>.conf, so the API must look there too.
CONFIG_DIR = Path("/etc/wireguard")
# Every network link of the host, WireGuard or not. The container shares the host's network, and so this view of it.
LINKS_DIR = Path("/sys/class/net")

_CMD_TIMEOUT = 30
_KILL_GRACE = 5

# wg retries an unresolvable endpoint hostname 15 times, for boot before the network is up. Here that
# only turns a typo into a 504; the container environment can still set its own value.
_CMD_ENV_DEFAULTS = {"WG_ENDPOINT_RESOLUTION_RETRIES": "0"}

# wg's errors for a name with no running WireGuard interface: none by that name, or a link of another type (e.g. lo).
_NOT_RUNNING_ERRORS = ("No such device", "Not supported")

# Held from the check to the change in every request that changes a .conf or a peer, so no other request acts in
# between: a PATCH would otherwise recreate a peer a DELETE has just removed. One process serves the API, so one
# lock is enough.
_lock = asyncio.Lock()


# --- Interfaces ------------------------------------------------------------------------------------------------------


async def list_interfaces() -> list[Interface]:
    """The running interfaces, then the ones that only have a .conf file."""
    # `wg show all dump` is `wg show <name> dump` for every interface, each line prefixed with the name.
    dumps: dict[str, list[str]] = {}
    for line in (await _check(["wg", "show", "all", "dump"])).splitlines():
        name, _, rest = line.partition("\t")
        dumps.setdefault(name, []).append(rest)
    addresses = await _addresses() if dumps else {}
    interfaces = {name: _interface_from_dump(name, lines, addresses.get(name)) for name, lines in dumps.items()}

    # shortcut: blocking listing of a small local dir; use asyncio.to_thread if it ever gets slow
    for conf_file in sorted(CONFIG_DIR.glob("*.conf")):  # noqa: ASYNC240
        name = conf_file.stem
        if name in interfaces:
            continue
        if not INTERFACE_NAME_PATTERN.fullmatch(name) or name in RESERVED_INTERFACE_NAMES:
            logger.warning("skipping .conf with invalid interface name: %s", name)
            continue
        interfaces[name] = Interface(name=name, status="down")

    return list(interfaces.values())


async def create_interface(interface: InterfaceCreate) -> Interface:
    """Write a minimal .conf for a new interface. Bringing it up is interface_up's job."""
    content = f"[Interface]\nAddress = {interface.address}\nPrivateKey = {interface.private_key}\n"
    if interface.listen_port is not None:
        content += f"ListenPort = {interface.listen_port}\n"
    path = _conf_path(interface.name)
    async with _lock:
        # Any link by that name, not only a WireGuard one: wg-quick up could never create it.
        if (LINKS_DIR / interface.name).exists():
            raise InterfaceAlreadyExists(interface.name)
        logger.info("creating interface %s", interface.name)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(content)
        except FileExistsError:
            raise InterfaceAlreadyExists(interface.name) from None
        except OSError as exc:
            # O_EXCL: no file was there before, so a half-written one is ours to remove.
            path.unlink(missing_ok=True)
            logger.error("cannot write %s: %s", path, exc)
            raise WireGuardUnavailable(f"Cannot write {path}: {exc.strerror}") from exc
    return Interface(name=interface.name, status="down")


async def get_interface(name: str) -> Interface:
    lines = await _show(name)
    if lines is not None:
        return _interface_from_dump(name, lines, (await _addresses()).get(name))
    if _conf_path(name).exists():
        return Interface(name=name, status="down")
    raise InterfaceNotFound(name)


async def update_interface(name: str, update: InterfaceUpdate) -> Interface:
    """Change the settings of a running interface. Omitted fields are left unchanged."""
    args: list[str] = []
    if update.private_key:
        args += ["private-key", "/dev/stdin"]
    if update.listen_port is not None:
        args += ["listen-port", str(update.listen_port)]
    if update.fwmark is not None:
        args += ["fwmark", update.fwmark]
    if args:  # `wg set <name>` alone only prints its usage
        logger.info("updating interface %s", name)
        await _wg_set(name, args, secret=update.private_key)
    return _interface_from_dump(name, await _running_dump(name), (await _addresses()).get(name))


async def delete_interface(name: str) -> None:
    """Remove the .conf of an interface that is down. Bringing it down is interface_down's job."""
    async with _lock:
        if not _conf_path(name).exists():
            raise InterfaceNotFound(name)
        if await _show(name) is not None:
            raise InterfaceRunning(name)
        logger.info("deleting interface %s", name)
        _conf_path(name).unlink(missing_ok=True)  # someone on the host may have deleted it meanwhile


async def interface_up(name: str) -> Interface:
    await _wg_quick("up", name)
    return await get_interface(name)


async def interface_down(name: str) -> Interface:
    await _wg_quick("down", name)
    return await get_interface(name)


async def interface_save(name: str) -> Interface:
    await _wg_quick("save", name)
    return await get_interface(name)


# --- Peers -----------------------------------------------------------------------------------------------------------


async def list_peers(interface: str) -> list[Peer]:
    return [_peer_from_dump(line) for line in (await _running_dump(interface))[1:]]


async def add_peer(interface: str, peer: PeerCreate) -> Peer:
    # wg set would update an existing peer; changing one is update_peer's job.
    async with _lock:
        if any(p.public_key == peer.public_key for p in await list_peers(interface)):
            raise PeerAlreadyExists(peer.public_key)
        await _set_peer(interface, peer.public_key, peer)
    return await get_peer(interface, peer.public_key)


async def get_peer(interface: str, public_key: str) -> Peer:
    for peer in await list_peers(interface):
        if peer.public_key == public_key:
            return peer
    raise PeerNotFound(public_key)


async def update_peer(interface: str, public_key: str, peer: PeerUpdate) -> Peer:
    # wg set would create a missing peer; adding one is add_peer's job.
    async with _lock:
        await get_peer(interface, public_key)
        await _set_peer(interface, public_key, peer)
    return await get_peer(interface, public_key)


async def delete_peer(interface: str, public_key: str) -> None:
    # wg set ... remove succeeds even for a peer that does not exist.
    async with _lock:
        await get_peer(interface, public_key)
        logger.info("deleting peer %s from %s", public_key, interface)
        await _wg_set(interface, ["peer", public_key, "remove"])


async def _set_peer(interface: str, public_key: str, peer: PeerCreate | PeerUpdate) -> None:
    """Apply the peer settings with `wg set`. Omitted fields are not changed."""
    args = ["peer", public_key]
    if peer.allowed_ips is not None:
        args += ["allowed-ips", peer.allowed_ips]
    if peer.endpoint is not None:
        args += ["endpoint", peer.endpoint]
    # preshared-key: disabled for now, to be revisited. It would be passed through stdin too.
    if peer.persistent_keepalive is not None:
        args += ["persistent-keepalive", str(peer.persistent_keepalive)]
    logger.info("setting peer %s on %s", public_key, interface)
    await _wg_set(interface, args)


# --- wg and wg-quick on one interface --------------------------------------------------------------------------------


async def _show(name: str) -> list[str] | None:
    """Lines of `wg show <name> dump`, or None if no WireGuard interface by that name is running."""
    args = ["wg", "show", name, "dump"]
    out, err, rc = await _run(args)
    if rc == 0:
        return out.splitlines()
    if any(e in err for e in _NOT_RUNNING_ERRORS):
        return None
    raise _failure(args, err, rc)


async def _running_dump(name: str) -> list[str]:
    """Lines of `wg show <name> dump`: the interface's own line, then one per peer. Raises if it is not running."""
    lines = await _show(name)
    if lines is None:
        raise _not_running(name)
    return lines


async def _wg_set(name: str, args: list[str], secret: str | None = None) -> None:
    """Run `wg set <name> ...` on a running interface."""
    cmd = ["wg", "set", name, *args]
    _, err, rc = await _run(cmd, secret=secret)
    if rc == 0:
        return
    if any(e in err for e in _NOT_RUNNING_ERRORS):
        raise _not_running(name)
    raise _failure(cmd, err, rc)


async def _wg_quick(action: str, name: str) -> None:
    async with _lock:
        if not _conf_path(name).exists():
            raise InterfaceNotFound(name)
        running = await _show(name) is not None
        if action == "up" and running:
            raise InterfaceRunning(name)
        if action in ("down", "save") and not running:
            raise InterfaceNotRunning(name)
        logger.info("wg-quick %s %s", action, name)
        await _check(["wg-quick", action, name])


def _not_running(name: str) -> InterfaceNotRunning | InterfaceNotFound:
    """409 if wg-quick can bring the interface up, 404 if it does not exist at all."""
    return InterfaceNotRunning(name) if _conf_path(name).exists() else InterfaceNotFound(name)


def _conf_path(name: str) -> Path:
    # The name pattern allows no '/', so the path cannot leave the config directory.
    # The file itself may be a symlink, as wg-quick allows.
    if not INTERFACE_NAME_PATTERN.fullmatch(name):
        raise ValueError(f"Invalid interface name: {name}")
    return CONFIG_DIR / f"{name}.conf"


# --- Reading wg and ip output ----------------------------------------------------------------------------------------


def _interface_from_dump(name: str, lines: list[str], address: str | None) -> Interface:
    """An interface from its `wg show <name> dump` lines and its addresses."""
    # private-key, public-key, listen-port, fwmark: the private key is never read back.
    _, public_key, listen_port, fwmark = lines[0].split("\t")[:4]
    return Interface(
        name=name,
        status="up",
        address=address,
        public_key=public_key if public_key != "(none)" else None,
        listen_port=(int(listen_port) or None) if listen_port.isdigit() else None,
        fwmark=fwmark if fwmark != "off" else None,
        num_peers=len(lines) - 1,
    )


def _peer_from_dump(line: str) -> Peer:
    """A peer from its line of `wg show <name> dump`."""
    # The second field is the preshared key: a secret, never read back.
    public_key, _, endpoint, allowed_ips, latest_handshake, transfer_rx, transfer_tx, keepalive = line.split("\t")
    return Peer(
        public_key=public_key,
        endpoint=endpoint if endpoint != "(none)" else None,
        allowed_ips=allowed_ips if allowed_ips != "(none)" else None,
        latest_handshake=int(latest_handshake) or None,
        transfer_rx=int(transfer_rx),
        transfer_tx=int(transfer_tx),
        persistent_keepalive=int(keepalive) if keepalive != "off" else None,
    )


async def _addresses() -> dict[str, str]:
    """The addresses of every WireGuard interface, from `ip address`: wg show does not report them."""
    links = json.loads(await _check(["ip", "-json", "address", "show", "type", "wireguard"]) or "[]")
    return {
        link["ifname"]: ",".join(f"{a['local']}/{a['prefixlen']}" for a in link["addr_info"])
        for link in links
        if link["addr_info"]
    }


# --- Running commands ------------------------------------------------------------------------------------------------


async def _check(args: list[str]) -> str:
    """Run a command and return its output, raising if it fails."""
    out, err, rc = await _run(args)
    if rc != 0:
        raise _failure(args, err, rc)
    return out


async def _run(args: list[str], secret: str | None = None) -> tuple[str, str, int]:
    """Run a command without a shell and return its stdout, stderr and exit status. A secret is passed as stdin."""
    stdin: int | None = None
    if secret is not None:
        # wg set expects a path and opens it, here /dev/stdin: an OS pipe can be reopened that way, while a socket,
        # which stdin=PIPE gives under some event loops (uvloop), cannot. The secret never appears in the process
        # list or touches disk.
        stdin, write_fd = os.pipe()
        try:
            os.write(write_fd, secret.encode())  # a key is 44 bytes, far below the pipe buffer
        finally:
            os.close(write_fd)
    logger.debug("exec: %s", args)
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=stdin if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # A new session lets a timeout kill wg-quick together with its hooks.
            start_new_session=True,
            # The API key stays out of the environment of wg, wg-quick and the PostUp/PostDown hooks it runs.
            env=_CMD_ENV_DEFAULTS | {k: v for k, v in os.environ.items() if k != "API_KEY"},
        )
    except OSError as exc:
        logger.error("cannot execute %s: %s", args[0], exc)
        raise WireGuardUnavailable(f"Cannot execute {args[0]}: {exc.strerror}") from exc
    finally:
        if stdin is not None:
            os.close(stdin)

    try:
        async with asyncio.timeout(_CMD_TIMEOUT):
            stdout, stderr = await proc.communicate()
    except TimeoutError:
        # SIGTERM first: wg-quick traps it to remove a half-created interface or its save temp file.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_KILL_GRACE):
                await proc.wait()
        # Whatever is left, such as a hook that ignores SIGTERM.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        await proc.wait()
        logger.error("cmd %s timed out after %ds", args, _CMD_TIMEOUT)
        raise WireGuardTimeout(f"{args[0]} did not finish within {_CMD_TIMEOUT}s") from None

    out = stdout.decode(errors="replace").strip()
    err = stderr.decode(errors="replace").strip()
    rc = proc.returncode or 0
    if rc != 0:
        # Not a warning yet: some failures are expected, like _show on an interface that is down. _failure() warns.
        logger.debug("cmd %s failed (rc=%d): %s", args, rc, err)
    return out, err, rc


def _failure(args: list[str], err: str, rc: int) -> WireGuardUnavailable | WireGuardError:
    """The error to raise for a command that failed."""
    logger.warning("cmd %s failed (rc=%d): %s", args, rc, err)
    if "Operation not permitted" in err:  # wg without CAP_NET_ADMIN
        return WireGuardUnavailable(f"{err} (the API needs CAP_NET_ADMIN)")
    return WireGuardError(err or f"{args[0]} exited with status {rc}")

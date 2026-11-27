import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from api.exceptions import InterfaceNotFound, InterfaceNotRunning, PeerAlreadyExists, PeerNotFound, WireGuardError
from api.models.peers import PeerCreate, PeerUpdate
from api.services.wireguard import _set_peer, add_peer, delete_peer, get_peer, list_peers, update_peer
from tests.conftest import NOT_RUNNING, RUNNING_DUMP, VALID_KEY

# ---------------------------------------------------------------------------
# list_peers
# ---------------------------------------------------------------------------


class TestListPeers:
    async def test_returns_peers(self):
        dump = f"PRIVATE\tPUBLIC\t51820\toff\n{VALID_KEY}\t(none)\t1.2.3.4:51820\t10.0.0.2/32\t0\t0\t0\toff"
        with patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=(dump, "", 0)):
            peers = await list_peers("wg0")
            assert peers is not None
            assert len(peers) == 1

    async def test_down_interface_with_conf(self, tmp_path):
        (tmp_path / "wg0.conf").write_text(f"[Interface]\n\n[Peer]\nPublicKey = {VALID_KEY}\n")
        with (
            patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=("", NOT_RUNNING, 1)),
            pytest.raises(InterfaceNotRunning),
        ):
            await list_peers("wg0")

    async def test_unknown_interface(self):
        with (
            patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=("", NOT_RUNNING, 1)),
            pytest.raises(InterfaceNotFound),
        ):
            await list_peers("wg0")


# ---------------------------------------------------------------------------
# get_peer
# ---------------------------------------------------------------------------


class TestGetPeer:
    async def test_returns_peer(self):
        dump = f"PRIVATE\tPUBLIC\t51820\toff\n{VALID_KEY}\t(none)\t1.2.3.4:51820\t10.0.0.2/32\t0\t0\t0\toff"
        with patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=(dump, "", 0)):
            peer = await get_peer("wg0", VALID_KEY)
            assert peer is not None
            assert peer.public_key == VALID_KEY

    async def test_missing_peer_raises(self):
        dump = "PRIVATE\tPUBLIC\t51820\toff"
        with (
            patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=(dump, "", 0)),
            pytest.raises(PeerNotFound),
        ):
            await get_peer("wg0", VALID_KEY)

    async def test_unknown_interface_raises(self):
        with (
            patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=("", NOT_RUNNING, 1)),
            pytest.raises(InterfaceNotFound),
        ):
            await get_peer("wg0", VALID_KEY)


# ---------------------------------------------------------------------------
# _set_peer
# ---------------------------------------------------------------------------


class TestSetPeer:
    async def test_success(self):
        with patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=("", "", 0)) as mock_run:
            await _set_peer("wg0", VALID_KEY, PeerUpdate(allowed_ips="10.0.0.2/32"))
            mock_run.assert_awaited_once_with(
                ["wg", "set", "wg0", "peer", VALID_KEY, "allowed-ips", "10.0.0.2/32"], secret=None
            )

    async def test_with_all_options(self):
        with patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=("", "", 0)) as mock_run:
            await _set_peer(
                "wg0",
                VALID_KEY,
                PeerCreate(
                    public_key=VALID_KEY,
                    allowed_ips="10.0.0.2/32",
                    endpoint="1.2.3.4:51820",
                    persistent_keepalive=25,
                ),
            )
            args = mock_run.call_args_list[0][0][0]
            assert "allowed-ips" in args
            assert "endpoint" in args
            assert "persistent-keepalive" in args

    async def test_empty_allowed_ips_clears_them(self):
        with patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=("", "", 0)) as mock_run:
            await _set_peer("wg0", VALID_KEY, PeerUpdate(allowed_ips=""))
            mock_run.assert_awaited_once_with(["wg", "set", "wg0", "peer", VALID_KEY, "allowed-ips", ""], secret=None)

    async def test_returns_wg_error(self):
        with (
            patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=("", "error", 1)),
            pytest.raises(WireGuardError, match="error"),
        ):
            await _set_peer("wg0", VALID_KEY, PeerUpdate(allowed_ips="10.0.0.2/32"))


# ---------------------------------------------------------------------------
# add_peer / update_peer
# ---------------------------------------------------------------------------

PEER_DUMP = f"PRIVATE\tPUBLIC\t51820\toff\n{VALID_KEY}\t(none)\t(none)\t10.0.0.2/32\t0\t0\t0\toff"
EMPTY_DUMP = "PRIVATE\tPUBLIC\t51820\toff"


class TestAddAndUpdatePeer:
    async def test_add_returns_the_new_peer(self):
        with patch("api.services.wireguard._run", new_callable=AsyncMock) as mock_run:
            mock_run.side_effect = [(EMPTY_DUMP, "", 0), ("", "", 0), (PEER_DUMP, "", 0)]
            peer = await add_peer("wg0", PeerCreate(public_key=VALID_KEY, allowed_ips="10.0.0.2/32"))
        assert (peer.public_key, peer.allowed_ips) == (VALID_KEY, "10.0.0.2/32")

    async def test_add_never_changes_an_existing_peer(self):
        # wg set would update it; changing a peer is update_peer's job.
        with (
            patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=(PEER_DUMP, "", 0)) as mock_run,
            pytest.raises(PeerAlreadyExists),
        ):
            await add_peer("wg0", PeerCreate(public_key=VALID_KEY))
        assert mock_run.await_count == 1

    async def test_update_returns_the_peer_as_it_is_afterwards(self):
        with patch("api.services.wireguard._run", new_callable=AsyncMock) as mock_run:
            mock_run.side_effect = [(PEER_DUMP, "", 0), ("", "", 0), (PEER_DUMP, "", 0)]
            peer = await update_peer("wg0", VALID_KEY, PeerUpdate(persistent_keepalive=0))
        assert peer.public_key == VALID_KEY
        assert mock_run.await_args_list[1].args[0][:3] == ["wg", "set", "wg0"]

    async def test_update_never_creates_a_peer(self):
        # wg set would create it; adding a peer is add_peer's job.
        with (
            patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=(EMPTY_DUMP, "", 0)) as mock_run,
            pytest.raises(PeerNotFound),
        ):
            await update_peer("wg0", VALID_KEY, PeerUpdate(persistent_keepalive=0))
        assert mock_run.await_count == 1


# ---------------------------------------------------------------------------
# delete_peer
# ---------------------------------------------------------------------------


class TestDeletePeer:
    async def test_success(self):
        with patch("api.services.wireguard._run", new_callable=AsyncMock) as mock_run:
            mock_run.side_effect = [(PEER_DUMP, "", 0), ("", "", 0)]
            await delete_peer("wg0", VALID_KEY)
        mock_run.assert_awaited_with(["wg", "set", "wg0", "peer", VALID_KEY, "remove"], secret=None)

    async def test_missing_peer_is_not_found(self):
        with (
            patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=(EMPTY_DUMP, "", 0)) as mock_run,
            pytest.raises(PeerNotFound),
        ):
            await delete_peer("wg0", VALID_KEY)
        assert mock_run.await_count == 1  # never ran wg set ... remove

    async def test_returns_wg_error(self):
        with (
            patch("api.services.wireguard._run", new_callable=AsyncMock, return_value=("", "error", 1)),
            pytest.raises(WireGuardError, match="error"),
        ):
            await delete_peer("wg0", VALID_KEY)


# ---------------------------------------------------------------------------
# concurrent requests
# ---------------------------------------------------------------------------


async def test_an_update_never_brings_back_a_peer_deleted_meanwhile():
    peers = {VALID_KEY}

    async def wg(args, secret=None):
        await asyncio.sleep(0)  # a real command takes a while: let the other request run
        if args[1] == "show":
            return "\n".join([RUNNING_DUMP, *(f"{k}\t(none)\t(none)\t(none)\t0\t0\t0\toff" for k in peers)]), "", 0
        if args[-1] == "remove":
            peers.discard(args[4])
        else:
            peers.add(args[4])
        return "", "", 0

    with patch("api.services.wireguard._run", side_effect=wg):
        deleted, updated = await asyncio.gather(
            delete_peer("wg0", VALID_KEY),
            update_peer("wg0", VALID_KEY, PeerUpdate(persistent_keepalive=25)),
            return_exceptions=True,
        )
    assert deleted is None
    assert isinstance(updated, PeerNotFound)
    assert peers == set()
